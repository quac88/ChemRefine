"""Facts available before a lock reclaim, lease sweep or scheduler completion."""

from typing import NamedTuple


class Lock(NamedTuple):
    """A competing holder. A missing probe never proves a holder dead."""

    same_host: bool
    attempted: bool
    alive: bool | None


class LockMatch(NamedTuple):
    """A nested driver must own the current record on this process and thread."""

    same_process: bool
    same_thread: bool
    same_record: bool


class LeaseUpdate(NamedTuple):
    """Ordered lease IDs on disk before the driver's preflight sweep."""

    ids: tuple[str, ...]


class LocalLease(NamedTuple):
    """One background worker, including unknown PIDs and foreign namespaces."""

    same_host: bool
    alive: bool | None


class QueueFence(NamedTuple):
    """The resume policy differs for missing tools and failed scheduler polls."""

    reachable: bool
    known: bool
    busy: bool


class QueueRows(NamedTuple):
    """Scheduled IDs and batch tags against one queue listing in observed order."""

    requested: tuple[str, ...]
    rows: tuple[tuple[str, str], ...]


class WaitState(NamedTuple):
    """One array poll. A failed poll carries the previous rows forward."""

    remaining: bool
    completed: bool
    observed: bool
    changed: bool
