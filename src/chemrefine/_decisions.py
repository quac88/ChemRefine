"""Evidence for the optional recovery planner, captured at the existing read sites.

The executor passes keys, path components and observations. It owns all files and arrays.
Keep these types below cache, lifecycle and step so they can share a check without importing
one another. The candidate must agree with the Python decision before its answer can
authorize an effect.
"""

from __future__ import annotations

from collections.abc import Callable, Iterable, Iterator, Mapping
from contextlib import contextmanager
from contextvars import ContextVar
from dataclasses import dataclass
from typing import TYPE_CHECKING, Literal, NamedTuple, TypeAlias, TypeVar

from chemrefine import _evidence, _handoff, _integrity, _ownership, _resolution, _scientific
from chemrefine.errors import ChemRefineError

if TYPE_CHECKING:
    from chemrefine.config import FailurePolicy
    from chemrefine.state import FailureKind, StepResults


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


@dataclass(frozen=True, eq=False)
class JobScope:
    """Identity of one ledger. Equal manifests in different rounds remain independent."""

    manifest: tuple[str, ...]
    writable: bool


class JobWrite(NamedTuple):
    """Permission to write the records of one parsed job."""

    scope: JobScope
    has_frames: bool


class JobReport(NamedTuple):
    """An accepted parse, with the two explicit failure flags of each frame."""

    scope: JobScope
    origin: str
    flags: tuple[tuple[bool, bool], ...]
    failed: bool


class JobEmit(NamedTuple):
    """A projection of accumulated frames and current failures in manifest order."""

    scope: JobScope


class JobAction(NamedTuple):
    """An operation on one origin in its own job scope."""

    scope: JobScope
    action: Literal["restart", "spent", "claim", "register-round"]
    origin: str


class ChildEligible(NamedTuple):
    """Whether a successful root frame can be offered to the child round."""

    scope: JobScope
    parent: str
    successful: bool


class BatchRetry(NamedTuple):
    """Convergence failure and restart-geometry flags in the original batch order."""

    flags: tuple[tuple[bool, bool], ...]


class ParentOrder(NamedTuple):
    """Incoming parent IDs and (result ID, parent ID, decimal frame) for cache storage."""

    parents: tuple[str, ...]
    frames: tuple[tuple[str, str | None, int], ...]


class Layout(NamedTuple):
    """One engine's task layout, resource ceilings and placement mode."""

    tasks: int
    threads: int
    gpus: int
    cores_limit: int
    gpu_limit: int | None
    local: bool


class ArrayWave(NamedTuple):
    """One complete task's demand and the number of manifests still to schedule."""

    job: tuple[int, int]
    cores_limit: int
    gpu_limit: int | None
    remaining: int


class Admission(NamedTuple):
    """The active CPU/GPU charges at the instant a job asks for room."""

    budget: tuple[int, int]
    active: tuple[tuple[int, int], ...]
    request: tuple[int, int]


class Device(NamedTuple):
    """Opaque CUDA tokens in the order granted to this process."""

    granted: tuple[str, ...]
    held: tuple[str, ...]


class Release(NamedTuple):
    """A single poll's completed IDs against the charges in the active queue."""

    active: tuple[tuple[str, tuple[int, int]], ...]
    finished: tuple[str, ...]


class UnitScale(NamedTuple):
    """Normalized units and whether the source gradient must change sign."""

    source: str
    target: str
    gradient_to_force: bool = False


class Lineage(NamedTuple):
    """One evaluation in a possibly multi-frame job."""

    source: str
    parent: str | None
    frame_count: int
    frame_index: int


class Ranking(NamedTuple):
    """Energy meaning requested for ordering, separate from its unit."""

    kind: str


class Measurements(NamedTuple):
    """Optional energies in hartree and reported modes in inverse centimetres."""

    energies: tuple[float | None, ...]
    modes: tuple[float, ...]


class Scientific(NamedTuple):
    """Atom count and force presence of each frame in the actual record order."""

    frames: tuple[tuple[int, bool], ...]

    def offsets(self) -> tuple[list[int], list[int]]:
        """Compute both boundaries without assuming all structures have force labels."""
        positions, forces = [0], [0]
        for count, present in self.frames:
            positions.append(positions[-1] + count)
            if present:
                forces.append(forces[-1] + count)
        return positions, forces


class Commit(NamedTuple):
    """Counts and successfully completed operations for one step, never stored on disk."""

    failures: int
    merged: int | None
    completed: tuple[str, ...] = ()


Observation: TypeAlias = (
    Identity
    | Cache
    | Manifest
    | Rows
    | Search
    | ArtifactStamp
    | Product
    | Retry
    | Retention
    | JobWrite
    | JobReport
    | JobEmit
    | JobAction
    | ChildEligible
    | BatchRetry
    | ParentOrder
    | Layout
    | ArrayWave
    | Admission
    | Device
    | Release
    | UnitScale
    | Lineage
    | Ranking
    | Scientific
    | Measurements
    | _scientific.Pair
    | _scientific.Correspondence
    | _scientific.MolecularState
    | _handoff.Parents
    | _handoff.Selection
    | _handoff.Training
    | _handoff.Partition
    | _handoff.Modes
    | _handoff.Column
    | _integrity.Component
    | _integrity.ManifestPath
    | _integrity.Replacement
    | _integrity.Dependencies
    | _integrity.InputProof
    | _integrity.Diagnostic
    | _integrity.ExitEvidence
    | _resolution.Stationary
    | _resolution.NmsChoice
    | _resolution.NmsRecord
    | _resolution.Reattempt
    | _resolution.Promotion
    | _resolution.Completion
    | _ownership.Lock
    | _ownership.LockMatch
    | _ownership.LocalLease
    | _ownership.QueueFence
    | _ownership.LeaseUpdate
    | _ownership.QueueRows
    | _ownership.WaitState
    | _evidence.Inventory
    | _evidence.Binding
    | Commit
)
Recovery: TypeAlias = Callable[[Observation], object]
_current: ContextVar[Recovery | None] = ContextVar("recovery_decisions", default=None)
_T = TypeVar("_T")


def current() -> Recovery | None:
    """Capture the selected decisions for completions delivered on another thread."""
    return _current.get()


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


def resource_choice(
    observation: Layout | ArrayWave | Admission | Release | _handoff.Column | _handoff.Partition,
    expected: _T,
    counts: Iterable[int | None],
) -> _T:
    """Keep Python's integer range for counts the native ABI cannot represent."""
    if any(n is not None and (type(n) is not int or not 0 <= n < 2**64) for n in counts):
        return expected
    return choose(observation, expected)


class CommitSequence:
    """Allow the next effect only when the planner agrees with the executor."""

    def __init__(self, failures: int, merged: int | None) -> None:
        self.progress = Commit(failures, merged)

    @contextmanager
    def effect(self, name: Literal["merge", "prepare", "arrays", "metadata"]) -> Iterator[None]:
        """A failure or interrupt must leave this operation unacknowledged."""
        before = self.progress
        choose(before, name)
        yield
        self.progress = before._replace(completed=(*before.completed, name))

    @contextmanager
    def saving(self, results: StepResults) -> Iterator[None]:
        """Bind the existing cache.save call to this exact result object only."""
        token = _saving.set((results, self))
        try:
            yield
        finally:
            _saving.reset(token)


_saving: ContextVar[tuple[StepResults, CommitSequence] | None] = ContextVar("saving", default=None)


@contextmanager
def cache_write(results: StepResults, part: Literal["arrays", "metadata"]) -> Iterator[None]:
    """Standalone saves and nested saves of other results cannot advance an outer commit."""
    active = _saving.get()
    if active is None or active[0] is not results:
        yield
    else:
        with active[1].effect(part):
            yield
