"""Private team coordinator. Serve only behind the operator's TLS endpoint."""

from __future__ import annotations

import hashlib
import os
import re
import secrets
from pathlib import Path
from typing import Any

from chemrefine import io
from chemrefine.compute import decode_object
from chemrefine.errors import ChemRefineError, ConfigError
from chemrefine.team import Team
from chemrefine.team_client import MAX_REQUEST, TOKEN, private_file
from chemrefine.team_objects import S3Objects
from chemrefine.team_store import Database

_ACTOR = re.compile("[A-Za-z0-9][A-Za-z0-9_.-]{0,63}")


def generate_key(destination: Path) -> str:
    """Write a random bearer token once and return only its registration fingerprint."""
    data = secrets.token_urlsafe(32).encode()
    with io.user_write(destination):
        fd = os.open(destination, os.O_WRONLY | os.O_CREAT | os.O_EXCL | os.O_NOFOLLOW, 0o600)
        with os.fdopen(fd, "wb") as stream:
            stream.write(data + b"\n")
    return hashlib.sha256(data).hexdigest()


def _authenticate(keys: Path, header: str) -> str:
    """Read fresh token fingerprints for every call so rotation needs no restart."""
    users = decode_object(private_file(keys))
    scheme, _, token = header.partition(" ")
    if scheme != "Bearer" or not TOKEN.fullmatch(token):
        raise ConfigError("Missing credential.")
    fingerprint = hashlib.sha256(token.encode()).hexdigest()
    matches = [
        k
        for k, v in users.items()
        if _ACTOR.fullmatch(k)
        and isinstance(v, str)
        and v.isascii()
        and secrets.compare_digest(v, fingerprint)
    ]
    if len(matches) != 1:
        raise ConfigError("Unrecognized or ambiguous credential.")
    return matches[0]


def create_app(team: Team, keys: Path) -> Any:
    """Create the authenticated project endpoint with no browser or filesystem routes."""
    from flask import Flask, Response, request

    app = Flask(__name__, static_folder=None)
    app.config["MAX_CONTENT_LENGTH"] = MAX_REQUEST

    @app.after_request
    def private(response: Response) -> Response:
        """Prevent caching of scientific records and authorization decisions."""
        response.cache_control.no_store = True
        return response

    @app.post("/v1/team")
    def command() -> Any:
        """Authenticate the connection independently of all supplied operation fields."""
        try:
            actor = _authenticate(keys, request.headers.get("Authorization", ""))
        except ChemRefineError:
            return {"error": "Authorization required."}, 401
        if not request.is_json or request.args:
            return {"error": "Expected JSON only."}, 400
        try:
            body = decode_object(request.get_data())
            if type(body.get("version")) is not int or body.pop("version") != 1 or "actor" in body:
                return {"error": "Invalid protocol or identity."}, 400
            return team.call(actor, **body)
        except (TypeError, ValueError, KeyError):
            return {"error": "Invalid operation."}, 400
        except ConfigError:
            return {"error": "Project operation refused."}
        except Exception:
            # Do not expose object paths, driver details, process environment
            # or SDK exceptions to a caller.
            return {"error": "Service could not complete this request."}, 503

    return app


def serve(keys: Path, port: int) -> None:
    """Run a loopback WSGI service with a dedicated PostgreSQL database and S3 bucket."""
    try:
        from waitress import serve as start
    except ImportError:
        raise ConfigError("Install the team extra on the coordinator.") from None
    registry = decode_object(private_file(keys))
    dsn = os.environ.get("CHEMREFINE_TEAM_DSN", "")
    bucket = os.environ.get("CHEMREFINE_TEAM_BUCKET", "")
    if not registry or not dsn or not bucket:
        raise ConfigError("Configure member keys, CHEMREFINE_TEAM_DSN and CHEMREFINE_TEAM_BUCKET.")
    store = S3Objects(bucket, prefix=os.environ.get("CHEMREFINE_TEAM_PREFIX", "chemrefine"))
    server = Team(Database(dsn=dsn), store)
    start(
        create_app(server, keys),
        host="127.0.0.1",
        port=port,
        max_request_body_size=MAX_REQUEST,
        threads=8,
        expose_tracebacks=False,
    )
