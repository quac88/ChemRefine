"""Compute profile endpoints protected by the GUI's session token gate."""

from __future__ import annotations

from typing import Any

from flask import Blueprint, Response, request

from chemrefine import compute
from chemrefine.errors import ConfigError

routes = Blueprint("compute", __name__, url_prefix="/api/compute")


@routes.after_request
def private(response: Response) -> Response:
    """Keep account references, hostnames and device lists out of HTTP caches."""
    response.cache_control.no_store = True
    return response


@routes.get("")
def index() -> dict[str, Any]:
    """List profiles and local capabilities without any provider requests."""
    return compute.inventory()


@routes.post("")
def create() -> dict[str, Any]:
    """Create one profile from the same schema used for saved records."""
    return compute.add(compute.decode_object(request.get_data()))


@routes.delete("/<name>")
def delete(name: str) -> dict[str, Any]:
    """Remove a saved reference by name."""
    return compute.remove(name)


@routes.post("/check")
def check() -> dict[str, Any]:
    """Query the named account only when explicitly requested."""
    from chemrefine.compute_ibm import check_ibm

    body = compute.decode_object(request.get_data())
    if body.keys() != {"name"}:
        raise ConfigError("Supply only the name of a saved service.")
    service = compute.get_service(body["name"])
    return check_ibm(service.account, service.instance)
