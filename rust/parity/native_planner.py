"""Opt in to the private binding for one isolated recovery replay."""

from collections.abc import Iterator
from contextlib import contextmanager

import _chemrefine_planner_test as native
from _native import NativePlanner as _Adapter

from chemrefine import _workflow


class NativePlanner(_Adapter):
    """Trace trial decisions without retaining per-step data in installed wheels."""

    def __init__(self) -> None:
        super().__init__(native)
        self.actions: list[str] = []
        self.decisions: list[str] = []
        self.transitions: list[tuple[int, str]] = []

    def _record(self, event, value):
        match event:
            case "action":
                self.actions.append(value)
            case "decision":
                self.decisions.append(value)
            case "transition":
                self.transitions.append(value)
            case _:
                raise ValueError(event)


@contextmanager
def rust_planner() -> Iterator[NativePlanner]:
    """Supply a planner to recovery.execute without affecting direct pipeline calls."""
    planner = NativePlanner()
    token = _workflow.candidate.set(planner)
    try:
        yield planner
    finally:
        _workflow.candidate.reset(token)
