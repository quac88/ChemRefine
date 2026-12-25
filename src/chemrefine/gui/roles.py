"""Authenticated scientific planning endpoints. No filesystem, provider or worker requests."""

from __future__ import annotations

from typing import Any

from flask import Blueprint, request

from chemrefine import compute, role_bridge
from chemrefine.errors import ConfigError

routes = Blueprint("roles", __name__, url_prefix="/api/roles")
_LIMIT = 4 * 1024 * 1024


def _body() -> dict[str, Any]:
    """Bound review requests and reject duplicate or ambiguous inputs."""
    data = request.stream.read(_LIMIT + 1)
    if len(data) > _LIMIT or request.args:
        raise ConfigError("Use a JSON role request of at most 4 MiB without query fields.")
    return compute.decode_object(data)


@routes.get("/catalog")
def catalog() -> dict[str, Any]:
    """List available roles and their scientific contracts."""
    return role_bridge.directory()


@routes.post("/preview")
@routes.post("/compile")
def review() -> dict[str, Any]:
    """Compute a nonmutating review, optionally returning executable controls."""
    data = _body()
    if data.keys() != {"config"} or not isinstance(data["config"], dict):
        raise ConfigError("Supply one configuration object.")
    return role_bridge.preview(data["config"], compile_steps=request.path.endswith("/compile"))


@routes.post("/evaluate")
def evaluate() -> dict[str, Any]:
    """Produce a content-bound local result for a review action."""
    from chemrefine import role_actions

    data = _body()
    if data.keys() != {"role", "inputs", "settings"}:
        raise ConfigError("Supply exactly one role, its inputs and its settings.")
    return role_actions.evaluate(data["role"], data["inputs"], data["settings"])
