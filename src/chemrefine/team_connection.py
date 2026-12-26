"""An optional desktop-only coordinator reference. Credentials stay in the operating system."""

from __future__ import annotations

import hashlib
import os
import re
from typing import Any

from chemrefine import credential_store, io, paths, portable_files
from chemrefine import remote_wire as wire
from chemrefine.errors import ConfigError
from chemrefine.team_client import TOKEN, Client, connect

_SERVICE = "team"
_ORIGIN = re.compile(
    r"(?:https://[A-Za-z0-9][A-Za-z0-9.-]*|https?://(?:127\.0\.0\.1|\[::1\]))(?::[0-9]{1,5})?"
)


def _reference(origin: str) -> str:
    """Bind a credential to its exact destination, including a nonstandard port."""
    if len(origin) > 1024 or not _ORIGIN.fullmatch(origin):
        raise ConfigError("Use an HTTPS team origin without a path, or a local loopback service.")
    return hashlib.sha256(origin.encode()).hexdigest()


class Address(wire.Record):
    """Only the nonsecret service origin is persisted on disk."""

    origin: str


def _configured() -> bool:
    """Never override an administrator's client configuration."""
    return bool(
        os.environ.get("CHEMREFINE_TEAM_URL") or os.environ.get("CHEMREFINE_TEAM_TOKEN_FILE")
    )


def _saved() -> str:
    """Read local metadata without accessing the vault."""
    path = paths.config_home() / "team-origin.json"
    return "" if io.absent(path) else wire.load(path, Address).origin


def desktop_client() -> Client:
    """Load a token only on explicit selection of the remote service."""
    if _configured() or not (origin := _saved()):
        return connect(remote=True)
    secret = credential_store.get(_SERVICE, _reference(origin))
    if not secret:
        raise ConfigError("Unlock or reconnect the saved team credential.")
    return Client(url=origin, token=secret)


def configure(data: dict[str, Any]) -> dict[str, Any]:
    """Probe before saving, suppress all remote details and never echo a token."""
    if data == {"action": "status"}:
        return {"managed": _configured(), "origin": _saved() if not _configured() else ""}
    if _configured() or data.get("confirm") is not True or not isinstance(data.get("origin"), str):
        raise ConfigError(
            "The coordinator is managed externally or the connection was not confirmed."
        )
    origin = data["origin"].strip().rstrip("/")
    key = _reference(origin)
    path = paths.config_home() / "team-origin.json"
    if (
        data.keys() == {"action", "origin", "confirm"}
        and data["action"] == "forget"
        and origin == _saved()
    ):
        credential_store.delete(_SERVICE, key)
        io.remove_user_file(path)
        return {"origin": ""}
    if (
        data.keys() != {"action", "origin", "token", "confirm"}
        or data["action"] != "link"
        or _saved()
        or not isinstance(data["token"], str)
        or not TOKEN.fullmatch(data["token"])
    ):
        raise ConfigError("Check the team token or forget the current connection first.")
    info = Client(url=origin, token=data["token"]).call("projects")
    if not isinstance(info.get("projects"), list) or not isinstance(info.get("actor"), str):
        raise ConfigError("Unexpected team service response.")
    with io.user_write(path):
        portable_files.mkdir_private(path.parent, parents=True, exist_ok=True)
        with portable_files.directory_lock(path.parent, exclusive=True):
            if not io.absent(path):
                raise ConfigError("A team connection is already saved.")
            credential_store.save(_SERVICE, key, data["token"])
            try:
                wire.save(path, Address(origin=origin))
            except Exception:
                credential_store.delete(_SERVICE, key)
                raise
    return {"origin": origin, "linked": True}
