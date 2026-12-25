"""CLI for reproducible pool plans and detached workflow batches."""

from __future__ import annotations

import json
from typing import Annotated, Any

import typer

from chemrefine.compute_commands import report
from chemrefine.errors import ConfigError

app = typer.Typer(
    no_args_is_help=True, help="Choose and run workflows across named compute resources."
)
Ceiling = Annotated[
    int | None,
    typer.Option("--workers", min=1, max=256, help="Optionally lower the saved worker limit."),
]


def _show(data: Any) -> None:
    """Print a single machine-readable response."""
    typer.echo(json.dumps(data, indent=2, allow_nan=False))


def _member(text: str) -> dict[str, Any]:
    """Parse profile=minutes[,startup_minutes[,hourly_usd]]."""
    profile, _, spec = text.partition("=")
    fields = spec.split(",")
    try:
        if len(fields) > 3:
            raise ValueError
        return {
            "profile": profile,
            "minutes": int(fields[0]),
            "startup_minutes": int(fields[1]) if len(fields) > 1 else 0,
            "hourly_usd": float(fields[2]) if len(fields) > 2 else 0.0,
        }
    except ValueError:
        raise ConfigError("Use --member PROFILE=MINUTES[,STARTUP_MINUTES[,HOURLY_USD]].") from None


@app.command("add")
def add(
    name: str,
    member: Annotated[
        list[str],
        typer.Option("--member", help="Repeat PROFILE=MINUTES[,STARTUP_MINUTES[,HOURLY_USD]]."),
    ],
    max_cpus: Annotated[int, typer.Option()],
    deadline_minutes: Annotated[int, typer.Option()],
    strategy: str = "cost",
    max_workers: int = 1,
    max_gpus: int = 0,
    budget_usd: float = 0,
    allow_cloud: bool = False,
) -> None:
    """Save a pool. Strategy is cost or time. Elastic workers require --allow-cloud."""
    from chemrefine import pool_store

    with report():
        item = pool_store.parse(
            {
                "name": name,
                "members": [_member(m) for m in member],
                "policy": {
                    "strategy": strategy,
                    "max_workers": max_workers,
                    "max_cpus": max_cpus,
                    "max_gpus": max_gpus,
                    "deadline_minutes": deadline_minutes,
                    "budget_usd": budget_usd,
                    "allow_cloud": allow_cloud,
                },
            }
        )
        pool_store.save(item)
        _show(item.model_dump())


@app.command("import-tofu")
def import_tofu(
    deployment: str,
    prefix: Annotated[str, typer.Option()],
    cpus: Annotated[int, typer.Option(min=1)],
    gpus: Annotated[int, typer.Option(min=0)] = 0,
) -> None:
    """Register a verified OpenTofu inventory as named SSH targets. Does not provision."""
    from chemrefine import compute, tofu

    with report():
        aliases = tofu.outputs(deployment)
        _show({"profiles": compute.add_hosts(prefix, aliases, cpus, gpus)})


@app.command("list")
def list_pools() -> None:
    """List private local pool definitions."""
    from chemrefine import pool_store

    with report():
        _show(pool_store.catalog())


@app.command("remove")
def remove(name: str) -> None:
    """Forget a pool definition without changing resources or active runs."""
    from chemrefine import pool_store

    with report():
        pool_store.remove(name)
        _show({"removed": name})


@app.command("plan")
def plan(name: str, directory: str, workers: Ceiling = None) -> None:
    """Compute assignment, worker count and estimated cost offline."""
    from chemrefine import pool

    with report():
        _show(pool.preview(name, directory, workers))


@app.command("launch")
def launch(
    name: str, directory: str, approve: Annotated[str, typer.Option()], workers: Ceiling = None
) -> None:
    """Approve the displayed input transfer, batch and any cloud charges."""
    from chemrefine import pool

    with report():
        _show(pool.launch(name, directory, workers, approve))


@app.command("status")
def status(run_id: Annotated[str | None, typer.Argument()] = None) -> None:
    """Read one pool run, or list recent batches."""
    from chemrefine import pool

    with report():
        _show(pool.status(run_id) if run_id else {"runs": pool.recent()})


@app.command("recover")
def recover(run_id: str) -> None:
    """Reattach to existing jobs. Never launch replacements."""
    from chemrefine import pool

    with report():
        _show(pool.recover(run_id))


@app.command("stop")
def stop(run_id: str) -> None:
    """Drain the pool without admitting another local workflow or remote batch."""
    from chemrefine import pool

    with report():
        _show(pool.stop(run_id))
