"""Deterministic worker selection for batches of independent, comparable workflows.

The planner compares schedules; it never starts machines. All limits apply to
one batch. Forecasts are operator inputs, not live prices or completion promises.
"""

from __future__ import annotations

from dataclasses import dataclass
from decimal import ROUND_CEILING, Decimal
from typing import Literal, Self

from pydantic import BaseModel, ConfigDict, Field, model_validator

from chemrefine.errors import ConfigError
from chemrefine.resources import ResourceName


class _Settings(BaseModel):
    """Validate a closed, immutable policy before considering any placements."""

    model_config = ConfigDict(frozen=True, strict=True, extra="forbid", hide_input_in_errors=True)


class PoolMember(_Settings):
    """A saved target and timing assumptions for one representative workflow."""

    profile: ResourceName
    minutes: int = Field(ge=1, le=10080)
    startup_minutes: int = Field(0, ge=0, le=10080)
    hourly_usd: float = Field(0, ge=0, le=100000, allow_inf_nan=False)


class ComputePolicy(_Settings):
    """Limits and ranking criteria for the entire pool."""

    strategy: Literal["cost", "time"] = "cost"
    max_workers: int = Field(1, ge=1, le=256)
    max_cpus: int = Field(ge=1, le=262144)
    max_gpus: int = Field(0, ge=0, le=4096)
    deadline_minutes: int = Field(ge=1, le=10080)
    budget_usd: float = Field(0, ge=0, le=10000000, allow_inf_nan=False)
    allow_cloud: bool = False


class ComputePool(_Settings):
    """Versioned, ordered choices. Every workflow is assigned exactly once."""

    version: int = Field(1, ge=1, le=1)
    name: ResourceName
    members: tuple[PoolMember, ...] = Field(min_length=1, max_length=256)
    policy: ComputePolicy

    @model_validator(mode="after")
    def _unique(self) -> Self:
        """A second reference to one machine cannot create extra capacity."""
        if len({m.profile for m in self.members}) != len(self.members):
            raise ValueError("Each pool member must have a unique profile.")
        return self


def _cents(hours_usd: float, minutes: int) -> int:
    """Round each reservation up, never down, to whole cents."""
    return int(
        (Decimal(str(hours_usd)) * minutes * 100 / 60).to_integral_value(rounding=ROUND_CEILING)
    )


@dataclass(frozen=True)
class Offer:
    """One eligible worker type. A zero runtime limit means pre-existing capacity."""

    member: PoolMember
    cpus: int
    gpus: int
    available: int = 1
    runtime_limit: int = 0
    hourly_usd: float = 0
    budget_usd: float = 0
    grace_minutes: int = 0

    def slots(self, horizon: int) -> int:
        """How many independent workflows fit on one worker by the given time."""
        minutes = max(0, horizon - self.member.startup_minutes)
        if self.runtime_limit:
            minutes = min(minutes, self.runtime_limit)
        return minutes // self.member.minutes

    def charge(self, jobs: int, workers: int) -> int:
        """Cloud workers reserve the full approved lifetime, including idle grace."""
        if self.runtime_limit:
            return _cents(self.hourly_usd, workers * (self.runtime_limit + self.grace_minutes))
        return _cents(
            self.member.hourly_usd, jobs * self.member.minutes + self.member.startup_minutes
        )


@dataclass(frozen=True)
class Allocation:
    """A fixed count of workers for one target and its assigned workload."""

    offer: Offer
    jobs: int
    workers: int

    @property
    def finish(self) -> int:
        """Estimated completion on the busiest worker in this group."""
        member = self.offer.member
        batches = (self.jobs + self.workers - 1) // self.workers
        return member.startup_minutes + member.minutes * batches

    @property
    def cents(self) -> int:
        """Total forecast reservation for the group."""
        return self.offer.charge(self.jobs, self.workers)


def _pack(
    order: list[Offer], policy: ComputePolicy, jobs: int, horizon: int, workers: int, budget: int
) -> list[Allocation]:
    """Pack disjoint slots, never exceeding aggregate or per-provider ceilings."""
    result = []
    cpus, gpus = policy.max_cpus, policy.max_gpus
    for offer in order:
        slots = offer.slots(horizon)
        count = min(offer.available, workers, cpus // offer.cpus)
        if offer.gpus:
            count = min(count, gpus // offer.gpus)
        if not slots or not count:
            continue
        available = budget
        if offer.runtime_limit:
            available = min(available, int(Decimal(str(offer.budget_usd)) * 100))
        possible = min(jobs, count * slots)
        # Find the largest affordable prefix, including partial final waves.
        low, high = 0, possible
        while low < high:
            n = (low + high + 1) // 2
            if offer.charge(n, (n + slots - 1) // slots) <= available:
                low = n
            else:
                high = n - 1
        if not low:
            continue
        use = Allocation(offer, low, (low + slots - 1) // slots)
        result.append(use)
        jobs -= low
        cpus -= use.workers * offer.cpus
        gpus -= use.workers * offer.gpus
        workers -= use.workers
        budget -= use.cents
        if jobs == 0:
            return result
    return []


def _rank(plan: list[Allocation]) -> tuple[int, int, int]:
    """Prefer lower reservations, then fewer workers and earlier completion."""
    return sum(a.cents for a in plan), sum(a.workers for a in plan), max(a.finish for a in plan)


def _candidates(
    offers: list[Offer], policy: ComputePolicy, jobs: int, horizon: int, workers: int, budget: int
) -> list[Allocation]:
    """Compare price, throughput and CPU/GPU efficiency, including single-site plans."""
    active = [o for o in offers if o.slots(horizon)]
    cheap = sorted(
        active, key=lambda o: o.charge(min(jobs, o.slots(horizon)), 1) / min(jobs, o.slots(horizon))
    )
    orders = [
        cheap,
        active,
        sorted(active, key=lambda o: -o.slots(horizon)),
        sorted(active, key=lambda o: o.cpus / o.slots(horizon)),
        sorted(active, key=lambda o: o.gpus / o.slots(horizon)),
    ]
    orders.extend([o] for o in active if o.available * o.slots(horizon) >= jobs)
    return min(
        (
            plan
            for order in orders
            if (plan := _pack(order, policy, jobs, horizon, workers, budget))
        ),
        key=_rank,
        default=[],
    )


def compare(
    offers: list[Offer], policy: ComputePolicy, jobs: int, workers: int | None = None
) -> dict[str, list[Allocation]]:
    """Size the fleet to backlog using deterministic, bounded schedule comparisons.

    A shorter time horizon reduces slots per worker and can turn on additional
    workers. Keep the best feasible plan found even if a different packing order
    at another horizon would miss it. No global optimality claim is made.
    """
    if workers is not None and (type(workers) is not int or not 1 <= workers <= policy.max_workers):
        raise ConfigError("Worker ceiling must be within the saved pool limit.")
    ceiling = min(workers or policy.max_workers, jobs)
    budget = int(Decimal(str(policy.budget_usd)) * 100)
    hi = policy.deadline_minutes
    best = _candidates(offers, policy, jobs, hi, ceiling, budget)
    if not best:
        raise ConfigError(
            "No schedule found within the worker, CPU, GPU, deadline and cost limits."
        )
    # Search both with the full limits and with the cheapest initial plan's
    # limits. Rank the union so the two recommendations cannot contradict
    # each other even when the greedy order changes at a shorter horizon.
    plans = [best]
    price, count, finish = _rank(best)
    for spend, limit in dict.fromkeys([(budget, ceiling), (price, count)]):
        low, hi = 1, finish - 1
        while low <= hi:
            middle = (low + hi) // 2
            contender = _candidates(offers, policy, jobs, middle, limit, spend)
            if contender:
                plans.append(contender)
                hi = _rank(contender)[2] - 1
            else:
                low = middle + 1
    return {
        "cost": min(plans, key=_rank),
        "time": min(plans, key=lambda plan: (_rank(plan)[2], _rank(plan))),
    }
