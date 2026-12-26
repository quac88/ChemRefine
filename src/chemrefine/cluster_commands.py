"""Interactive and scriptable remote Slurm controls."""

from __future__ import annotations

import json
from typing import Annotated, Any

import typer

from chemrefine.compute_commands import report
from chemrefine.errors import ConfigError

app = typer.Typer(no_args_is_help=True, help="Submit through Slurm on a saved SSH cluster.")
Profile = Annotated[str, typer.Option("--profile", help="Saved compute profile of kind cluster.")]
Worker = Annotated[
    str | None, typer.Option("--python", help="Remote Python path, absolute or starting with ~/.")
]


def _default(profile: str) -> str:
    """Use the environment selected by the latest verified setup, if any."""
    from chemrefine import compute, worker_registry

    return worker_registry.current(compute.get_target(profile)).python


def _show(result: Any) -> None:
    """Print a machine-readable plan or receipt."""
    typer.echo(json.dumps(result, indent=2, ensure_ascii=False))


@app.command()
def check(profile: Profile, python: Worker = None) -> None:
    """Check SSH login, list partitions and verify worker compatibility."""
    from chemrefine import cluster

    with report():
        args = cluster.parse(
            cluster.Connection, {"name": profile, "python": python or _default(profile)}
        )
        _show(cluster.check(args))


@app.command("plan", help="Review a remote Slurm submission offline.")
@app.command("launch", help="Submit using --approve with an exact one-use plan code.")
def submit(
    ctx: typer.Context,
    directory: str,
    profile: Profile,
    partition: Annotated[str, typer.Option("--partition")],
    cpus: int = 4,
    gpus: int = 0,
    memory_gb: int = 8,
    minutes: int = 15,
    account: str = "",
    python: Worker = None,
    approve: str | None = None,
) -> None:
    """Use exactly the same request vocabulary for planning and submission."""
    from chemrefine import cluster

    with report():
        request = cluster.parse(
            cluster.Allocation,
            {
                "name": profile,
                "python": python or _default(profile),
                "partition": partition,
                "account": account,
                "cpus": cpus,
                "gpus": gpus,
                "minutes": minutes,
                "memory_gb": memory_gb,
            },
        )
        if ctx.info_name == "plan":
            if approve is not None:
                raise ConfigError("Only cluster launch accepts an approval.")
            _show(cluster.plan(request, directory))
        else:
            _show(cluster.launch(request, directory, approve or ""))


@app.command()
def status(run_id: Annotated[str | None, typer.Argument()] = None) -> None:
    """Show a local receipt or recent local Slurm runs, without contacting any server."""
    from chemrefine import cluster

    with report():
        _show(cluster.status(run_id) if run_id else {"runs": cluster.recent()})


@app.command()
def recover(run_id: str) -> None:
    """Poll once and retrieve a verified finished result, never resubmitting."""
    from chemrefine import cluster

    with report():
        _show(cluster.recover(run_id))


@app.command()
def cancel(run_id: str, confirm: Annotated[bool, typer.Option("--confirm")] = False) -> None:
    """Cancel an owned, live Slurm job using its ChemRefine run ID."""
    from chemrefine import cluster

    with report():
        if not confirm:
            raise ConfigError("Confirm cancellation of this Slurm job with --confirm.")
        _show(cluster.recover(run_id, cancel=True))
