"""Operator and member commands for a service-owned local sharing broker."""

from __future__ import annotations

import json
from pathlib import Path
from typing import Annotated, Any

import typer

from chemrefine.compute_commands import report
from chemrefine.errors import ConfigError

app = typer.Typer(no_args_is_help=True, help="Share a staff-managed pool with local Linux users.")
Endpoint = Annotated[Path, typer.Option("--socket", help="Local sharing service socket.")]
Member = Annotated[int | None, typer.Option("--uid", help="Member UID. Omit for pool-wide policy.")]


def _show(data: Any) -> None:
    """Emit JSON for the command-line user or a calling script."""
    typer.echo(json.dumps(data, indent=2, allow_nan=False))


@app.command("init")
def initialize(state: Path) -> None:
    """Operator only. Create a new private ledger and empty workflow catalog."""
    from chemrefine import sharing

    with report():
        sharing.initialize(state)
        _show({"initialized": True})


@app.command()
def grant(
    state: Path,
    pool: str,
    workflow: Annotated[
        list[str], typer.Option("--workflow", help="Approved catalog ID. Repeatable.")
    ],
    hours: Annotated[int, typer.Option("--hours", help="Time until grant expiry.")],
    workers: Annotated[int, typer.Option("--workers")],
    cpus: Annotated[int, typer.Option("--cpus")],
    minutes: Annotated[int, typer.Option("--minutes")],
    worker_minutes: Annotated[int, typer.Option("--worker-minutes")],
    cpu_minutes: Annotated[int, typer.Option("--cpu-minutes")],
    uid: Member = None,
    gpus: int = 0,
    gpu_minutes: int = 0,
    budget_cents: int = 0,
) -> None:
    """Operator only. Set finite limits without resetting previous usage."""
    from pydantic import ValidationError

    from chemrefine import sharing

    with report():
        try:
            limits = sharing.Limits(
                workflows=workflow,
                workers=workers,
                cpus=cpus,
                gpus=gpus,
                minutes=minutes,
                worker_minutes=worker_minutes,
                cpu_minutes=cpu_minutes,
                gpu_minutes=gpu_minutes,
                budget_cents=budget_cents,
            )
        except ValidationError:
            raise ConfigError("Invalid workflow name or allocation limit.") from None
        revision = sharing.set_grant(state, pool, uid, limits, hours=hours)
        _show({"revision": revision})


@app.command()
def revoke(state: Path, pool: str, uid: Member = None) -> None:
    """Operator only. Refuse new admissions without cancelling earlier work."""
    from chemrefine import sharing

    with report():
        _show({"revision": sharing.set_grant(state, pool, uid, None)})


@app.command()
def sweep(state: Path) -> None:
    """Operator only. Recheck outstanding submissions and retain uncertain holds."""
    from chemrefine import sharing

    with report():
        _show(sharing.sweep(state))


@app.command()
def serve(state: Path, endpoint: Endpoint) -> None:
    """Operator only. Run the local broker in the foreground."""
    from chemrefine.sharing_socket import listener

    with report(), listener(state, endpoint) as server:
        server.serve_forever()


def _request(endpoint: Path, **message: Any) -> None:
    """The member commands send only selectors to the service."""
    from chemrefine.sharing_socket import request

    with report():
        _show(request(endpoint, message))


@app.command()
def plan(
    pool: str,
    workflow: str,
    endpoint: Endpoint,
    workers: Annotated[int, typer.Option("--workers", min=1, max=256)] = 1,
) -> None:
    """Review the resources for a staff-approved workflow. No jobs are launched."""
    _request(endpoint, action="plan", pool=pool, workflow=workflow, workers=workers)


@app.command()
def launch(approval: str, endpoint: Endpoint) -> None:
    """Approve a reviewed plan and charge its allocation. This can incur costs."""
    _request(endpoint, action="launch", id=approval)


@app.command()
def status(identifier: str, endpoint: Endpoint) -> None:
    """Check one of your submissions using its review ID."""
    _request(endpoint, action="status", id=identifier)
