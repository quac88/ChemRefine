"""Opt in to the private binding for one isolated recovery replay."""

from collections.abc import Iterator
from contextlib import contextmanager

import _chemrefine_planner_test as native

from chemrefine import _workflow, cache
from chemrefine.config import Config, StepConfig
from chemrefine.step import RunPlan, StepMode, _pending_failure_error, step_dir_for


def _step(number: int) -> int:
    """A boolean must never alias step one when checking discard permissions."""
    if type(number) is not int or number < 1:
        raise ValueError("invalid step number from planner")
    return number


class NativePlanner:
    """Validate native decisions and hand the decoded plan to the normal executor."""

    def __init__(self) -> None:
        if type(native.CONTRACT_VERSION) is not int or native.CONTRACT_VERSION != 1:
            raise ValueError("unsupported planner contract")
        self.actions: list[str] = []
        self.transitions: list[tuple[int, str]] = []
        self.rules: dict[StepMode, tuple[bool, bool, bool]] = {}
        for mode in StepMode:
            rules = native.mode_rules_v1(mode.value)
            expected = (mode.may_submit(), mode.runs_through_run_step(), mode.can_halt())
            if rules != expected or any(type(rule) is not bool for rule in rules):
                raise ValueError(f"invalid permissions for {mode}")
            self.rules[mode] = rules

    def prepare(
        self, steps: tuple[int, ...], action: str, target: int | None
    ) -> _workflow.Dispatch:
        raw = native.plan_v1(steps, action, target)
        if set(raw) != {"discard", "default", "overrides", "stop_after"}:
            raise ValueError("malformed planner result")
        overrides = {_step(n): StepMode(mode) for n, mode in raw["overrides"]}
        if len(overrides) != len(raw["overrides"]):
            raise ValueError("duplicate override")
        end = raw["stop_after"]
        plan = RunPlan(
            default=StepMode(raw["default"]),
            overrides=overrides,
            stop_after=None if end is None else _step(end),
        )
        self.actions.append(action)
        return _workflow.Dispatch(tuple(map(_step, raw["discard"])), plan)

    def may_submit(self, mode: StepMode) -> bool:
        return self.rules[mode][0]

    def ordinary(self, mode: StepMode) -> bool:
        return self.rules[mode][1]

    def best_effort(self, step: int, stop_after: int | None) -> bool:
        scope = native.report_scope_v1(step, stop_after)
        tail = RunPlan(stop_after=stop_after).best_effort(step)
        if scope != ("best-effort" if tail else "required"):
            raise ValueError("unexpected report scope")
        return scope == "best-effort"

    def stop_after_summary(
        self, config: Config, step: StepConfig, mode: StepMode, has_survivors: bool
    ) -> bool:
        args = (mode.value, step.on_failure, has_survivors)
        result = native.after_step_v1(*args, "not-read")
        if (result == "read-ledger") != (step.halts_on_failure and self.rules[mode][2]):
            raise ValueError("unexpected ledger decision")
        pending = False
        if result == "read-ledger":
            pending = bool(cache.load_failure_records(step_dir_for(config, step)))
            result = native.after_step_v1(*args, "pending" if pending else "empty")
        expected = "halt" if pending else ("continue" if has_survivors else "stop-empty")
        if result != expected:
            raise ValueError("unexpected post-step decision")
        self.transitions.append((step.step, result))
        if result == "halt":
            raise _pending_failure_error(step)
        return result == "stop-empty"


@contextmanager
def rust_planner() -> Iterator[NativePlanner]:
    """Supply a planner to recovery.execute without affecting direct pipeline calls."""
    planner = NativePlanner()
    token = _workflow.candidate.set(planner)
    try:
        yield planner
    finally:
        _workflow.candidate.reset(token)
