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
def report() -> Iterator[None]:
    """Render public error messages with the same exit codes as run commands."""
    try:
        yield
    except ChemRefineError as exc:
        typer.echo(refusal_text(exc), err=True)
        raise typer.Exit(exc.exit_code) from None


@app.command("add")
def add_target(
    name: str,
    kind: Annotated[
        str,
        typer.Option(help="local, slurm, ssh, cluster (Slurm via SSH) or cloud (an existing VM)."),
    ],
    cpus: Annotated[int, typer.Option(min=1)],
    gpus: Annotated[int | None, typer.Option(min=0)] = None,
    host: Annotated[str | None, typer.Option(help="OpenSSH alias for ssh or cloud.")] = None,
) -> None:
    """Save one target locally, without connecting or starting work."""
    from chemrefine import compute

    with report():
        compute.add({"name": name, "kind": kind, "max_cores": cpus, "max_gpus": gpus, "host": host})
        typer.echo(json.dumps({"added": name}))


@app.command("install-worker")
def install_worker(
    profile: Annotated[str, typer.Option("--profile", help="A saved SSH or Remote Slurm profile.")],
    extra: Annotated[str, typer.Option(help="Core or one registered backend extra.")] = "core",
    offline: Annotated[
        bool,
        typer.Option(
            "--offline", help="Download pinned Linux wheels here and install offline on the host."
        ),
    ] = False,
    timeout_minutes: Annotated[
        int, typer.Option(min=1, max=180, help="Remote setup deadline after upload.")
    ] = 60,
    confirm: Annotated[
        bool, typer.Option("--confirm", help="Authorize only this worker installation.")
    ] = False,
) -> None:
    """Install a private worker from the standalone desktop without submitting a job."""
    from chemrefine import worker_setup

    with report():
        result = worker_setup.install(
            profile,
            confirm=confirm,
            extra=extra,
            mode="offline" if offline else "online",
            timeout_minutes=timeout_minutes,
            notify=lambda text: typer.echo(text, err=True),
        )
        typer.echo(json.dumps(result, indent=2))


@app.command("remove")
def remove_target(name: str) -> None:
    """Forget a local, Slurm or SSH target without stopping any jobs."""
    from chemrefine import compute

    with report():
        compute.remove(compute.get_target(name).name)
        typer.echo(json.dumps({"removed": name}))


@app.command("list")
def list_compute() -> None:
    """List targets and service references on this host without contacting providers."""
    from chemrefine.compute import inventory

    with report():
        typer.echo(json.dumps(inventory(), indent=2))


def _count(value: int, unit: str) -> str:
    """Format a job or worker count, retaining zero as a known quantity."""
    return f"{value} {unit}" if value == 1 else f"{value} {unit}s"


@app.command("resources")
def resources(
    config_path: Annotated[
        str | None, typer.Option("--config", metavar="PATH", help="Assess a saved workflow.")
    ] = None,
    as_json: Annotated[
        bool, typer.Option("--json", help="Print the complete JSON report.")
    ] = False,
) -> None:
    """List compute resources and services offline, optionally checking workflow fit."""
    from chemrefine.resource_report import describe

    with report():
        data = describe(config_path)
    if as_json:
        typer.echo(json.dumps(data, indent=2, ensure_ascii=False))
        return
    labels = {
        "fits": "fits declared limits",
        "blocked": "blocked",
        "unknown": "fit unknown",
        "unassessed": "not assessed",
    }
    for item in data["resources"]:
        gpu = "GPU count unknown" if item["gpus"] is None else _count(item["gpus"], "GPU")
        memory = "memory unknown" if item["memory_gb"] is None else f"{item['memory_gb']} GB RAM"
        typer.echo(
            f"{item['name']} ({item['kind']}) · {_count(item['cpus'], 'CPU')} · {gpu} · "
            f"{memory} · {item['route']} · {labels[item['status']]}"
        )
        for step in item["steps"]:
            mb = step["memory_mb"]
            ram = "memory unspecified" if mb is None else f"{mb} MB RAM"
            typer.echo(
                f"  Step {step['step']} ({step['engine']}) per job · "
                f"{_count(step['ntasks'], 'task')} · {_count(step['cpus_per_task'], 'CPU')}/task · "
                f"{_count(step['gpus'], 'GPU')} · {ram}"
            )
        for issue in item["issues"]:
            typer.echo(f"  Blocked · {issue}")
        for unknown in item["unknowns"]:
            typer.echo(f"  Unknown · {unknown}")
    for service in data["services"]:
        typer.echo(f"{service['name']} ({service['kind']} service) · {service['route']}")


@app.command("setup-ibm")
def setup_ibm_account(
    account: Annotated[str, typer.Option(help="New IBM Runtime account name.")],
    instance: Annotated[str, typer.Option(help="IBM instance name or CRN.")],
) -> None:
    """Save an API key interactively on a trusted personal machine using the IBM SDK."""
    from chemrefine.compute_ibm import setup_ibm

    with report():
        setup_ibm(account, instance)
        typer.echo("Account saved. Link its name and instance in Compute in the local GUI.")


@app.command("test")
def test_service(name: str) -> None:
    """Query accessible IBM devices using a linked profile. No job is submitted."""
    from chemrefine.compute import get_service
    from chemrefine.compute_ibm import check_ibm

    with report():
        service = get_service(name)
        typer.echo(json.dumps(check_ibm(service.account, service.instance), indent=2))


@workflows_app.command("list")
def list_workflows(
    query: str = "", as_json: Annotated[bool, typer.Option("--json")] = False
) -> None:
    """Search bundled workflows by method, molecule, engine or citation."""
    from chemrefine.workflows import search

    with report():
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

    with report():
        typer.echo(materialize(identifier, destination))
