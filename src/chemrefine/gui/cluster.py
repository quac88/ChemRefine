"""Session-protected Slurm review, admission and recovery on existing SSH clusters."""

from __future__ import annotations

from typing import Any, TypeVar

from flask import Blueprint, current_app, request
from pydantic import Field

from chemrefine import cluster, compute
from chemrefine import remote_wire as wire
from chemrefine.errors import ConfigError

routes = Blueprint("cluster", __name__, url_prefix="/api/cluster")
T = TypeVar("T", bound=wire.Record)


class _Plan(cluster.Allocation):
    """A reviewed workflow folder and explicit scheduler settings."""

    directory: str = Field(min_length=1, max_length=4096, pattern=r"^[^\x00-\x1f]+$")

    def job(self) -> cluster.Allocation:
        """Send resource controls to the cluster, never client paths or approval codes."""
        return cluster.Allocation.model_validate(
            self.model_dump(include=set(cluster.Allocation.model_fields))
        )


class _Launch(_Plan):
    """Submit only the content selected by a one-use review."""

    approve: wire.Digest


class _Run(wire.Record):
    """Reference a local Slurm receipt, never a free-form job number."""

    run_id: wire.ID


class _Cancel(_Run):
    """Cancellation is an independent, explicit request."""

    confirm: bool


def _read(model: type[T]) -> T:
    """Refuse duplicate, extra or malformed request fields."""
    return cluster.parse(model, compute.decode_object(request.get_data()))


@routes.post("/check")
def check() -> dict[str, Any]:
    """Check scheduler and worker access without a submission."""
    return cluster.check(_read(cluster.Connection))


@routes.post("/plan")
def plan() -> dict[str, Any]:
    """Inspect a workflow directory locally and review the requested allocation."""
    data = _read(_Plan)
    return cluster.plan(data.job(), data.directory)


@routes.post("/launch")
def launch() -> dict[str, Any]:
    """Request the exact allocation and inputs after approval."""
    if current_app.config["CHEMREFINE_DESKTOP"]:
        raise ConfigError("Use the desktop Slurm review before submission.")
    data = _read(_Launch)
    return cluster.launch(data.job(), data.directory, data.approve)


@routes.get("/runs")
def runs() -> dict[str, Any]:
    """List local receipts offline."""
    return {"runs": cluster.recent()}


@routes.post("/recover")
def recover() -> dict[str, Any]:
    """Reconnect to an existing Slurm job and verify complete snapshots."""
    return cluster.recover(_read(_Run).run_id)


@routes.post("/cancel")
def cancel() -> dict[str, Any]:
    """Require confirmation and match the saved job before asking Slurm to cancel it."""
    data = _read(_Cancel)
    if not data.confirm:
        raise ConfigError("Confirm cancellation of this Slurm job.")
    return cluster.recover(data.run_id, cancel=True)
