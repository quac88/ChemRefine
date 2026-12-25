"""Transfer one exact project dependency closure without publishing or executing it.

A bundle contains a fixed marker, immutable records, and unique binary chunks.
Only validated digests become path components. Access grants, local paths, and
project credentials never form part of the transfer.
"""

from __future__ import annotations

import hashlib
import os
import re
import stat
import tempfile
from collections.abc import Callable, Iterator
from contextlib import contextmanager
from graphlib import TopologicalSorter
from pathlib import Path
from typing import Any

from chemrefine import io, portable_files, team
from chemrefine.catalog_models import canonical
from chemrefine.compute import decode_object
from chemrefine.errors import ConfigError
from chemrefine.team_client import Client
from chemrefine.team_objects import CHUNK_BYTES, verify

_FORMAT = "chemrefine.team-bundle/1"
_MAX_RECORD = 40 * 1024**2
_MAX_METADATA = 128 * 1024**2
_MAX_GRAPH = 10000
_DIGEST = re.compile("[a-f0-9]{64}")
_INVALID = "Invalid or incomplete project bundle. Check the revision, records and chunks."


@contextmanager
def _checked() -> Iterator[None]:
    """Reject missing files and malformed service replies without exposing their contents."""
    try:
        yield
    except (OSError, ValueError, TypeError, KeyError, RuntimeError, OverflowError):
        raise ConfigError(_INVALID) from None


def _read(path: Path, limit: int) -> bytes:
    """Refuse links, device files, short reads and files above the format bounds."""
    with io.readonly_fd(path) as fd:
        info = os.fstat(fd)
        if not stat.S_ISREG(info.st_mode) or info.st_nlink != 1 or info.st_size > limit:
            raise ConfigError(_INVALID)
        with os.fdopen(fd, "rb", closefd=False) as stream:
            data = stream.read(info.st_size + 1)
            if len(data) != info.st_size:
                raise ConfigError(_INVALID)
            return data


def _directory(path: Path) -> None:
    """Use only real directories with no redirected path components."""
    if path.resolve(strict=True) != path or not stat.S_ISDIR(path.lstat().st_mode):
        raise ConfigError("Choose a bundle directory without links.")


def _exact(path: Path, expected: set[str]) -> None:
    """Check the complete file set without collecting unbounded directory entries."""
    with os.scandir(path) as entries:
        for item in entries:
            expected.remove(item.name)
    if expected:
        raise ConfigError(_INVALID)


def _records(root: str, read: Callable[[str], bytes]) -> dict[str, team.Document]:
    """Follow pinned edges only, returning each validated prerequisite before its users."""
    if not isinstance(root, str) or not _DIGEST.fullmatch(root):
        raise ConfigError("Expected an exact bundle root revision.")
    remaining = _MAX_METADATA
    todo = [root]
    records: dict[str, team.Document] = {}
    names = set()
    dependencies = {}
    count = 0
    while todo:
        revision = todo.pop()
        if revision in records:
            continue
        data = read(revision)
        remaining -= len(data)
        if remaining < 0 or len(records) >= _MAX_GRAPH:
            raise ConfigError("Project bundle exceeds the metadata or graph limit.")
        doc = team.parse_document(decode_object(data))
        identity = doc.kind, doc.key, doc.version
        if (
            doc.revision != revision
            or identity in names
            or canonical(doc.model_dump(mode="json")) != data
        ):
            raise ConfigError("Conflicting or modified project bundle record.")
        names.add(identity)
        records[revision] = doc
        targets = [edge.target for edge in doc.edges()]
        count += len(targets)
        if count > _MAX_GRAPH:
            raise ConfigError("Too many project bundle dependencies.")
        dependencies[revision] = targets
        todo.extend(targets)
    for doc in records.values():
        team.validate_dependencies(doc, {edge.target: records[edge.target] for edge in doc.edges()})
    order = TopologicalSorter(dependencies).static_order()
    return {key: records[key] for key in order}


def _summary(root: str, records: dict[str, team.Document], sizes: dict[str, int]) -> dict[str, Any]:
    """Count only the unique artifact bytes copied to a bundle."""
    return {
        "revision": root,
        "records": len(records),
        "chunks": len(sizes),
        "bytes": sum(sizes.values()),
    }


def _check_graph(graph: dict[str, Any], records: dict[str, team.Document]) -> None:
    """The service graph must agree with the ordered relationships inside the documents."""
    nodes = [node["revision"] for node in graph["nodes"]]
    expected = sorted(
        canonical({"source": ref, **edge.model_dump(mode="json")})
        for ref, doc in records.items()
        for edge in doc.edges()
    )
    if sorted(nodes) != sorted(records) or expected != sorted(map(canonical, graph["edges"])):
        raise ConfigError("The project graph disagrees with the selected revision.")


def export_bundle(client: Client, project: str, revision: str, destination: Path) -> dict[str, Any]:
    """Export one closure to a new directory. Write the completion marker last."""
    destination = destination.absolute()
    with _checked():
        _directory(destination.parent)
        if not io.absent(destination):
            raise ConfigError("Choose a new project bundle directory.")
        graph = client.call("graph", project=project, revision=revision)
        records = _records(
            revision,
            lambda key: canonical(client.call("get", project=project, revision=key)["document"]),
        )
        _check_graph(graph, records)
        sizes: dict[str, int] = {}
        with io.user_write(destination), tempfile.TemporaryDirectory(dir=destination.parent) as tmp:
            docs, chunks = Path(tmp) / "records", Path(tmp) / "chunks"
            portable_files.mkdir_private(docs)
            portable_files.mkdir_private(chunks)
            for ref, doc in records.items():
                io.atomic_write(docs / ref, canonical(doc.model_dump(mode="json")), mode=0o600)
                if isinstance(doc, team.Artifact):
                    for i, key in enumerate(doc.payload.chunks):
                        if key not in sizes:
                            data = doc.payload.check_chunk(i, client.fetch(project, ref, i))
                            io.atomic_write(chunks / key, data, mode=0o600)
                            sizes[key] = len(data)
                    verify(doc.payload, lambda key: _read(chunks / key, CHUNK_BYTES))
            portable_files.mkdir_private(destination)
            docs.rename(destination / "records")
            chunks.rename(destination / "chunks")
            io.atomic_write(
                destination / "bundle.json",
                canonical({"version": _FORMAT, "root": revision}),
                mode=0o600,
            )
        return _summary(revision, records, sizes)


def _inspect(directory: Path) -> tuple[str, dict[str, team.Document], dict[str, int]]:
    """Preflight the complete bundle in dependency order, before contacting a project."""
    directory = directory.absolute()
    docs, chunks = directory / "records", directory / "chunks"
    for folder in (directory, docs, chunks):
        _directory(folder)
    _exact(directory, {"bundle.json", "records", "chunks"})
    marker = decode_object(_read(directory / "bundle.json", 4096))
    if set(marker) != {"version", "root"} or marker["version"] != _FORMAT:
        raise ConfigError("Unknown project bundle format.")
    root = marker["root"]
    records = _records(root, lambda key: _read(docs / key, _MAX_RECORD))
    _exact(docs, set(records))
    sizes: dict[str, int] = {}

    def fetch(key: str) -> bytes:
        data = _read(chunks / key, CHUNK_BYTES)
        sizes[key] = len(data)
        return data

    for doc in records.values():
        if isinstance(doc, team.Artifact):
            verify(doc.payload, fetch)
    _exact(chunks, set(sizes))
    return root, records, sizes


def inspect_bundle(directory: Path) -> dict[str, Any]:
    """Review the selected revision and total portable content locally."""
    with _checked():
        root, records, sizes = _inspect(directory)
        doc = records[root]
        return {
            **_summary(root, records, sizes),
            "kind": doc.kind,
            "key": doc.key,
            "version": doc.version,
            "title": doc.title,
        }


def import_bundle(
    client: Client, project: str, directory: Path, *, expected_revision: str | None = None
) -> dict[str, Any]:
    """Verify all records and file bytes locally before the first project write.

    A later server refusal can leave successfully imported dependencies. A
    repeated import reuses those exact revisions and never changes visibility.
    """
    with _checked():
        directory = directory.absolute()
        root, records, sizes = _inspect(directory)
        if expected_revision is not None and expected_revision != root:
            raise ConfigError("The reviewed revision differs from the bundle root.")
        chunks = directory / "chunks"
        # Recheck each chunk immediately before transmission. A changed file
        # cannot smuggle unreviewed bytes into the destination project.
        for key in sizes:
            block = _read(chunks / key, CHUNK_BYTES)
            if hashlib.sha256(block).hexdigest() != key or client.send(project, block) != key:
                raise ConfigError("Project chunk changed or was not acknowledged.")
        created = 0
        for ref, doc in records.items():
            reply = client.call("put", project=project, document=doc.model_dump(mode="json"))
            if reply["revision"] != ref or type(reply["created"]) is not bool:
                raise ConfigError("Unexpected project import receipt.")
            created += int(reply["created"])
        return {**_summary(root, records, sizes), "created": created}
