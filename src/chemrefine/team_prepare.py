"""Build reviewable project documents locally and explicitly check out pinned workflows."""

from __future__ import annotations

import json
import os
import stat
from collections.abc import Iterator
from contextlib import contextmanager
from pathlib import Path
from typing import TYPE_CHECKING, Annotated, Any

import typer

from chemrefine.compute_commands import report
from chemrefine.errors import ConfigError

if TYPE_CHECKING:
    from chemrefine.team_records import Dataset, Edge, Result, Workflow

app = typer.Typer(
    no_args_is_help=True, help="Prepare local project documents or check out a pinned workflow."
)
_Parents = Annotated[
    list[str] | None,
    typer.Option("--parent", metavar="ROLE=REVISION", help="Repeat to retain input order."),
]
_LIMIT = 8 * 1024**2


@contextmanager
def _checked() -> Iterator[None]:
    """Keep malformed definitions and credential material out of diagnostics."""
    with report():
        try:
            yield
        except (OSError, ValueError, TypeError, OverflowError, RecursionError):
            raise ConfigError(
                "Invalid definition. Check required fields and full revision IDs."
            ) from None


def _edges(parents: list[str] | None) -> tuple[Edge, ...]:
    """Pin dependencies in CLI order, including repeated references."""
    from chemrefine.team_records import Edge

    edges = []
    for index, value in enumerate(parents or ()):
        role, _, target = value.partition("=")
        edges.append(Edge(role=role, ordinal=index, target=target))
    return tuple(edges)


def _emit(document: Workflow | Result | Dataset) -> None:
    """Make stdout a single JSON document ready for review or insertion."""
    from chemrefine.team import parse_document

    data = document.model_dump(mode="json")
    parse_document(data)
    typer.echo(json.dumps(data, indent=2, allow_nan=False))


@app.command()
def workflow(
    library: Annotated[str | None, typer.Option("--library", help="Installed workflow ID.")] = None,
    directory: Annotated[
        Path | None, typer.Option("--directory", help="Workflow folder containing input.yaml.")
    ] = None,
    key: str | None = None,
    version: str | None = None,
    title: str | None = None,
    parent: _Parents = None,
    description: str | None = None,
    license: str | None = None,
    tag: Annotated[list[str] | None, typer.Option("--tag")] = None,
) -> None:
    """Write a library revision or a named custom workflow definition to stdout."""
    from chemrefine.team_records import Workflow, bundled_workflow, read_workflow

    with _checked():
        if library is not None and directory is None:
            base = bundled_workflow(library, key=key, version=version)
        elif directory is not None and library is None and key and version and title:
            base = read_workflow(directory, key=key, version=version, title=title)
        else:
            raise ConfigError(
                "Choose --library ID or --directory PATH with --key, --version and --title."
            )
        fields = base.model_dump()
        for name, value in (("title", title), ("description", description), ("license", license)):
            if value is not None:
                fields[name] = value
        fields.update(inputs=_edges(parent), tags=tuple(tag or ()))
        _emit(Workflow.model_validate(fields))


@app.command()
def result(
    revision: str,
    root: Annotated[Path | None, typer.Option("--root", help="Local catalog root.")] = None,
    workflow: Annotated[
        str | None, typer.Option("--workflow", help="Associated project workflow revision.")
    ] = None,
    parent: _Parents = None,
) -> None:
    """Wrap a local catalog result and its explicit project associations for review."""
    from chemrefine.catalog import Catalog, default_root
    from chemrefine.team_records import Result

    with _checked():
        snapshot = Catalog(default_root() if root is None else root).get(revision)
        _emit(Result(manifest=snapshot, workflow=workflow, parents=_edges(parent)))


def _definition(path: Path) -> dict[str, Any]:
    """Read a bounded JSON object from a regular file and reject duplicate fields."""
    from chemrefine import io
    from chemrefine.compute import decode_object

    with io.readonly_fd(path) as fd:
        info = os.fstat(fd)
        if not stat.S_ISREG(info.st_mode) or info.st_size > _LIMIT:
            raise ConfigError("Use a regular JSON definition file of at most 8 MiB.")
        with os.fdopen(fd, "rb", closefd=False) as stream:
            data = stream.read(info.st_size + 1)
    if len(data) != info.st_size:
        raise ConfigError("Definition changed while reading.")
    return decode_object(data)


@app.command()
def dataset(definition_json: Path) -> None:
    """Validate ordered dataset membership locally. The project checks referenced results."""
    from chemrefine.catalog_models import canonical
    from chemrefine.team_records import Dataset

    with _checked():
        _emit(Dataset.model_validate_json(canonical(_definition(definition_json))))


@app.command()
def checkout(
    project: str,
    revision: str,
    destination: Path,
    remote: Annotated[
        bool, typer.Option("--remote", help="Use the configured team service.")
    ] = False,
) -> None:
    """Verify a pinned project workflow and copy its files to a new directory without running it."""
    from pydantic import TypeAdapter

    from chemrefine import team_client, team_records
    from chemrefine.catalog_models import Digest, Producer
    from chemrefine.team import parse_document

    with _checked():
        TypeAdapter(Producer).validate_python(project)
        TypeAdapter(Digest).validate_python(revision)
        data = team_client.connect(remote=remote).call("get", project=project, revision=revision)
        document = parse_document(data.get("document", {}))
        if not isinstance(document, team_records.Workflow) or document.revision != revision:
            raise ConfigError("Expected the requested workflow revision.")
        team_records.checkout(document, destination)
        typer.echo(json.dumps({"revision": revision, "files": len(document.files)}))
