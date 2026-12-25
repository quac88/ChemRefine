"""Read and reconcile an existing execution journal without starting calculations."""

from __future__ import annotations

import json
import re
from pathlib import Path
from typing import Annotated, Any

import typer

from chemrefine.compute_commands import report
from chemrefine.errors import ConfigError

Workflow = Annotated[Path, typer.Argument(exists=True, dir_okay=False, readable=True)]
Json = Annotated[bool, typer.Option("--json", help="Print the complete response as JSON.")]


def journal_id(value: object) -> str | None:
    """Validate the complete run or attempt identifier supplied through the CLI or GUI."""
    if value is None:
        return None
    if not isinstance(value, str) or not re.fullmatch(r"[0-9a-fA-F]{32}", value):
        raise ConfigError("Use the full 32-digit hexadecimal identifier from execution history.")
    return value.lower()


def _attempt(item: dict[str, Any]) -> None:
    """Display a complete attempt ID even when submission returned no job ID."""
    kind = "local" if item["local"] else "Slurm"
    job = item["job_id"] or "ID unknown"
    batch = f" · batch {item['batch']}" if item.get("batch") else ""
    typer.echo(
        f"  {item['attempt_id']} · step {item['step']} ({item['engine']}) · "
        f"{item['state']} · {kind} {job}{batch} · tasks {item['task_count']}"
    )


def _show(data: dict[str, Any], as_json: bool) -> None:
    """Format the same saved evidence for a person or a JSON consumer."""
    if as_json:
        typer.echo(json.dumps(data, indent=2, ensure_ascii=False, allow_nan=False))
        return
    if not data["runs"] and not data["pending"]:
        typer.echo("No execution records found.")
    for run in data["runs"]:
        target = "" if run["step_target"] is None else f" step {run['step_target']}"
        typer.echo(
            f"{run['run_id']} · {run['action']}{target} · {run['status']} · {run['dispatch']} "
            f"· steps {len(run['steps'])} · attempts {run['attempt_count']}"
        )
        for attempt in run.get("attempts", ()):
            _attempt(attempt)
    if data["pending"]:
        typer.echo("Unresolved submissions. Check the original host or scheduler before retrying.")
        for item in data["pending"]:
            _attempt(item)
    if data["truncated"]:
        typer.echo("Only recent records are shown.")


def history(
    config: Workflow,
    run_id: Annotated[
        str | None, typer.Option("--run-id", help="Show attempts for this exact run ID.")
    ] = None,
    limit: Annotated[
        int, typer.Option("--limit", min=1, max=100, help="Maximum number of recent runs.")
    ] = 20,
    as_json: Json = False,
) -> None:
    """Read the saved workflow's execution history without querying the scheduler."""
    from chemrefine.config import load_config
    from chemrefine.execution_history import history as read_history

    with report():
        _show(read_history(load_config(config), run_id=journal_id(run_id), limit=limit), as_json)


def reconcile(
    config: Workflow,
    confirm_inactive: Annotated[
        str | None,
        typer.Option(
            "--confirm-inactive",
            metavar="ATTEMPT_ID",
            help="Only after verifying this exact attempt is inactive. An incorrect confirmation "
            "can cause duplicate work and charges.",
        ),
    ] = None,
    as_json: Json = False,
) -> None:
    """Recheck pending submissions. Uncertain jobs stay pending unless explicitly confirmed."""
    from chemrefine.config import load_config
    from chemrefine.execution_history import reconcile as check_pending

    with report():
        data = check_pending(load_config(config), confirm_inactive=journal_id(confirm_inactive))
        _show(data, as_json)
