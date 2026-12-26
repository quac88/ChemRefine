"""Work locally or explicitly target a configured scientific project coordinator."""

from __future__ import annotations

import hashlib
import json
import os
import stat
import tempfile
from collections.abc import Callable
from pathlib import Path
from typing import Annotated, Any

import numpy as np
import typer

from chemrefine import io, portable_files, team_objects, team_prepare
from chemrefine.catalog import Catalog, default_root
from chemrefine.compute import decode_object
from chemrefine.compute_commands import report
from chemrefine.errors import ConfigError
from chemrefine.team import Artifact, Document, parse_document
from chemrefine.team_client import MAX_REQUEST, Client, connect
from chemrefine.team_records import Edge, Result

app = typer.Typer(no_args_is_help=True, help="Manage private and shared project revisions.")
app.add_typer(team_prepare.app, name="prepare")
Remote = Annotated[bool, typer.Option("--remote", help="Use the configured team service.")]
Approval = Annotated[
    str, typer.Option("--approve", help="Full reviewed SHA-256 revision or approval.")
]
Audience = Annotated[
    str, typer.Option("--audience", help="Member ID. Default * shares with this project.")
]


def _show(value: Any) -> None:
    """Make each operation readable from the terminal and as structured data."""
    typer.echo(json.dumps(value, indent=2, allow_nan=False))


def _call(remote: bool, action: str, **fields: Any) -> None:
    """Issue exactly one operation and render only its response."""
    with report():
        _show(connect(remote).call(action, **fields))


def _document(path: Path) -> Document:
    """Read a bounded draft, without executing a workflow."""
    try:
        with io.readonly_fd(path) as fd, os.fdopen(fd, "rb", closefd=False) as stream:
            info = os.fstat(fd)
            if not stat.S_ISREG(info.st_mode) or info.st_size > MAX_REQUEST:
                raise ValueError
            data = stream.read(info.st_size + 1)
        if len(data) != info.st_size:
            raise ValueError
        return parse_document(decode_object(data))
    except (OSError, ValueError):
        raise ConfigError("Cannot read a bounded project draft.") from None


def _get(client: Client, project: str, revision: str) -> Document:
    """Check a pinned revision independently of its storage location."""
    record = parse_document(client.call("get", project=project, revision=revision)["document"])
    if revision != record.revision:
        raise ConfigError("Retrieved record does not match the requested revision.")
    return record


@app.command("list")
def projects(remote: Remote = False) -> None:
    """List the projects and roles visible to this account."""
    _call(remote, "projects")


@app.command()
def create(project: str, remote: Remote = False) -> None:
    """Create a new project owned by this identity."""
    _call(remote, "create", project=project)


@app.command()
def members(project: str, remote: Remote = False) -> None:
    """Show the membership of a managed project."""
    _call(remote, "members", project=project)


@app.command()
def grant(project: str, user: str, role: str, remote: Remote = False) -> None:
    """Grant or replace a viewer, contributor or maintainer role as owner."""
    _call(remote, "grant", project=project, user=user, role=role)


@app.command()
def revoke(project: str, user: str, remote: Remote = False) -> None:
    """Remove a project membership and its individual releases."""
    _call(remote, "revoke", project=project, user=user)


@app.command()
def releases(project: str, remote: Remote = False, limit: int = 50, offset: int = 0) -> None:
    """Show active release roots, their recipients and the number of accessible records."""
    _call(remote, "releases", project=project, limit=limit, offset=offset)


@app.command()
def audit(project: str, remote: Remote = False, limit: int = 50, offset: int = 0) -> None:
    """Review committed changes to records and permissions."""
    _call(remote, "audit", project=project, limit=limit, offset=offset)


@app.command()
def search(
    project: str,
    query: Annotated[str, typer.Argument()] = "",
    kind: str | None = None,
    remote: Remote = False,
    limit: int = 50,
    offset: int = 0,
) -> None:
    """Find visible workflows, results, artifacts or datasets."""
    _call(remote, "search", project=project, query=query, kind=kind, limit=limit, offset=offset)


@app.command()
def show(project: str, revision: str, remote: Remote = False) -> None:
    """Read a single exact revision, without running any calculation."""
    with report():
        _show(_get(connect(remote), project, revision).model_dump(mode="json"))


@app.command()
def graph(project: str, revision: str, reverse: bool = False, remote: Remote = False) -> None:
    """Walk upstream dependencies, or visible consumers with --reverse."""
    _call(remote, "graph", project=project, revision=revision, reverse=reverse)


@app.command()
def review(document: Path) -> None:
    """Review a local JSON draft and its revision before transferring any data."""
    with report():
        doc = _document(document)
        _show({"revision": doc.revision, "document": doc.model_dump(mode="json")})


@app.command()
def put(project: str, document: Path, approve: Approval, remote: Remote = False) -> None:
    """Write a reviewed draft privately, binding all references to their exact revisions."""
    with report():
        doc = _document(document)
        if approve != doc.revision:
            raise ConfigError("Review the exact project draft again.")
        _show(connect(remote).call("put", project=project, document=doc.model_dump(mode="json")))


@app.command()
def preview(project: str, revision: str, audience: Audience = "*", remote: Remote = False) -> None:
    """Preview a release and every upstream revision that becomes readable."""
    _call(remote, "preview", project=project, revision=revision, audience=audience)


@app.command()
def publish(
    project: str, revision: str, approve: Approval, audience: Audience = "*", remote: Remote = False
) -> None:
    """Authorize one reviewed dependency closure."""
    _call(remote, "publish", project=project, revision=revision, audience=audience, approve=approve)


@app.command()
def withdraw(project: str, revision: str, audience: Audience = "*", remote: Remote = False) -> None:
    """Remove one release. Other active grants remain in effect."""
    _call(remote, "withdraw", project=project, revision=revision, audience=audience)


@app.command()
def restore(project: str, revision: str, remote: Remote = False, root: Path | None = None) -> None:
    """Import an exact team result into an initialized local Results catalog."""
    with report():
        result = _get(connect(remote), project, revision)
        if not isinstance(result, Result):
            raise ConfigError("Select a result revision.")
        _show(Catalog(root or default_root()).ingest(result.manifest))


@app.command()
def upload(
    project: str,
    source: Path,
    key: str,
    version: str,
    title: str,
    unit: str | None = None,
    parent: Annotated[list[str] | None, typer.Option("--parent")] = None,
    approve: str | None = None,
    remote: Remote = False,
) -> None:
    """Review a large file locally. Add --approve to transfer the exact reviewed chunks."""
    with report():
        payload = team_objects.upload(
            source, lambda data: hashlib.sha256(data).hexdigest(), unit=unit
        )
        try:
            parents = tuple(
                Edge(role=ref.partition("=")[0], target=ref.partition("=")[2], ordinal=i)
                for i, ref in enumerate(parent or ())
            )
            doc = Artifact(key=key, version=version, title=title, payload=payload, parents=parents)
        except ValueError:
            raise ConfigError("Check artifact names and --parent ROLE=REVISION.") from None
        if approve is None:
            _show(
                {
                    "project": project,
                    "revision": doc.revision,
                    "document": doc.model_dump(mode="json"),
                }
            )
            return
        if approve != doc.revision:
            raise ConfigError("File or metadata changed. Review the upload again.")
        client = connect(remote)
        position = 0

        def send(data: bytes) -> str:
            """Refuse each changed block before it leaves this host."""
            nonlocal position
            payload.check_chunk(position, data)
            position += 1
            return client.send(project, data)

        if team_objects.upload(source, send, unit=unit) != payload:
            raise ConfigError("File changed during upload. No record committed.")
        _show(client.call("put", project=project, document=doc.model_dump(mode="json")))


def _payload(
    project: str, revision: str, remote: bool
) -> tuple[team_objects.Payload, Callable[[str], bytes]]:
    """Bind all reads to the same record and verify its identity."""
    client = connect(remote)
    doc = _get(client, project, revision)
    if not isinstance(doc, Artifact):
        raise ConfigError("Select an artifact revision.")
    indices = {key: i for i, key in enumerate(doc.payload.chunks)}
    return doc.payload, lambda key: client.fetch(project, revision, indices[key])


@app.command()
def download(project: str, revision: str, destination: Path, remote: Remote = False) -> None:
    """Retrieve and verify an artifact into a new file."""
    with report():
        payload, fetch = _payload(project, revision, remote)
        team_objects.download(payload, fetch, destination)
        _show({"sha256": payload.sha256, "bytes": payload.size})


@app.command()
def frames(
    project: str, revision: str, start: int, stop: int, destination: Path, remote: Remote = False
) -> None:
    """Read [start, stop) of a numerical trajectory into a new NumPy file."""
    with report():
        payload, fetch = _payload(project, revision, remote)
        data = team_objects.frames(payload, fetch, start, stop)
        with io.user_write(destination), tempfile.TemporaryDirectory(dir=destination.parent) as tmp:
            file = Path(tmp) / "slice.npy"
            with file.open("xb") as stream:
                portable_files.set_private(stream.fileno())
                np.save(stream, data, allow_pickle=False)
            os.link(file, destination)
        _show({"shape": data.shape, "unit": payload.unit, "start": start, "stop": stop})


@app.command()
def export(project: str, revision: str, directory: Path, remote: Remote = False) -> None:
    """Export a self-contained upstream closure, excluding project credentials and roles."""
    from chemrefine.team_bundle import export_bundle

    with report():
        _show(export_bundle(connect(remote), project, revision, directory))


@app.command("inspect")
def inspect_bundle(directory: Path) -> None:
    """Verify all local bundle members and obtain the immutable import revision."""
    from chemrefine.team_bundle import inspect_bundle as check

    with report():
        _show(check(directory))


@app.command("import")
def import_bundle(project: str, directory: Path, approve: Approval, remote: Remote = False) -> None:
    """Transfer the reviewed records into a project as private drafts."""
    from chemrefine.team_bundle import import_bundle as restore_bundle

    with report():
        _show(restore_bundle(connect(remote), project, directory, expected_revision=approve))


@app.command()
def keygen(destination: Path) -> None:
    """Generate a private token file. Register the printed fingerprint on the server."""
    from chemrefine.team_server import generate_key

    with report():
        _show({"fingerprint": generate_key(destination)})


@app.command()
def serve(
    keys: Annotated[Path, typer.Option("--keys")],
    port: Annotated[int, typer.Option(min=1, max=65535)] = 8766,
) -> None:
    """Run the PostgreSQL and S3 coordinator on loopback behind a TLS proxy."""
    from chemrefine.team_server import serve as start

    with report():
        start(keys, port)


@app.command("backup")
def backup(
    project: str, destination: Path, owner: str = "local", coordinator: bool = False
) -> None:
    """Create and verify a full project snapshot on the storage host."""
    from chemrefine import project_backup as snapshots

    with report():
        _show(
            snapshots.backup(
                snapshots.operator(coordinator), project, owner, destination.absolute()
            )
        )


@app.command("inspect-backup")
def inspect_backup(directory: Path) -> None:
    """Check record, lineage and object integrity without executing any workflow."""
    from chemrefine import project_backup as snapshots

    with report():
        _show(snapshots.inspect(directory.absolute()))


@app.command("restore-backup")
def restore_backup(
    project: str,
    directory: Path,
    approve: Approval,
    owner: str = "local",
    coordinator: bool = False,
    preserve_access: bool = False,
) -> None:
    """Restore only to a new ID. Preserve old grants only for a trusted administrative recovery."""
    from chemrefine import project_backup as snapshots

    with report():
        _show(
            snapshots.restore(
                snapshots.operator(coordinator),
                directory.absolute(),
                project,
                owner,
                approve,
                preserve_access=preserve_access,
            )
        )


@app.command("retention")
def retention(project: str, keep: int, owner: str = "local", coordinator: bool = False) -> None:
    """Retain 1-30 managed backups after changes, or 0 to pause without deleting copies."""
    from chemrefine import project_backup as snapshots

    with report():
        _show(snapshots.configure(snapshots.operator(coordinator), project, owner, keep))


@app.command("storage")
def storage(project: str, limit_bytes: int | None = None, remote: Remote = False) -> None:
    """Inspect unique reserved storage. Only owners can set a limit, with 0 for unlimited."""
    if limit_bytes is None:
        _call(remote, "usage", project=project)
    else:
        _call(remote, "limit", project=project, size=limit_bytes)
