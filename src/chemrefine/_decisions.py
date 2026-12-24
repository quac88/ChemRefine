"""Evidence for the optional recovery planner, captured at the existing read sites.

The executor passes keys and observations, never geometries or paths. Keep these types
below cache, lifecycle and step so those modules can share a check without importing
one another. The candidate must agree with the Python decision before its answer can
authorize an effect.
"""

from __future__ import annotations

from collections.abc import Callable, Iterator, Mapping
from contextlib import contextmanager
from contextvars import ContextVar
from typing import Literal, NamedTuple, TypeAlias, TypeVar

from chemrefine.config import FailurePolicy
from chemrefine.errors import ChemRefineError
from chemrefine.state import FailureKind


def pending_message(number: int) -> str:
    """Give the Python executor and the bundled planner the same recovery advice."""
    return (
        f"step {number} halted (on_failure=stop); fix the failed "
        f"job(s) and run `chemrefine resume` (or `rerun-errors {number}`)"
    )


class Identity(NamedTuple):
    """A stored cache or sidecar identity and the one required now."""

    source: Literal["fingerprint", "sidecar"]
    stored: object
    expected: str


class Cache(NamedTuple):
    """A cache miss, or a hit with the stored policy and observed ledger state."""

    may_submit: bool
    hit: bool
    stored: object
    current: FailurePolicy
    failed: bool


class Manifest(NamedTuple):
    """What is known about the previous job list before adopting its outputs."""

    mode: Literal["resume", "rebuild"]
    state: Literal["absent", "empty", "legacy", "stamped"]


class Rows(NamedTuple):
    """Row key and parent digest by structure ID, in each manifest."""

    mode: Literal["resume", "rebuild"]
    current: Mapping[str, tuple[str, str]]
    stored: Mapping[str, tuple[str, str]]


class Search(NamedTuple):
    """The search stamp governs displacement reuse independently of the criterion."""

    enabled: bool
    stored: str
    current: str


class ArtifactStamp(NamedTuple):
    """An ensemble product uses one step fingerprint rather than per-parent keys."""

    mode: Literal["resume", "rebuild"]
    stored: str
    current: str


Evidence: TypeAlias = Literal["complete", "unverified", "failed"]


class Product(NamedTuple):
    """Completion evidence at adoption or final verification."""

    mode: Literal["execute", "resume", "rebuild"]
    evidence: Evidence


class Retry(NamedTuple):
    """A parsed failure and the state of its origin's retry budget."""

    stage: Literal["recover", "fresh", "retry"]
    kind: FailureKind
    has_best: bool
    stale: bool = False
    spent: bool = False


class Retention(NamedTuple):
    """Available sources for a failed row under the selected policy."""

    policy: FailurePolicy
    has_best: bool
    has_input: bool


Observation: TypeAlias = (
    Identity | Cache | Manifest | Rows | Search | ArtifactStamp | Product | Retry | Retention
)
Recovery: TypeAlias = Callable[[Observation], object]
_current: ContextVar[Recovery | None] = ContextVar("recovery_decisions", default=None)
_T = TypeVar("_T")


@contextmanager
def using(decide: Recovery | None) -> Iterator[None]:
    """A direct Python pipeline inside a trial must not inherit its decisions."""
    token = _current.set(decide)
    try:
        yield
    finally:
        _current.reset(token)


def choose(observation: Observation, expected: _T) -> _T:
    """Return a checked candidate answer, or the reference in an ordinary run."""
    decide = _current.get()
    if decide is None:
        return expected
    try:
        answer = decide(observation)
    except (KeyError, TypeError, ValueError, ChemRefineError) as exc:
        # The cache decoder classifies these errors as corrupt files. A broken
        # planner must never be mistaken for a cache miss or authorize a new job.
        raise ChemRefineError(f"workflow planner failed on {type(observation).__name__}") from exc
    if type(answer) is not type(expected) or answer != expected:
        raise ChemRefineError(f"workflow planner disagrees on {type(observation).__name__}")
    return answer
