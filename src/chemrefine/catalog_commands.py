"""Local results archive commands and read-only access to a published project."""

from __future__ import annotations

import json
from pathlib import Path
from typing import Annotated, Any

import typer

from chemrefine.catalog import Catalog, capture, default_root
from chemrefine.catalog_models import ResultManifest
from chemrefine.compute_commands import report
from chemrefine.config import load_config
from chemrefine.errors import ConfigError

app = typer.Typer(no_args_is_help=True, help="Archive, verify and share workflow results.")

Root = Annotated[Path | None, typer.Option("--root", help="Use a specific local catalog.")]
Socket = Annotated[Path | None, typer.Option("--socket", help="Read from a published project.")]
Producer = Annotated[str, typer.Option("--producer", help="Stable attribution, e.g. lab-a.")]
Label = Annotated[str, typer.Option("--label", help="Descriptive label without file paths.")]
Limit = Annotated[int, typer.Option("--limit", min=1, max=100)]
Offset = Annotated[int, typer.Option("--offset", min=0, max=2**31 - 1)]
Evidence = Annotated[str | None, typer.Option("--evidence", help="scientific or cache.")]


def _show(data: Any) -> None:
    """Write one machine-readable result."""
    typer.echo(json.dumps(data, indent=2, allow_nan=False))


def _db(root: Path | None) -> Catalog:
    """Resolve only a local catalog under the caller's account."""
    return Catalog(root if root is not None else default_root())


def _detail(result: ResultManifest) -> None:
    """Show exactly which revision and scientific records the user is reviewing."""
    _show(
        {
            "revision": result.revision,
            "summary": result.summary(),
            "manifest": result.model_dump(mode="json"),
        }
    )


@app.command("init")
def initialize(root: Root = None) -> None:
    """Initialize a new private catalog without replacing existing data."""
    with report():
        db = _db(root)
        db.initialize()
        _show({"initialized": True, "root": str(db.root)})


@app.command()
def preview(config: Path, producer: Producer, label: Label) -> None:
    """Inspect a completed run and print the exact revision for approval."""
    with report():
        _detail(capture(load_config(config), producer, label))


@app.command()
def archive(
    config: Path,
    producer: Producer,
    label: Label,
    approve: Annotated[str, typer.Option("--approve", help="Full revision from preview.")],
    root: Root = None,
) -> None:
    """Re-read the run and archive only the previously reviewed revision."""
    with report():
        result = capture(load_config(config), producer, label)
        if result.revision != approve:
            raise ConfigError("The revision differs. Preview the saved run again.")
        _show(_db(root).ingest(result))


def _single_source(root: Path | None, endpoint: Path | None) -> None:
    """Keep local and shared searches separate even when the service is offline."""
    if root is not None and endpoint is not None:
        raise ConfigError("Choose either --root or --socket for reading.")


@app.command()
def search(
    query: Annotated[str, typer.Argument()] = "",
    *,
    root: Root = None,
    endpoint: Socket = None,
    engine: str | None = None,
    evidence: Evidence = None,
    limit: Limit = 50,
    offset: Offset = 0,
) -> None:
    """Search a local catalog or the single project on a shared socket."""
    with report():
        _single_source(root, endpoint)
        if endpoint is None:
            rows = _db(root).search(
                query, engine=engine, evidence=evidence, limit=limit, offset=offset
            )
        else:
            from chemrefine import catalog_service

            rows = catalog_service.search(
                endpoint, query, engine=engine, evidence=evidence, limit=limit, offset=offset
            )
        _show(rows)


@app.command("list")
def list_results(
    root: Root = None,
    endpoint: Socket = None,
    engine: str | None = None,
    evidence: Evidence = None,
    limit: Limit = 50,
    offset: Offset = 0,
) -> None:
    """List a page of results with optional engine and evidence filters."""
    search(
        "",
        root=root,
        endpoint=endpoint,
        engine=engine,
        evidence=evidence,
        limit=limit,
        offset=offset,
    )


@app.command()
def show(revision: str, root: Root = None, endpoint: Socket = None) -> None:
    """Inspect an immutable revision by its full 64-character identifier."""
    with report():
        _single_source(root, endpoint)
        if endpoint is None:
            result = _db(root).get(revision)
        else:
            from chemrefine import catalog_service

            result = catalog_service.get(endpoint, revision)
        _detail(result)


@app.command()
def observations(
    root: Root = None,
    engine: str | None = None,
    selected: Annotated[
        bool, typer.Option("--selected", help="Only rows kept by selection.")
    ] = False,
    geometry: Annotated[
        str | None, typer.Option("--geometry", help="Exact geometry object digest.")
    ] = None,
    limit: Limit = 50,
    offset: Offset = 0,
) -> None:
    """Inspect individual numerical results from the local catalog."""
    with report():
        _show(
            _db(root).observations(
                engine=engine, selected=selected, geometry=geometry, limit=limit, offset=offset
            )
        )


@app.command()
def verify(root: Root = None) -> None:
    """Check local archived evidence and the search index."""
    with report():
        _show(_db(root).verify())


@app.command()
def reindex(root: Root = None) -> None:
    """Rebuild the local search index from the archived objects."""
    with report():
        _show(_db(root).reindex())


@app.command()
def export(revision: str, destination: Path, root: Root = None) -> None:
    """Export one verified local revision to a portable bundle."""
    with report():
        _db(root).export(revision, destination)
        _show({"revision": revision, "destination": str(destination)})


@app.command("import")
def import_bundle(bundle: Path, root: Root = None) -> None:
    """Validate a portable bundle before adding it to a local catalog."""
    with report():
        _show(_db(root).import_file(bundle))


@app.command()
def serve(
    root: Annotated[
        Path,
        typer.Option(
            "--root", help="Dedicated published catalog. Every revision here is readable."
        ),
    ],
    endpoint: Annotated[Path, typer.Option("--socket")],
    uid: Annotated[
        list[int] | None,
        typer.Option(
            "--uid", help="Allowed Linux UID. Repeat for more members. Omit for owner only."
        ),
    ] = None,
) -> None:
    """Serve a separate project read-only in the foreground on a Linux host."""
    from chemrefine import catalog_service

    with report(), catalog_service.listener(root, endpoint, uid or ()) as server:
        server.serve_forever()


@app.command()
def pull(
    revision: str, endpoint: Annotated[Path, typer.Option("--socket")], root: Root = None
) -> None:
    """Check a published revision against its ID and save a local copy."""
    from chemrefine import catalog_service

    with report():
        _show(catalog_service.pull(endpoint, revision, _db(root)))
