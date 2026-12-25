"""Session-gated SSH and pool controls. Privileged site administration stays in the CLI."""

from __future__ import annotations

from typing import Any, Self

from flask import Blueprint, Response, request
from pydantic import BaseModel, ConfigDict, Field, ValidationError

from chemrefine import compute, pool, pool_store, remote
from chemrefine.errors import ConfigError
from chemrefine.resources import ResourceName

routes = Blueprint("fleet", __name__, url_prefix="/api")


@routes.after_request
def private(response: Response) -> Response:
    """Protect directory names, approvals and operational details from caches."""
    response.cache_control.no_store = True
    return response


class _Request(BaseModel):
    """Strict inputs shared by the review and dispatch routes."""

    model_config = ConfigDict(strict=True, extra="forbid", hide_input_in_errors=True)

    @classmethod
    def read(cls) -> Self:
        """Hide user-supplied fields from diagnostics."""
        try:
            return cls.model_validate(compute.decode_object(request.get_data()))
        except ValidationError:
            raise ConfigError(
                "Invalid execution request. Review the names, folder and approval."
            ) from None


class _Name(_Request):
    """An existing local profile or pool."""

    name: ResourceName


class _Review(_Name):
    """Only saved workflow directories can be staged."""

    directory: str = Field(pattern=r"^[^\x00-\x1f]+$", max_length=4096)


class _Launch(_Review):
    """An exact, one-use review ticket."""

    approve: str = Field(pattern="^[0-9a-f]{64}$")


class _Run(_Request):
    """Only a previously issued run identifier."""

    run_id: str = Field(pattern="^[0-9a-f]{20}$")


@routes.get("/pools")
def pools() -> dict[str, Any]:
    """Return local state only."""
    return {"pools": pool_store.catalog(), "runs": pool.recent()}


@routes.post("/pools")
def add() -> dict[str, Any]:
    """Create a pool without launching anything."""
    pool_store.save(pool_store.parse(compute.decode_object(request.get_data())))
    return pools()


@routes.post("/pools/remove")
def remove() -> dict[str, Any]:
    """Forget this pool definition only."""
    pool_store.remove(_Name.read().name)
    return pools()


@routes.post("/pools/plan")
def plan() -> dict[str, Any]:
    """Preview a pool offline."""
    args = _Review.read()
    return pool.preview(args.name, args.directory)


@routes.post("/pools/launch")
def launch() -> dict[str, Any]:
    """Revalidate a single-use pool plan."""
    args = _Launch.read()
    return pool.launch(args.name, args.directory, None, args.approve)


@routes.post("/pools/stop")
def stop() -> dict[str, Any]:
    """Drain pending work."""
    return pool.stop(_Run.read().run_id)


@routes.post("/pools/recover")
def recover() -> dict[str, Any]:
    """Reconnect only to work that was already issued."""
    return pool.recover(_Run.read().run_id)


@routes.get("/remote")
def receipts() -> dict[str, Any]:
    """Read recent SSH receipts without connecting."""
    return {"runs": remote.recent()}


@routes.post("/remote/plan")
def remote_plan() -> dict[str, Any]:
    """Inspect a workflow directory without contacting a remote host."""
    args = _Review.read()
    return remote.preview(args.name, args.directory)


@routes.post("/remote/launch")
def remote_launch() -> dict[str, Any]:
    """Launch the approved SSH batch."""
    args = _Launch.read()
    return remote.launch(args.name, args.directory, args.approve)


@routes.post("/remote/recover")
def remote_recover() -> dict[str, Any]:
    """Check for completion and securely retrieve results."""
    return remote.recover(_Run.read().run_id)
