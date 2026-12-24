"""Private decision boundary for exercising a candidate planner.

The universal package and source installs always select Python. An isolated candidate
wheel may supply a matching planner. Resolve once, before the first action effect, and
keep the selection through nested calls even when the choice was Python.
"""

from __future__ import annotations

from collections.abc import Iterator
from contextlib import contextmanager
from contextvars import ContextVar, copy_context
from typing import NamedTuple, Protocol

from chemrefine import _decisions
from chemrefine.config import Config, StepConfig
from chemrefine.step import RunPlan, StepMode


class Dispatch(NamedTuple):
    """Ordered step numbers to invalidate, followed by the pipeline plan."""

    discard: tuple[int, ...]
    plan: RunPlan


class Planner(Protocol):
    """Decisions used only while driving a resolved recovery action."""

    recovery: _decisions.Recovery | None

    def prepare(self, steps: tuple[int, ...], action: str, target: int | None) -> Dispatch:
        """Produce a plan before the first invalidation."""

    def may_submit(self, mode: StepMode) -> bool:
        """Select the steps that require preflight."""

    def ordinary(self, mode: StepMode) -> bool:
        """Select the ordinary driver or the rebuild driver."""

    def best_effort(self, step: int, stop_after: int | None) -> bool:
        """Identify the optional reporting tail."""

    def stop_after_summary(
        self, config: Config, step: StepConfig, mode: StepMode, has_survivors: bool
    ) -> bool:
        """Raise for pending failures or decide whether the pipeline ends early."""


candidate: ContextVar[Planner | None] = ContextVar("candidate", default=None)
_active: ContextVar[tuple[RunPlan, Planner] | None] = ContextVar("active", default=None)


@contextmanager
def selection() -> Iterator[None]:
    """Keep an explicit trial or enclosing selection, including a Python fallback."""
    if candidate in copy_context():
        yield
        return
    from chemrefine import _native

    token = candidate.set(_native.load())
    try:
        yield
    finally:
        candidate.reset(token)


@contextmanager
def bind(plan: RunPlan, planner: Planner) -> Iterator[None]:
    """Scope a selection to the exact plan being executed, including on failure."""
    token = _active.set((plan, planner))
    try:
        yield
    finally:
        _active.reset(token)


def for_plan(plan: RunPlan) -> Planner | None:
    """Direct calls with their own plan always retain the Python behavior."""
    selection = _active.get()
    return selection[1] if selection is not None and selection[0] is plan else None
