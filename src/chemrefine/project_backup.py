"""Operator snapshots of immutable project revisions, access controls and verified objects.

The snapshot never contains a database URL, an access token or executable SQL. Restoration
creates an entirely new namespace. The execution journal is independent of this store.
"""

from __future__ import annotations

import hashlib
import json
import re
import shutil
import tempfile
import time
from collections.abc import Iterator
from contextlib import contextmanager
from graphlib import TopologicalSorter
from pathlib import Path
from typing import Annotated, Any, Literal

from pydantic import BaseModel, ConfigDict, Field

from chemrefine import io, portable_files, team
from chemrefine.catalog_models import Digest, canonical
from chemrefine.compute import decode_object
from chemrefine.errors import ConfigError
from chemrefine.team_objects import CHUNK_BYTES, LocalObjects, Objects, verify

Name = Annotated[str, Field(pattern=r"^[A-Za-z0-9][A-Za-z0-9_.-]{0,63}$")]
Role = Literal["owner", "maintainer", "contributor", "viewer"]
Row = dict[str, Any]
_LIMIT = 32 * 1024**2


class _Record(BaseModel):
    """Closed snapshot metadata, parsed with strict numeric and field checks."""

    model_config = ConfigDict(
        extra="forbid", strict=True, frozen=True, allow_inf_nan=False, hide_input_in_errors=True
    )


class Entry(_Record):
    """An immutable scientific document, identified by its canonical content."""

    revision: Digest
    creator: Name
    created: float = Field(ge=0)
    blocks: list[Digest] = Field(min_length=1, max_length=10)


class Snapshot(_Record):
    """One committed project and its effective policy. No in-progress uploads."""

    schema_id: Literal["chemrefine.project/1"] = "chemrefine.project/1"
    project: Name
    owner: Name
    generation: int = Field(ge=0)
    quota: int = Field(ge=0, le=2**53 - 1)
    members: list[tuple[Name, Role]]
    records: list[Entry] = Field(max_length=10000)
    releases: list[tuple[str, Digest, Digest]]
    events: list[tuple[int, float, Name, str, str, str]]
    chunks: list[Digest]

    def encoded(self) -> bytes:
        """Limit metadata independently from streamed numerical data."""
        content = canonical(self.model_dump(mode="json"))
        if len(content) > _LIMIT:
            raise ConfigError("Project exceeds the snapshot metadata limit.")
        return content

    def identity(self) -> str:
        """Bind membership, audit trail and all immutable object identifiers."""
        return hashlib.sha256(self.encoded()).hexdigest()


@contextmanager
def _checked() -> Iterator[None]:
    """Keep untrusted object contents and filesystem details out of error reports."""
    try:
        yield
    except (OSError, TypeError, ValueError, KeyError, RecursionError, OverflowError):
        raise ConfigError("Could not verify the complete project snapshot.") from None


def _read(service: team.Team, name: str, owner: str) -> Snapshot:
    """Read a consistent metadata image while holding only the project row."""
    with service.database.transaction() as db:
        role, generation = db.member(name, owner)
        if role != "owner":
            raise ConfigError("Only the project owner can make a full backup.")
        return Snapshot(
            project=name,
            owner=owner,
            generation=generation,
            quota=db.capacity(name)["limit"],
            members=list(
                db.execute(
                    "SELECT actor,authority FROM cr_members WHERE project=? ORDER BY actor", name
                )
            ),
            records=[
                Entry(revision=r, creator=a, created=t, blocks=json.loads(b))
                for r, a, t, b in db.execute(
                    "SELECT revision,creator,created_at,blocks FROM "
                    "cr_records WHERE project=? ORDER BY revision",
                    name,
                )
            ],
            releases=list(
                db.execute(
                    "SELECT audience,root,revision FROM cr_access WHERE "
                    "project=? ORDER BY audience,root,revision",
                    name,
                )
            ),
            events=list(
                db.execute(
                    "SELECT sequence,stamp,actor,action,subject,detail "
                    "FROM cr_events WHERE project=? ORDER BY sequence",
                    name,
                )
            ),
            chunks=[
                r[0]
                for r in db.execute(
                    "SELECT DISTINCT digest FROM cr_chunks WHERE project=? ORDER BY digest", name
                )
            ],
        )


def _load(folder: Path) -> Snapshot:
    """Read one bounded private manifest, rejecting symlinks and noncanonical data."""
    if folder.resolve() != folder or not portable_files.is_private(folder, directory=True):
        raise ConfigError("Choose a private, unlinked snapshot directory.")
    path = folder / "project.json"
    if not portable_files.is_private(path) or path.stat().st_size > _LIMIT:
        raise ConfigError("Expected a private, bounded project manifest.")
    raw = path.read_bytes()
    snap = Snapshot.model_validate_json(raw)
    if raw != snap.encoded():
        raise ConfigError("Noncanonical project manifest.")
    return snap


def _verify(snap: Snapshot, source: Objects) -> tuple[dict[str, team.Document], dict[str, int]]:
    """Validate documents, dependency closure, publication closure and artifact payloads."""
    sizes = {}
    docs: dict[str, team.Document] = {}
    required = set()
    names = set()
    remaining = 256 * 1024**2
    for item in snap.records:
        blocks = []
        for digest in item.blocks:
            part = source.get(snap.project, digest)
            sizes[digest] = len(part)
            remaining -= len(part)
            if remaining < 0 or not 0 < len(part) <= CHUNK_BYTES:
                raise ConfigError("Snapshot exceeds the document budget.")
            blocks.append(part)
        data = b"".join(blocks)
        doc = team.parse_document(decode_object(data))
        key = (doc.kind, doc.key, doc.version)
        if (
            doc.revision != item.revision
            or key in names
            or canonical(doc.model_dump(mode="json")) != data
        ):
            raise ConfigError("Conflicting project revision in snapshot.")
        names.add(key)
        docs[item.revision] = doc
        if isinstance(doc, team.Artifact):

            def fetch(digest: str) -> bytes:
                """Stream one block through both object and numerical verification."""
                piece = source.get(snap.project, digest)
                sizes[digest] = len(piece)
                required.add(digest)
                return piece

            verify(doc.payload, fetch)
    if (snap.quota and sum(sizes.values()) > snap.quota) or len(set(snap.releases)) != len(
        snap.releases
    ):
        raise ConfigError("Invalid quota or repeated release in snapshot.")
    if sorted(required) != snap.chunks:
        raise ConfigError("The artifact index does not match the snapshot.")
    graph = {rev: {edge.target for edge in doc.edges()} for rev, doc in docs.items()}
    for doc in docs.values():
        team.validate_dependencies(doc, docs)
    tuple(TopologicalSorter(graph).static_order())
    members = dict(snap.members)
    if (
        len(members) != len(snap.members)
        or [a for a, v in snap.members if v == "owner"] != [snap.owner]
        or [e[0] for e in snap.events] != list(range(1, len(snap.events) + 1))
    ):
        raise ConfigError("Inconsistent ownership or audit trail.")
    grants: dict[tuple[str, str], set[str]] = {}
    for audience, root, revision in snap.releases:
        grants.setdefault((audience, root), set()).add(revision)
    for (audience, root), granted in grants.items():
        needed: set[str] = set()
        todo = {root}
        while todo:
            ref = todo.pop()
            needed.add(ref)
            todo.update(graph[ref] - needed)
        if needed != granted or (audience != "*" and audience not in members):
            raise ConfigError("Invalid release closure in snapshot.")
    return docs, sizes


def _summary(snap: Snapshot, sizes: dict[str, int]) -> Row:
    """Describe a complete backup without exposing any object data."""
    return {
        "project": snap.project,
        "digest": snap.identity(),
        "records": len(snap.records),
        "objects": len(sizes),
        "bytes": sum(sizes.values()),
        "events": len(snap.events),
        "members": len(snap.members),
        "limit": snap.quota,
    }


def inspect(folder: Path) -> Row:
    """Verify all bytes without contacting a server or opening a project."""
    with _checked():
        data = _load(folder)
        _, sizes = _verify(data, LocalObjects(folder / "objects"))
        return _summary(data, sizes)


def backup(service: team.Team, project: str, owner: str, destination: Path) -> Row:
    """Publish a consistent, self-contained snapshot after rechecking the source generation."""
    with _checked(), io.user_write(destination):
        if destination.parent.resolve(strict=True) != destination.parent or not io.absent(
            destination
        ):
            raise ConfigError("Choose a new snapshot folder under an unlinked parent.")
        snap = _read(service, project, owner)
        with tempfile.TemporaryDirectory(dir=destination.parent) as tmp:
            stage = Path(tmp) / "snapshot"
            portable_files.mkdir_private(stage)
            copy = LocalObjects(stage / "objects")
            digests = {key for item in snap.records for key in item.blocks} | set(snap.chunks)
            for digest in sorted(digests):
                if copy.put(project, service.objects.get(project, digest)) != digest:
                    raise ConfigError("Project object changed during backup.")
            io.write_tree_file(stage / "project.json", snap.encoded(), mode=0o600)
            result = inspect(stage)
            if _read(service, project, owner) != snap:
                raise ConfigError("Project changed during backup. Keep the last verified snapshot.")
            stage.rename(destination)
            portable_files.sync_directory(destination.parent)
        return {**result, "folder": str(destination)}


def restore(
    service: team.Team,
    folder: Path,
    name: str,
    owner: str,
    approve: str,
    *,
    preserve_access: bool = False,
) -> Row:
    """Import verified data into a new project in one transaction after immutable staging."""
    with _checked():
        snap = _load(folder)
        if not re.fullmatch(r"[A-Za-z0-9][A-Za-z0-9_.-]{0,63}", name) or name == snap.project:
            raise ConfigError("Use a distinct new project ID.")
        if approve != snap.identity() or (preserve_access and owner != snap.owner):
            raise ConfigError("Review this exact snapshot and its ownership before restore.")
        if not re.fullmatch(r"[A-Za-z0-9][A-Za-z0-9_.-]{0,63}", owner):
            raise ConfigError("Invalid project owner.")
        objects = LocalObjects(folder / "objects")
        docs, sizes = _verify(snap, objects)
        with service.database.transaction() as db:
            if db.execute("SELECT 1 FROM cr_projects WHERE project=?", name).fetchone():
                raise ConfigError("A project with that ID already exists.")
        for digest in sizes:
            if service.objects.put(name, objects.get(snap.project, digest)) != digest:
                raise ConfigError("Object failed verification during restore.")
        with service.database.transaction() as db:
            db.execute("INSERT INTO cr_projects VALUES(?,?,?)", name, owner, snap.generation + 1)
            members = snap.members if preserve_access else [(owner, "owner")]
            db.many("INSERT INTO cr_members VALUES(?,?,?)", [(name, a, r) for a, r in members])
            db.execute("INSERT INTO cr_limits VALUES(?,?)", name, snap.quota)
            db.reserve(name, sizes)
            for entry in snap.records:
                team.index_record(
                    db, name, docs[entry.revision], entry.creator, entry.created, entry.blocks
                )
            for doc in docs.values():
                team.index_edges(db, name, doc)
            if preserve_access:
                db.many(
                    "INSERT INTO cr_access VALUES(?,?,?,?)", [(name, *row) for row in snap.releases]
                )
            db.many(
                "INSERT INTO cr_events VALUES(?,?,?,?,?,?,?)", [(name, *r) for r in snap.events]
            )
            db.execute(
                "INSERT INTO cr_events VALUES(?,?,?,?,?,?,?)",
                name,
                len(snap.events) + 1,
                time.time(),
                owner,
                "restore",
                approve,
                "access" if preserve_access else "private",
            )
        return {**_summary(snap, sizes), "restored": name, "preserved_access": preserve_access}


def _managed(service: team.Team, project: str) -> Path | None:
    """Managed copies are segregated from manually exported snapshots."""
    import os

    if not re.fullmatch("[A-Za-z0-9][A-Za-z0-9_.-]{0,63}", project):
        raise ConfigError("Invalid project ID.")
    root = service.database.root
    if root is not None:
        return root / "snapshots" / project
    value = os.environ.get("CHEMREFINE_TEAM_BACKUP_ROOT")
    return Path(value) / project if value else None


def _policy(folder: Path) -> Row:
    """Only the managed index can designate a prior generation for retirement."""
    index = folder / "managed.json"
    if io.absent(index):
        return {"keep": 0, "copies": []}
    if (
        folder.resolve() != folder
        or not portable_files.is_private(folder, directory=True)
        or not portable_files.is_private(index)
        or index.stat().st_size > 8192
    ):
        raise ConfigError("Unsafe backup policy.")
    data = decode_object(index.read_bytes())
    if (
        set(data) != {"keep", "copies"}
        or type(data.get("keep")) is not int
        or not 0 <= data["keep"] <= 30
        or not isinstance(data.get("copies"), list)
        or not all(
            isinstance(key, str) and re.fullmatch("[a-f0-9]{64}", key) for key in data["copies"]
        )
        or len(set(data["copies"])) != len(data["copies"])
        or len(data["copies"]) > 30
    ):
        raise ConfigError("Invalid backup policy.")
    return data


def policy(service: team.Team, project: str) -> Row:
    """List managed local restore points, including when automatic backup is paused."""
    folder = _managed(service, project)
    if folder is None:
        return {"keep": 0, "copies": []}
    data = _policy(folder)
    return {**data, "directory": str(folder)}


def configure(service: team.Team, project: str, owner: str, keep: int) -> Row:
    """Set retention on one project's managed area. Disabling preserves existing copies."""
    folder = _managed(service, project)
    if folder is None or type(keep) is not int or not 0 <= keep <= 30 or folder.resolve() != folder:
        raise ConfigError("Choose a private absolute backup location and 0-30 copies.")
    with service.database.transaction() as db:
        if db.member(project, owner)[0] != "owner":
            raise ConfigError("Only an owner can change backup retention.")
    with io.user_write(folder):
        portable_files.mkdir_private(folder, parents=True, exist_ok=True)
        with portable_files.directory_lock(folder, exclusive=True):
            data = _policy(folder)
            io.write_tree_file(
                folder / "managed.json", canonical({**data, "keep": keep}), mode=0o600
            )
    checkpoint(service, project)
    return policy(service, project)


def _retire(folder: Path, key: str) -> None:
    """Only prune a managed snapshot containing exactly its own generated files."""
    if io.absent(folder):
        return
    snap = _load(folder)
    if snap.identity() != key:
        raise ConfigError("Restore point identity changed. No files were removed.")
    objects = {k for entry in snap.records for k in entry.blocks} | set(snap.chunks)
    expected = {
        folder / "project.json",
        *(folder / "objects" / snap.project / k[:2] / k for k in objects),
    }
    directories = {d for file in expected for d in file.parents if d.is_relative_to(folder)}
    for directory in directories:
        if directory.resolve() != directory:
            raise ConfigError("A backup subdirectory was redirected.")
        for item, is_dir in io.tree_entries(directory):
            if item not in (directories if is_dir else expected) and not (
                portable_files.WINDOWS
                and item.name == portable_files.DIRECTORY_LOCK_NAME
                and not is_dir
            ):
                raise ConfigError("Unexpected files in a restore point. They were kept.")
    with io.user_write(folder):
        shutil.rmtree(folder)


def checkpoint(service: team.Team, project: str) -> None:
    """Create a verified generation first. Never remove snapshots outside the managed list."""
    folder = _managed(service, project)
    if folder is None or io.absent(folder / "managed.json"):
        return
    with io.user_write(folder), portable_files.directory_lock(folder, exclusive=True):
        config = _policy(folder)
        keep = config["keep"]
        if not keep:
            return
        with service.database.transaction() as db:
            owner = db.execute(
                "SELECT owner_id FROM cr_projects WHERE project=?", project
            ).fetchone()[0]
        key = _read(service, project, owner).identity()
        dest = folder / key
        result = backup(service, project, owner, dest) if io.absent(dest) else inspect(dest)
        if result["digest"] != key:
            raise ConfigError("The project changed while making a restore point.")
        copies = [key, *[k for k in config["copies"] if k != key]]
        io.write_tree_file(
            folder / "managed.json", canonical({"keep": keep, "copies": copies[:keep]}), mode=0o600
        )
        for old in copies[keep:]:
            _retire(folder / old, old)


def operator(coordinator: bool) -> team.Team:
    """Direct administration is local to the storage operator, never an HTTP request."""
    import os

    from chemrefine.catalog import default_root
    from chemrefine.team_objects import S3Objects
    from chemrefine.team_store import Database

    if not coordinator:
        return team.Team.local(default_root().parent / "projects")
    dsn = os.environ.get("CHEMREFINE_TEAM_DSN")
    bucket = os.environ.get("CHEMREFINE_TEAM_BUCKET")
    if not dsn or not bucket:
        raise ConfigError("Configure the coordinator database and bucket on this host.")
    return team.Team(
        Database(dsn=dsn),
        S3Objects(bucket, prefix=os.environ.get("CHEMREFINE_TEAM_PREFIX", "chemrefine")),
    )
