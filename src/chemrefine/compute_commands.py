"""CLI entry points for compute connections and the workflow catalog."""

from __future__ import annotations

import json
from collections.abc import Iterator
from contextlib import contextmanager
from pathlib import Path
from typing import Annotated

import typer

from chemrefine.errors import ChemRefineError, refusal_text

app = typer.Typer(no_args_is_help=True, help="Manage private compute profiles and IBM access.")
workflows_app = typer.Typer(no_args_is_help=True, help="Find and copy bundled workflows.")


@contextmanager
def _report() -> Iterator[None]:
    """Render public error messages with the same exit codes as run commands."""
    try:
        yield
    except ChemRefineError as exc:
        typer.echo(refusal_text(exc), err=True)
        raise typer.Exit(exc.exit_code) from None


@app.command("list")
def list_compute() -> None:
    """List targets and service references on this host without contacting providers."""
    from chemrefine.compute import inventory

    with _report():
        typer.echo(json.dumps(inventory(), indent=2))


@app.command("setup-ibm")
def setup_ibm_account(
    account: Annotated[str, typer.Option(help="New Qiskit saved account name.")],
    instance: Annotated[str, typer.Option(help="IBM instance name or CRN.")],
) -> None:
    """Save an API key interactively on a trusted personal machine using the IBM SDK."""
    from chemrefine.compute_ibm import setup_ibm

    with _report():
        setup_ibm(account, instance)
        typer.echo("Account saved. Link its name and instance in Compute in the local GUI.")


@app.command("test")
def test_service(name: str) -> None:
    """Query accessible IBM devices using a linked profile. No job is submitted."""
    from chemrefine.compute import get_service
    from chemrefine.compute_ibm import check_ibm

    with _report():
        service = get_service(name)
        typer.echo(json.dumps(check_ibm(service.account, service.instance), indent=2))


@workflows_app.command("list")
def list_workflows(
    query: str = "", as_json: Annotated[bool, typer.Option("--json")] = False
) -> None:
    """Search bundled workflows by method, molecule, engine or citation."""
    from chemrefine.workflows import search

    with _report():
        results = search(query)
    if as_json:
        typer.echo(json.dumps(results, indent=2, ensure_ascii=False))
    else:
        for row in results:
            typer.echo(f"{row['id']:24} {row['title']} ({row['system']})")


@workflows_app.command("copy")
def copy_workflow(identifier: str, destination: Path) -> None:
    """Copy a complete workflow into a new directory without running it."""
    from chemrefine.workflows import copy_workflow as materialize

    with _report():
        typer.echo(materialize(identifier, destination))
