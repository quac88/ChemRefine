"""Opt-in operator commands for private, trusted OpenTofu deployments."""

from __future__ import annotations

import json
from pathlib import Path
from typing import Annotated

import typer

from chemrefine.compute_commands import report

app = typer.Typer(no_args_is_help=True, help="Review and manage trusted OpenTofu modules.")


def _show(value: object) -> None:
    """Print only the adapter's reviewed fields, never provider subprocess output."""
    typer.echo(json.dumps(value, indent=2))


@app.command("plan")
def plan(
    name: str,
    directory: Path,
    workers: Annotated[int, typer.Option("--workers", min=0, max=256)],
) -> None:
    """Plan a trusted module. This can run provider code and query cloud accounts."""
    from chemrefine import tofu

    with report():
        _show(tofu.plan(name, directory, workers))


@app.command("apply")
def apply(name: str, approve: Annotated[str, typer.Option("--approve")]) -> None:
    """Apply the reviewed worker plan. Resources can incur charges."""
    from chemrefine import tofu

    with report():
        _show(tofu.apply(name, approve))


@app.command("outputs")
def outputs(name: str) -> None:
    """List validated SSH aliases from a verified deployment."""
    from chemrefine import tofu

    with report():
        _show({"ssh_aliases": tofu.outputs(name)})


@app.command("status")
def status(name: str) -> None:
    """Inspect local deployment state without contacting a provider."""
    from chemrefine import tofu

    with report():
        _show(tofu.status(name))


@app.command("destroy")
def destroy(name: str, approve: Annotated[str | None, typer.Option("--approve")] = None) -> None:
    """Plan teardown. Supply the resulting approval to delete all managed resources."""
    from chemrefine import tofu

    with report():
        _show(tofu.destroy(name, approve))


@app.command("reconcile")
def reconcile(name: str, confirm_state: Annotated[str, typer.Option("--confirm-state")]) -> None:
    """Acknowledge independently checked provider and state records after interruption."""
    from chemrefine import tofu

    with report():
        _show(tofu.reconcile(name, confirm_state))
