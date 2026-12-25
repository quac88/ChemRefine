"""Normal-mode resolution and product completion decisions at the executor boundary."""

from __future__ import annotations

from contextlib import contextmanager
from typing import TYPE_CHECKING, Literal, NamedTuple

if TYPE_CHECKING:
    from collections.abc import Iterator


class Stationary(NamedTuple):
    """An absent frequency table is distinct from a reported count of zero."""

    child: bool
    stopped: bool
    imaginary: int | None
    target: int | None


class NmsChoice(NamedTuple):
    """Rank resolved children, or the best attempted child when none resolved."""

    random: bool
    resolved: bool
    energies: tuple[float | None, ...]


class NmsRecord(NamedTuple):
    """The criterion recorded with an attempt and the criterion requested now."""

    stored: str | None
    requested: str


class Reattempt(NamedTuple):
    """Prior results and original job IDs belonging to the failed parents."""

    failed: tuple[str, ...]
    jobs: tuple[str, ...]
    rows: tuple[tuple[str, str | None], ...]


Effect = Literal["record", "seal", "promote", "geometry"]


class Promotion(NamedTuple):
    """Successfully completed operations for a single normal-mode winner."""

    completed: tuple[Effect, ...]


class PromotionSequence:
    """Authorize one operation at a time without persisting new state."""

    def __init__(self) -> None:
        self.progress = Promotion(())

    @contextmanager
    def effect(self, name: Effect) -> Iterator[None]:
        """An interruption never acknowledges an operation that did not return."""
        from chemrefine import _decisions

        before = self.progress
        _decisions.choose(before, name)
        yield
        self.progress = Promotion((*before.completed, name))


class Completion(NamedTuple):
    """Product presence and the observed prefix of (zero exit, scratch retained) footers."""

    present: bool
    receipts: tuple[tuple[bool, bool] | None, ...]
