"""Host-wide admission, billing warnings and read-only infrastructure reconciliation.

Forecasts are conservative local reservations, not measurements of a provider invoice.
The sole launcher and the only path to teardown remain in cloud_run.
"""

from __future__ import annotations

import csv
import hashlib
import json
import math
import re
import time
from decimal import Decimal
from pathlib import Path
from typing import Any

from pydantic import Field, ValidationError

from chemrefine import cloud_provider, compute, io, paths, portable_files, workflows
from chemrefine import remote_wire as wire
from chemrefine.errors import ConfigError

Row = dict[str, Any]
_TERMINAL = {"complete", "failed", "cancelled", "refused"}
_BILLING = {
    "aws": "Billing and Cost Management → Budgets → Create budget",
    "gcp": "Cloud Billing → Budgets & alerts",
    "azure": "Cost Management → Budgets",
    "do": "Billing → Billing alerts",
    "oci": "Billing & Cost Management → Budgets",
    "runpod": "Billing → Balance and spending controls",
}


class Limits(wire.Record):
    """Additional limits on overlapping forecasts and a rolling 30-day window."""

    workers: int = Field(default=0, ge=0, le=10000)
    open_usd: float = Field(default=0, ge=0, le=100000000, allow_inf_nan=False)
    month_usd: float = Field(default=0, ge=0, le=100000000, allow_inf_nan=False)
    warn_percent: int = Field(default=80, ge=1, le=100)
    require_alert: bool = False


def _home() -> Path:
    """Use the same scope as the deployment receipts, including after restarts."""
    return paths.state_home() / "cloud"


def limits() -> Limits:
    """Unconfigured clients retain their existing per-batch ceilings."""
    file = _home() / "limits.json"
    return Limits() if io.absent(file) else wire.load(file, Limits)


def save_limits(data: Row) -> None:
    """Serialize policy changes with admission of new deployments."""
    try:
        settings = Limits.model_validate(data)
    except ValidationError:
        raise ConfigError("Check cloud worker and cost limits.") from None
    folder = _home()
    with io.user_write(folder):
        portable_files.mkdir_private(folder, parents=True, exist_ok=True)
        with portable_files.directory_lock(folder, exclusive=True):
            wire.save(folder / "limits.json", settings)


def _alert(profile: compute.CloudProfile) -> Path:
    """Bind operator confirmation to resource settings and the active account selectors."""
    info = [profile.model_dump(), cloud_provider.sky_environment(profile.provider)]
    return _home() / (
        "billing-" + hashlib.sha256(json.dumps(info, sort_keys=True).encode()).hexdigest() + ".json"
    )


class Confirmation(wire.Record):
    """An operator's billing review, never a provider-issued guarantee."""

    checked: int = Field(ge=0)


def alert(profile: compute.CloudProfile, *, confirm: bool = False) -> Row:
    """Record a user-confirmed provider-side check for at most 30 days."""
    path = _alert(profile)
    now = int(time.time())
    if confirm:
        with io.user_write(path):
            portable_files.mkdir_private(path.parent, parents=True, exist_ok=True)
            wire.save(path, Confirmation(checked=now))
    checked = 0 if io.absent(path) else wire.load(path, Confirmation).checked
    return {
        "checked": checked,
        "current": bool(checked and 0 <= now - checked < 30 * 86400),
        "guide": _BILLING[profile.provider],
    }


def binding(profile: compute.CloudProfile) -> dict[str, Any]:
    """A new policy or changed billing review invalidates an existing proposal."""
    return {"limits": limits().model_dump(), "billing": alert(profile)["checked"]}


def _runs() -> list[Row]:
    """Check every recorded deployment including older unsettled worker identities."""
    from chemrefine.cloud_run import recent

    return recent(limit=None)


def assess(profile: compute.CloudProfile | None = None, count: int = 0, estimate: float = 0) -> Row:
    """Hold the full estimate while any worker remains active or unconfirmed."""
    controls = limits()
    now = int(time.time())
    open_workers = 0
    reserved = Decimal(0)
    month = Decimal(0)
    warnings = []
    active = []
    for run in _runs():
        try:
            price = Decimal(str(run["estimated_usd"]))
            saved = compute.CloudProfile.model_validate(run["profile"])
            created = run["created"]
            if (
                not price.is_finite()
                or not 0 < price <= Decimal(str(saved.budget_usd))
                or type(created) is not int
                or created < 0
            ):
                raise ValueError
        except (KeyError, ArithmeticError, ValueError):
            raise ConfigError(
                "Review damaged cloud receipts before starting any more work."
            ) from None
        outstanding = [w for w in run["workers"] if w["state"] not in _TERMINAL]
        if created >= now - 30 * 86400 or outstanding:
            month += price
        if not outstanding:
            continue
        reserved += price
        open_workers += len(outstanding)
        for worker in outstanding:
            stamp = worker.get("submitted_at")
            if stamp is not None and (type(stamp) is not int or stamp < 0):
                raise ConfigError("Check the cloud submission time in the original receipt.")
            start = stamp or created
            due = start + (saved.max_minutes + 10) * 60
            state = worker["state"]
            if now >= due or state in ("transfer_failed", "cleanup_required", "recovery_required"):
                warnings.append(
                    f"{worker['cluster']} · {state}. Check the provider for continuing charges."
                )
            active.append(
                {
                    "cluster": worker["cluster"],
                    "provider": saved.provider,
                    "run_id": run["run_id"],
                    "state": state,
                    "deadline": due,
                    "overdue": now >= due,
                }
            )
    blocked = []
    for key, proposed, cap in (
        ("Active workers", Decimal(open_workers + count), controls.workers),
        ("Open estimates", reserved + Decimal(str(estimate)), controls.open_usd),
        ("30-day estimates", month + Decimal(str(estimate)), controls.month_usd),
    ):
        if cap and proposed > Decimal(str(cap)):
            blocked.append(key + " exceed the configured limit.")
        elif cap and proposed * 100 >= Decimal(str(cap)) * controls.warn_percent:
            warnings.append(key + " reached the configured warning threshold.")
    review = alert(profile) if profile else None
    if review and controls.require_alert and not review["current"]:
        blocked.append("Confirm your provider billing controls for this profile.")
    return {
        "policy": controls.model_dump(),
        "active": active,
        "open_workers": open_workers,
        "reserved_usd": float(reserved),
        "month_usd": float(month),
        "alerts": warnings,
        "blocked": blocked,
        "billing": review,
    }


def admit(profile: compute.CloudProfile, count: int, estimate: float) -> None:
    """Called under the root lock before publishing a new admitted run."""
    blocked = assess(profile, count, estimate)["blocked"]
    if blocked:
        raise ConfigError(" ".join(blocked))


def inventory(profile: compute.CloudProfile) -> Row:
    """Compare provider workspace names with receipts. Never adopt by name or delete anything."""
    observed = cloud_provider.list_workers(profile.provider)
    known = {}
    for run in _runs():
        if run["profile"]["provider"] == profile.provider:
            for worker in run["workers"]:
                known[worker["cluster"]] = worker
    rows = []
    for name in sorted(known.keys() | observed.keys()):
        local = known.get(name)
        live = observed.get(name)
        if local is None:
            state = "untracked"
        elif live is None:
            if local["state"] in _TERMINAL:
                continue
            state = "not_visible"
        elif not local["identity"] or local["identity"] != live:
            state = "identity_unconfirmed"
        elif local["state"] in _TERMINAL:
            state = "still_visible"
        else:
            state = "matched"
        rows.append({"cluster": name, "state": state})
    return {"observed": rows, "checked": int(time.time())}


def _reference() -> Path:
    """A dedicated, immutable example, independent from any cluster workspace."""
    return paths.data_home() / "cloud-reference" / "water-v1"


def prepare(name: str) -> Row:
    """Build a normal one-worker proposal offline. Never check credentials or launch here."""
    from chemrefine.cloud_run import preview

    profile = compute.get_cloud(name)
    if profile.cpus < 4 or profile.memory_gb < 8:
        raise ConfigError("The reference needs at least four CPUs and 8 GB per worker.")
    folder = _reference()
    with io.user_write(folder):
        if io.absent(folder):
            portable_files.mkdir_private(folder, parents=True)
            for path, data in workflows.water_inputs().items():
                io.write_tree_file(folder / path, data, mode=0o600)
    plan = preview(name, str(folder), 1)
    if not plan["reference"]:
        raise ConfigError("The saved reference inputs changed.")
    return plan


def reference(source: Path, files: list[str]) -> bool:
    """Only label exact bundled inputs as qualification data."""
    if source != _reference():
        return False
    inputs = workflows.water_inputs()
    if source.resolve() != source or set(inputs) != set(files):
        return False
    for name, body in inputs.items():
        file = source / name
        if (
            file.resolve() != file
            or not portable_files.is_private(file)
            or file.stat().st_size != len(body.encode())
            or file.read_bytes() != body.encode()
        ):
            return False
    return True


def verify_run(run: Row) -> Row:
    """Validate returned geometry and energy separately from teardown and the cloud invoice."""
    if not run.get("reference") or len(run["workers"]) != 1:
        raise ConfigError("Choose a completed one-worker water reference run.")
    worker = run["workers"][0]
    folder = worker.get("result_dir")
    if (
        worker["state"] != "complete"
        or worker["collected_state"] != "complete"
        or not isinstance(folder, str)
        or not re.fullmatch("000(?:-[a-f0-9]{16})?", folder)
    ):
        raise ConfigError("Collection and confirmed release are required first.")
    parent = Path(run["results"]) / folder
    signed = parent.parent.parent / ("result-" + folder + ".sha256")
    if (
        signed.is_symlink()
        or signed.stat().st_size != 64
        or not (worker.get("result_sha256") == signed.read_text("ascii") == wire.pack(parent))
    ):
        raise ConfigError("The local cloud result changed. Review the original receipt.")
    return {
        **measurement(parent),
        "run_id": run["run_id"],
        "provider": run["profile"]["provider"],
        "released": True,
    }


def measurement(parent: Path) -> Row:
    """Validate the full reference output before allowing automatic teardown."""
    root = parent / "000000"
    path = root / "outputs/steps.csv"
    shape = root / "step1.xyz"
    expected = workflows.water_inputs()["step1.xyz"].encode()
    if (
        shape.resolve() != shape
        or shape.stat().st_size != len(expected)
        or shape.read_bytes() != expected
        or path.resolve() != path
        or path.stat().st_size > 1024**2
    ):
        raise ConfigError("Returned reference geometry or table is inconsistent.")
    try:
        reader = csv.DictReader(path.read_text("utf-8").splitlines(), strict=True)
        columns = reader.fieldnames or []
        if not columns or len(set(columns)) != len(columns):
            raise ValueError
        rows = list(reader)
        (row,) = rows
        energy = float(row["Energy (Hartree)"])
        if (
            None in row
            or row["Step"] != "1"
            or row["Energy type"] != "electronic"
            or not math.isfinite(energy)
        ):
            raise ValueError
    except (ValueError, KeyError, TypeError, csv.Error):
        raise ConfigError("Invalid reference energy table.") from None
    ref = workflows.slurm_reference()
    error = abs(energy - ref["energy_hartree"])
    return {
        "energy": energy,
        "error": error,
        "tolerance": ref["tolerance_hartree"],
        "passed": error <= ref["tolerance_hartree"],
    }


def control(body: Row) -> Row:
    """Bounded management requests. No operation here can provision or delete a resource."""
    from chemrefine import cloud_run, tofu

    if body == {"action": "limits"}:
        return assess()
    if (
        body.keys() == {"action", "policy", "confirm"}
        and body["action"] == "save"
        and body["confirm"] is True
        and isinstance(body["policy"], dict)
    ):
        save_limits(body["policy"])
        return assess()
    if (
        body.keys() == {"action", "id"}
        and body["action"] == "verify"
        and isinstance(body["id"], str)
    ):
        try:
            return verify_run(cloud_run.status(body["id"]))
        except OSError:
            raise ConfigError("Cloud results are missing or unreadable.") from None
    name = body.get("name")
    if not isinstance(name, str) or not re.fullmatch("[A-Za-z0-9][A-Za-z0-9_.-]{0,63}", name):
        raise ConfigError("Choose a saved profile or deployment.")
    action = body.get("action")
    if (
        action == "alert"
        and body.keys() == {"action", "name", "confirm"}
        and body["confirm"] is True
    ):
        return alert(compute.get_cloud(name), confirm=True)
    if body.keys() == {"action", "name"}:
        if action == "tofu":
            snapshot = tofu.status(name)
            return {key: snapshot[key] for key in ("name", "phase", "workers")}
        profile = compute.get_cloud(name)
        if action == "profile":
            return assess(profile)
        if action == "inventory":
            return inventory(profile)
        if action == "reference":
            return prepare(name)
        if action == "budgets" and profile.provider == "aws":
            return cloud_provider.aws_notifications()
    raise ConfigError("Unknown cloud management request.")
