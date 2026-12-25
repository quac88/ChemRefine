"""Opt-in scientific snapshots with a rebuildable, single-host SQLite index.

The atomic rename of one manifest commits a publication. A pending marker fences
the derived index until the SQL transaction completes. Rebuilding needs only the
committed manifests and their referenced objects, never an executable workflow.
"""

from __future__ import annotations

import fcntl
import hashlib
import os
import re
import sqlite3
import stat
import tempfile
from collections.abc import Iterator
from contextlib import closing, contextmanager
from pathlib import Path
from typing import TYPE_CHECKING, Any

from chemrefine import catalog_index, io
from chemrefine.catalog_models import ResultManifest, canonical
from chemrefine.compute import decode_object
from chemrefine.errors import CacheError, ConfigError

if TYPE_CHECKING:
    from chemrefine.config import Config

__all__ = ["MAX_BUNDLE_BYTES", "Catalog", "ResultManifest", "capture", "default_root"]

MAX_BUNDLE_BYTES = 32 * 1024 * 1024
_MAX_EXPANDED = 2 * MAX_BUNDLE_BYTES
_FORMAT = b"chemrefine.catalog/1\n"
_BUNDLE = "chemrefine.result-bundle/1"
_KEY = re.compile("[a-f0-9]{64}")
_ARRAYS = {"positions_angstrom": "angstrom", "forces_ev_per_a": "eV/angstrom"}
_INDEX = "index.sqlite3"
_MARKER = "PENDING"
_Row = dict[str, Any]


def capture(config: Config, producer: str, label: str) -> ResultManifest:
    """Read the current completed run locally. Never schedule, recover or publish it."""
    from chemrefine.catalog_capture import capture as collect

    return collect(config, producer, label)


def default_root() -> Path:
    """Keep the durable archive outside temporary state and calculation directories."""
    home = Path(os.environ.get("XDG_DATA_HOME", ""))
    if not home.is_absolute():
        home = Path.home() / ".local/share"
    return home / "chemrefine/results"


def _owned(path: Path, *, directory: bool = False) -> None:
    """Require private local storage. Only the service owner may open catalog files."""
    info = path.lstat()
    valid = (
        stat.S_ISDIR(info.st_mode)
        if directory
        else stat.S_ISREG(info.st_mode) and info.st_nlink == 1
    )
    if not valid or info.st_mode & 0o077 or info.st_uid != os.geteuid():
        raise ConfigError("Catalog directories and files must be private, owned and unlinked.")


def _read(path: Path, *, private: bool = True) -> bytes:
    """Bound ordinary files and never follow links at the file boundary."""
    if private:
        _owned(path)
    with io.readonly_fd(path) as descriptor:
        info = os.fstat(descriptor)
        if not stat.S_ISREG(info.st_mode):
            raise ConfigError("Expected a regular catalog file.")
        with os.fdopen(descriptor, "rb", closefd=False) as stream:
            data = stream.read(min(info.st_size, MAX_BUNDLE_BYTES) + 1)
            if len(data) != info.st_size:
                raise ConfigError("File changed during read or exceeds the transfer limit.")
    return _bounded(data)


def _bounded(data: bytes) -> bytes:
    """Apply the same transfer limit to incoming and outgoing publications."""
    if len(data) > MAX_BUNDLE_BYTES:
        raise ConfigError("Catalog publication exceeds the 32 MiB limit.")
    return data


def _sync(path: Path) -> None:
    """Make directory entries durable before advancing the publication boundary."""
    with io.readonly_fd(path, directory=True) as fd:
        os.fsync(fd)


def _rows(body: _Row) -> Iterator[_Row]:
    """Visit only the typed fields of the portable schema."""
    yield from body["frames"]
    for stage in body["steps"]:
        yield from stage["observations"]


def _pack(manifest: ResultManifest) -> tuple[bytes, dict[str, bytes]]:
    """Remove numerical blocks from the record. Keep scientific identity in the record."""
    body = manifest.model_dump(mode="json")
    objects: dict[str, bytes] = {}
    expanded = 0
    for item in _rows(body):
        for role, units in _ARRAYS.items():
            if item.get(role) is None:
                continue
            block = canonical(
                {
                    "version": 1,
                    "role": role,
                    "unit": units,
                    "dtype": "float64",
                    "shape": [len(item["symbols"]), 3],
                    "axes": ["atom", "xyz"],
                    "symbols": item["symbols"],
                    "values": item[role],
                }
            )
            key = hashlib.sha256(block).hexdigest()
            objects[key] = block
            item[role] = key
            expanded += len(block)
    record = _bounded(canonical(body))
    if expanded > _MAX_EXPANDED:
        raise ConfigError("Too many numerical blocks for one publication.")
    return record, objects


def _validate(data: bytes) -> ResultManifest:
    """Round-trip closed models so forged or unchecked Python instances cannot bypass imports."""
    try:
        model = ResultManifest.model_validate_json(data)
        if canonical(model.model_dump(mode="json")) != data:
            raise ValueError
    except (ValueError, OverflowError, RecursionError):
        raise ConfigError(
            "Invalid result manifest. Check its version, fields and scientific references."
        ) from None
    return model


def _envelope(manifest: ResultManifest) -> bytes:
    """A portable envelope contains exactly one run and no executable files."""
    return _bounded(
        canonical(
            {
                "version": _BUNDLE,
                "revision": manifest.revision,
                "manifest": manifest.model_dump(mode="json"),
            }
        )
    )


class Catalog:
    """A private publication repository. Open via one owner on a local filesystem."""

    def __init__(self, root: Path) -> None:
        """Select the project without touching the filesystem."""
        self.root = io.expand_user_path(str(root))
        self._records = self.root / "manifests"
        self._objects = self.root / "objects"
        self._sql = self.root / _INDEX

    @contextmanager
    def _lock(self, *, write: bool = False, new: bool = False) -> Iterator[None]:
        """Serialize writers, including rebuilds, across processes and GUI requests."""
        try:
            if self.root.resolve() != self.root:
                raise ConfigError("Choose a catalog directory without symlinks.")
            if new:
                with io.user_write(self.root):
                    self.root.mkdir(parents=True, mode=0o700, exist_ok=True)
            _owned(self.root, directory=True)
            with io.readonly_fd(self.root, directory=True) as fd:
                fcntl.flock(fd, fcntl.LOCK_EX if write else fcntl.LOCK_SH)
                if not new:
                    if _read(self.root / "FORMAT") != _FORMAT:
                        raise ConfigError("Unsupported catalog format.")
                    for directory in (self._records, self._objects):
                        _owned(directory, directory=True)
                yield
        except sqlite3.IntegrityError:
            raise ConfigError(
                "An identity in this publication already belongs to another run."
            ) from None
        except (
            OSError,
            RuntimeError,
            sqlite3.Error,
            ValueError,
            KeyError,
            TypeError,
            OverflowError,
        ):
            raise CacheError(
                "Cannot read the catalog. Check storage, permissions and index integrity."
            ) from None

    def initialized(self) -> bool:
        """Distinguish a missing catalog from damaged or inaccessible storage."""
        if io.absent(self.root):
            return False
        with self._lock():
            return True

    def initialize(self) -> None:
        """Create one empty project. Never adopt or overwrite an existing directory's data."""
        with self._lock(write=True, new=True), io.user_write(self.root):
            if io.entries(self.root):
                raise ConfigError("Choose an empty directory for a new catalog.")
            self._records.mkdir(mode=0o700)
            self._objects.mkdir(mode=0o700)
            self._rebuild()
            io.atomic_write(self.root / "FORMAT", _FORMAT, mode=0o600)
            _sync(self.root)

    @contextmanager
    def _index(self, *, write: bool = False) -> Iterator[sqlite3.Connection]:
        """Never answer from a potentially stale index after an interrupted publication."""
        if not io.absent(self.root / _MARKER):
            raise CacheError("Interrupted publication. Reindex this catalog before reading it.")
        _owned(self._sql)
        mode = "rw" if write else "ro"
        with closing(sqlite3.connect(f"{self._sql.as_uri()}?mode={mode}", uri=True)) as db:
            catalog_index.check(db)
            if write:
                # The index is disposable. A disk rollback journal surviving a
                # crash must never be replayed over a newly rebuilt database.
                db.execute("PRAGMA journal_mode=MEMORY")
            yield db

    def _load(self, revision: str) -> ResultManifest:
        """Verify the entire selected closure before exposing any part of a record."""
        if not _KEY.fullmatch(revision):
            raise ConfigError("Expected an exact 64-character revision.")
        raw = _read(self._records / revision)
        body = decode_object(raw)
        remaining = _MAX_EXPANDED
        for item in _rows(body):
            for role in _ARRAYS:
                key = item.get(role)
                if key is None:
                    continue
                if not _KEY.fullmatch(key):
                    raise CacheError("Invalid catalog object reference.")
                payload = _read(self._objects / key)
                remaining -= len(payload)
                if remaining < 0 or hashlib.sha256(payload).hexdigest() != key:
                    raise CacheError("Catalog object failed verification.")
                item[role] = decode_object(payload)["values"]
        manifest = _validate(_bounded(canonical(body)))
        if manifest.revision != revision or _pack(manifest)[0] != raw:
            raise CacheError("Catalog manifest or object binding failed verification.")
        return manifest

    def ingest(self, manifest: ResultManifest) -> dict[str, Any]:
        """Publish once. Reject rebinding any producer's run or attempt to different data."""
        manifest = _validate(_bounded(canonical(manifest.model_dump(mode="json"))))
        _envelope(manifest)
        revision = manifest.revision
        record, objects = _pack(manifest)
        with self._lock(write=True), io.user_write(self.root):
            marker = self.root / _MARKER
            if not io.absent(marker):
                self._rebuild()
            with self._index(write=True) as db, db:
                db.execute("BEGIN IMMEDIATE")
                prior = db.execute(
                    "SELECT revision FROM runs WHERE producer=? AND run_id=?",
                    (manifest.producer, manifest.run_id),
                ).fetchone()
                if prior:
                    if prior[0] != revision:
                        raise ConfigError(
                            "Run identity conflict. The producer and run already have a revision."
                        )
                    self._load(revision)
                    return {"revision": revision, "created": False}
                dest = self._records / revision
                if not io.absent(dest):
                    raise CacheError("Unindexed publication. Reindex before importing.")
                catalog_index.insert(db, manifest, decode_object(record))
                for key, block in objects.items():
                    path = self._objects / key
                    if io.absent(path):
                        io.atomic_write(path, block, mode=0o600)
                    elif _read(path) != block:
                        raise CacheError("Conflicting catalog object. Restore the original data.")
                _sync(self._objects)
                io.atomic_write(marker, revision.encode(), mode=0o600)
                _sync(self.root)
                io.atomic_write(dest, record, mode=0o600)
                _sync(self._records)
            io.remove_user_file(marker)
            _sync(self.root)
        return {"revision": revision, "created": True}

    def get(self, revision: str) -> ResultManifest:
        """Read one verified revision without inspecting the original workspace."""
        with self._lock(), self._index() as db:
            if not db.execute("SELECT 1 FROM runs WHERE revision=?", (revision,)).fetchone():
                raise ConfigError("No such catalog revision.")
            return self._load(revision)

    def search(
        self,
        query: str = "",
        *,
        engine: str | None = None,
        evidence: str | None = None,
        limit: int = 50,
        offset: int = 0,
    ) -> list[_Row]:
        """Search summaries by label, producer, run, engine, operation or molecular formula."""
        with self._lock(), self._index() as db:
            return catalog_index.search(db, query, engine, evidence, limit, offset)

    def observations(
        self,
        *,
        engine: str | None = None,
        selected: bool = False,
        geometry: str | None = None,
        limit: int = 50,
        offset: int = 0,
    ) -> list[_Row]:
        """Query occurrence-level labels and numerical evidence without merging equal geometries."""
        with self._lock(), self._index() as db:
            return catalog_index.observations(db, engine, selected, geometry, limit, offset)

    def _replay(self, db: sqlite3.Connection) -> dict[str, int]:
        """Reconstruct projections only from verified published manifests."""
        catalog_index.create(db)
        with db:
            for path, _ in io.entries(self._records):
                if path.name.startswith(".tmp_") and path.name.endswith(".part"):
                    continue
                model = self._load(path.name)
                catalog_index.insert(db, model, decode_object(_pack(model)[0]))
        return catalog_index.counts(db)

    def _rebuild(self) -> dict[str, int]:
        """Replace the search index atomically after validating all referenced data."""
        with io.user_write(self._sql), tempfile.TemporaryDirectory(dir=self.root) as temp:
            staged = Path(temp) / _INDEX
            with closing(sqlite3.connect(staged)) as db:
                report = self._replay(db)
            staged.chmod(0o600)
            staged.replace(self._sql)
            marker = self.root / _MARKER
            if not io.absent(marker):
                io.remove_user_file(marker)
            _sync(self.root)
            return report

    def reindex(self) -> dict[str, int]:
        """Repair a missing or stale SQL index without running any calculation."""
        with self._lock(write=True):
            return self._rebuild()

    def verify(self) -> dict[str, int]:
        """Compare every index row to its verified source and check numerical objects."""
        with self._lock(), self._index() as db, closing(sqlite3.connect(":memory:")) as check:
            report = self._replay(check)
            catalog_index.compare(db, check)
            return report

    def bundle(self, revision: str) -> bytes:
        """Export the selected run only, including its input and result rows."""
        return _envelope(self.get(revision))

    def ingest_bundle(self, data: bytes, *, expected_revision: str | None = None) -> dict[str, Any]:
        """Validate untrusted input as data before creating any local record."""
        content = decode_object(_bounded(data))
        if set(content) != {"version", "revision", "manifest"} or content["version"] != _BUNDLE:
            raise ConfigError("Invalid or unsupported result bundle.")
        try:
            model = _validate(canonical(content["manifest"]))
        except (ValueError, RecursionError):
            raise ConfigError("Expected finite values in a bounded manifest.") from None
        if model.revision != content["revision"] or expected_revision not in (None, model.revision):
            raise ConfigError("Result bundle revision mismatch.")
        return self.ingest(model)

    def export(self, revision: str, destination: Path) -> None:
        """Write one private JSON document to a new location, without replacing any file."""
        data = self.bundle(revision)
        with io.user_write(destination), tempfile.TemporaryDirectory(dir=destination.parent) as tmp:
            path = Path(tmp) / "snapshot.json"
            io.atomic_write(path, data, mode=0o600)
            os.link(path, destination)

    def import_file(self, path: Path) -> dict[str, Any]:
        """Import a regular, bounded result bundle, without extracting or following paths."""
        try:
            data = _read(path, private=False)
        except OSError:
            raise ConfigError("Could not read the selected result bundle.") from None
        return self.ingest_bundle(data)
