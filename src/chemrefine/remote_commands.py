"""Commands for remote workflow review, detached launch and safe retrieval."""

from __future__ import annotations

import json
from typing import Annotated, Any

import typer

from chemrefine.compute_commands import report

app = typer.Typer(no_args_is_help=True, help="Run on a saved SSH workstation or existing VM.")
Profile = Annotated[str, typer.Option("--profile", help="Saved SSH workstation or VM.")]


def _show(result: Any) -> None:
    """Print JSON for tools and for interactive review."""
    typer.echo(json.dumps(result, indent=2, ensure_ascii=False))


@app.command()
def plan(directory: str, profile: Profile) -> None:
    """Review a clean workflow directory or batch without opening an SSH connection."""
    from chemrefine import remote

    with report():
        _show(remote.preview(profile, directory))


@app.command()
def launch(
    directory: str,
    profile: Profile,
    approve: Annotated[str, typer.Option("--approve", help="Single-use code from remote plan.")],
    wait: bool = False,
) -> None:
    """Submit once, optionally waiting for verified collection."""
    from chemrefine import remote

    with report():
        result = remote.launch(profile, directory, approve)
        _show(remote.wait(result["run_id"]) if wait else result)


@app.command()
def status(run_id: Annotated[str | None, typer.Argument()] = None) -> None:
    """Show one local receipt or list recent runs."""
    from chemrefine import remote

    with report():
        _show(remote.status(run_id) if run_id else {"runs": remote.recent()})


@app.command()
def recover(run_id: str) -> None:
    """Check the original run and collect completed results without resubmitting."""
    from chemrefine import remote

    with report():
        _show(remote.recover(run_id))


@app.command()
def wait(run_id: str, timeout: float | None = None) -> None:
    """Wait for a remote batch and collect its results. Timeout is in seconds."""
    from chemrefine import remote

    with report():
        _show(remote.wait(run_id, timeout=timeout))
