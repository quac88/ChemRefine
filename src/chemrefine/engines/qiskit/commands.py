"""Read-only command group. Only explicit device discovery can query IBM."""

from __future__ import annotations

import json
from pathlib import Path
from typing import Annotated, Any, Never

import typer

from chemrefine.config import load_config
from chemrefine.errors import ChemRefineError, refusal_text

app = typer.Typer(no_args_is_help=True)
ConfigFile = Annotated[Path, typer.Argument(exists=True, dir_okay=False, readable=True)]
Json = Annotated[bool, typer.Option("--json", help="Print machine-readable JSON.")]


def _fail(error: ChemRefineError) -> Never:
    """Use the same typed exit codes as the main CLI."""
    typer.echo(refusal_text(error), err=True)
    raise typer.Exit(code=error.exit_code)


def _format(value: Any, precision: int = 8) -> str:
    """Use an explicit missing marker even for numeric comparisons with zero."""
    return "—" if value is None else f"{value:.{precision}f}"


@app.command()
def devices(
    account_name: Annotated[
        str | None, typer.Option(help="Saved account for a read-only IBM query.")
    ] = None,
    instance: Annotated[str | None, typer.Option(help="IBM instance name or CRN.")] = None,
    fake_backend: Annotated[
        str | None, typer.Option(help="Inspect a packaged simulator offline.")
    ] = None,
    as_json: Json = False,
) -> None:
    """List accessible devices and active instance usage. Never submit a job."""
    from chemrefine.engines.qiskit.hardware import list_devices

    try:
        data = list_devices(account_name=account_name, instance=instance, fake_backend=fake_backend)
    except ChemRefineError as exc:
        _fail(exc)
    if as_json:
        typer.echo(json.dumps(data, indent=2, allow_nan=False))
        return
    typer.echo(
        "Offline simulator"
        if data["mode"] == "fake"
        else "IBM Quantum hardware · SDK-reported queue depths"
    )
    for item in data["backends"]:
        queue = item["pending_jobs"] if item["pending_jobs"] is not None else "unknown"
        typer.echo(f"{item['name']}  {item['num_qubits']} qubits  {item['status']}  queue={queue}")
    if not data["backends"]:
        typer.echo("No operational devices found.")
    if data["unavailable_status_count"]:
        typer.echo(f"Unavailable status for {data['unavailable_status_count']} device(s).")
    usage = data["usage"]
    if usage["scope"] == "active_instance":
        typer.echo("Active instance (seconds, — = unknown)")
        typer.echo(
            "  ".join(
                f"{key}={_format(usage[key + '_seconds'], 2)}"
                for key in ("allocation", "limit", "consumed", "remaining")
            )
        )
        if usage["limit_reached"]:
            typer.echo("Instance usage limit reached.")


@app.command()
def estimate(
    config: ConfigFile,
    as_json: Json = False,
    account_name: Annotated[
        str | None, typer.Option(help="Also query this saved IBM account for usage.")
    ] = None,
    instance: Annotated[
        str | None, typer.Option(help="Restrict the usage lookup to this instance.")
    ] = None,
) -> None:
    """Estimate circuits, Runtime submissions and shots. Offline unless an account is specified."""
    from chemrefine.engines.qiskit.estimates import estimate_work, format_estimate

    try:
        data = estimate_work(load_config(config))
        if account_name is not None or instance is not None:
            from chemrefine.engines.qiskit.hardware import list_devices

            data["usage"] = list_devices(account_name=account_name, instance=instance)["usage"]
    except ChemRefineError as exc:
        _fail(exc)
    typer.echo(json.dumps(data, indent=2, allow_nan=False) if as_json else format_estimate(data))


@app.command()
def report(config: ConfigFile, as_json: Json = False) -> None:
    """Compare validated H2 energies and available standard errors from disk."""
    from chemrefine.engines.qiskit.benchmark import benchmark_report

    try:
        data = benchmark_report(load_config(config))
    except ChemRefineError as exc:
        _fail(exc)
    if as_json:
        typer.echo(json.dumps(data, indent=2, allow_nan=False))
        return
    typer.echo("H2 benchmark · total energies in hartree · signed differences from exact")
    typer.echo(
        f"{'Stage':<14} {'Backend':<20} {'Energy (Ha)':>14} "
        f"{'Δ (mHa)':>12} {'SE (mHa)':>11} {'Shots':>9} {'Jobs':>6}"
    )
    for row in data["rows"]:
        prefix = f"{row['name']:<14} {row['backend'] or '—':<20}"
        if row["status"] != "complete":
            typer.echo(f"{prefix}  {row['status']}")
            continue
        se = row["standard_error"]
        typer.echo(
            f"{prefix} {_format(row['total_energy_hartree']):>14} "
            f"{_format(1000 * row['error_hartree'], 4):>12} "
            f"{_format(1000 * se if se is not None else None, 4):>11} "
            f"{_format(row['shots'], 0):>9} {_format(row['jobs'], 0):>6}"
        )
        if row.get("algorithm") == "pauli_estimation":
            details = [
                "Estimator",
                f"TREX={'on' if row['trex'] else 'off'}",
                f"ZNE={'on' if row['zne'] else 'off'}",
                f"{row['nominal_shots']} nominal shots",
                f"{row['shots']} expanded",
                f"{_format(row['calibration_shots'], 0)} calibration",
            ]
            if check := row["z_verification"]:
                details.extend(
                    [
                        f"{check['pauli']} sector {check['sector']:+d}",
                        f"weight={_format(row['sector_weight'], 6)}",
                        f"before verification {_format(row['unverified_total_energy_hartree'])} Ha",
                    ]
                )
            typer.echo("  " + " · ".join(details))
    typer.echo("SE is the standard error when available (— otherwise). Fake jobs run locally.")
