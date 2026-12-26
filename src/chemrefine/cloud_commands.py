"""JSON commands for planning and explicitly approving cloud runs."""

from __future__ import annotations

import json
import re
from typing import Annotated

import typer

from chemrefine.compute_commands import report
from chemrefine.errors import ConfigError

app = typer.Typer(no_args_is_help=True, help="Plan, launch and stop cloud workflows.")
ProfileOpt = Annotated[str, typer.Option("--profile", help="Saved elastic compute profile.")]
WorkersOpt = Annotated[int, typer.Option("--workers", min=1, max=256, help="Number of workers.")]


def _show(result: object) -> None:
    """Write a single JSON value to stdout for both interactive use and automation."""
    typer.echo(json.dumps(result, indent=2, ensure_ascii=False, allow_nan=False))


@app.command("add")
def add(
    name: str,
    provider: Annotated[str, typer.Option(help="aws, gcp, azure, do, runpod or oci.")],
    region: Annotated[str, typer.Option(help="SkyPilot region for this provider.")],
    cpus: Annotated[int, typer.Option(help="Minimum vCPUs per worker.")],
    memory_gb: Annotated[int, typer.Option(help="Minimum memory per worker in GB.")],
    max_workers: Annotated[int, typer.Option(help="Maximum number of workers per run.")],
    max_minutes: Annotated[int, typer.Option(help="Time allowance per worker in minutes.")],
    hourly_usd: Annotated[float, typer.Option(help="Maximum catalog rate per worker in USD/hour.")],
    budget_usd: Annotated[float, typer.Option(help="Maximum estimated total cost in USD.")],
    accelerator: Annotated[str | None, typer.Option(help="GPU model.")] = None,
    gpus: Annotated[int, typer.Option(help="GPU count per worker.")] = 0,
    image_id: Annotated[str | None, typer.Option(help="Prepared image identifier.")] = None,
) -> None:
    """Save a cloud profile locally. Configure credentials separately in SkyPilot."""
    from chemrefine import compute

    with report():
        compute.add(
            {
                "name": name,
                "kind": "elastic",
                "provider": provider,
                "region": region,
                "cpus": cpus,
                "memory_gb": memory_gb,
                "max_workers": max_workers,
                "max_minutes": max_minutes,
                "hourly_usd": hourly_usd,
                "budget_usd": budget_usd,
                "accelerator": accelerator,
                "gpus": gpus,
                "image_id": image_id,
            }
        )
        _show({"added": name})


@app.command("remove")
def remove(name: str) -> None:
    """Forget a saved cloud profile. Running workers remain active."""
    from chemrefine import compute

    with report():
        profile = compute.get_cloud(name)
        compute.remove(profile.name)
        _show({"removed": profile.name})


@app.command("check")
def check(name: str) -> None:
    """Check a saved profile's cloud credentials without provisioning any workers."""
    from chemrefine.cloud_provider import check_cloud
    from chemrefine.compute import get_cloud

    with report():
        check_cloud(get_cloud(name))
        _show({"ok": True})


@app.command("plan")
def plan(directory: str, profile: ProfileOpt, workers: WorkersOpt) -> None:
    """Review files and estimated charges. Use the returned approval value to launch."""
    from chemrefine import cloud_run

    with report():
        _show(cloud_run.preview(profile, directory, workers))


@app.command("launch")
def launch(
    directory: str,
    profile: ProfileOpt,
    workers: WorkersOpt,
    approve: Annotated[str, typer.Option("--approve", help="One-time approval from cloud plan.")],
) -> None:
    """Launch the reviewed workflows. Cloud charges may apply."""
    from chemrefine import cloud_run

    with report():
        if not re.fullmatch(r"[a-f0-9]{64}", approve):
            raise ConfigError("Use the 64-character approval value from chemrefine cloud plan.")
        _show(cloud_run.launch(profile, directory, workers, approve))


@app.command("status")
def status(run_id: Annotated[str | None, typer.Argument()] = None) -> None:
    """Read one saved cloud run or list recent runs when no run ID is given."""
    from chemrefine import cloud_run

    with report():
        _show(cloud_run.status(run_id) if run_id is not None else {"runs": cloud_run.recent()})


@app.command("recover")
def recover(run_id: str) -> None:
    """Reconnect to known workers and retry collection or cleanup without launching work."""
    from chemrefine import cloud_run

    with report():
        _show(cloud_run.recover(run_id))


@app.command("down")
def down(
    run_id: str,
    yes: Annotated[
        bool, typer.Option("--yes", help="Confirm destruction of these workers.")
    ] = False,
) -> None:
    """Terminate the workers of one run. Uncollected remote files may be lost."""
    from chemrefine import cloud_run

    with report():
        if not yes:
            raise ConfigError("Use --yes to confirm termination of this run's cloud workers.")
        _show(cloud_run.down(run_id))


@app.command("safety")
def safety(profile: ProfileOpt) -> None:
    """Inspect the launch host's outstanding forecasts and recent billing review."""
    from chemrefine.cloud_controls import control

    with report():
        _show(control({"action": "profile", "name": profile}))


@app.command("inventory")
def inventory(profile: ProfileOpt) -> None:
    """Refresh the provider workspace and identify untracked or ambiguous worker names."""
    from chemrefine.cloud_controls import control

    with report():
        _show(control({"action": "inventory", "name": profile}))


@app.command("limits")
def limits(
    workers: int,
    open_usd: float,
    month_usd: float,
    warn_percent: int = 80,
    require_alert: bool = False,
    confirm: bool = False,
) -> None:
    """Configure aggregate forecast limits for the launch host. Zero disables that limit."""
    from chemrefine.cloud_controls import control

    with report():
        _show(
            control(
                {
                    "action": "save",
                    "confirm": confirm,
                    "policy": {
                        "workers": workers,
                        "open_usd": open_usd,
                        "month_usd": month_usd,
                        "warn_percent": warn_percent,
                        "require_alert": require_alert,
                    },
                }
            )
        )
