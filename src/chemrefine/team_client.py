"""One project client for the desktop, CLI and authenticated team service."""

from __future__ import annotations

import base64
import hashlib
import http.client
import os
import re
import stat
from contextlib import closing
from pathlib import Path
from typing import TYPE_CHECKING, Any
from urllib.parse import urlsplit

from chemrefine import io
from chemrefine.catalog_models import canonical
from chemrefine.compute import decode_object
from chemrefine.errors import ConfigError

if TYPE_CHECKING:
    from chemrefine.team import Team

MAX_REQUEST = 48 * 1024 * 1024
TOKEN = re.compile(r"[A-Za-z0-9_-]{43,128}")


def private_file(path: Path) -> bytes:
    """Read only small owner-controlled credential files outside workflow definitions."""
    try:
        with io.readonly_fd(path) as fd:
            info = os.fstat(fd)
            if (
                not stat.S_ISREG(info.st_mode)
                or info.st_uid != os.geteuid()
                or info.st_mode & 0o077
                or info.st_nlink != 1
                or info.st_size > 1048576
            ):
                raise OSError
            return os.read(fd, info.st_size)
    except OSError:
        raise ConfigError("Use a private, owner-only credentials file without links.") from None


class Client:
    """Use local storage by default. A remote target never falls back to a local project."""

    def __init__(self, *, local: Team | None = None, url: str = "", token: str = "") -> None:
        """Bind explicit connection settings, with no ambient provider identity on requests."""
        self._local = local
        self._url = url
        self._token = token
        destination = str(local.database.root) if local else url
        self.identity = hashlib.sha256(canonical([destination, token])).hexdigest()

    def call(self, action: str, **fields: Any) -> dict[str, Any]:
        """Invoke a bounded command with an actor chosen by the service."""
        if self._local is not None:
            return self._local.call("local", action, **fields)
        request = canonical({"version": 1, "action": action, **fields})
        if len(request) > MAX_REQUEST:
            raise ConfigError("Project request is too large. Use chunked artifact upload.")
        try:
            address = urlsplit(self._url)
            if (
                address.username is not None
                or address.password is not None
                or not address.hostname
                or address.path not in ("", "/")
                or address.query
                or address.fragment
                or not TOKEN.fullmatch(self._token)
            ):
                raise ValueError
            conn: http.client.HTTPConnection
            if address.scheme == "https":
                conn = http.client.HTTPSConnection(address.hostname, address.port, timeout=180)
            elif address.scheme == "http" and address.hostname in {"127.0.0.1", "::1"}:
                conn = http.client.HTTPConnection(address.hostname, address.port, timeout=180)
            else:
                raise ValueError
            with closing(conn):
                conn.request(
                    "POST",
                    "/v1/team",
                    body=request,
                    headers={
                        "Content-Type": "application/json",
                        "Authorization": "Bearer " + self._token,
                    },
                )
                with closing(conn.getresponse()) as response:
                    if response.status != 200:
                        raise ConfigError(
                            "Project service refused the request. Check credentials and access."
                        )
                    data = response.read(MAX_REQUEST + 1)
                    if len(data) > MAX_REQUEST:
                        raise ValueError
                reply = decode_object(data)
        except (OSError, ValueError, http.client.HTTPException):
            raise ConfigError(
                "Cannot reach the team service. Check the HTTPS origin and credentials."
            ) from None
        if "error" in reply:
            raise ConfigError("Project operation refused. Check permissions, revision and inputs.")
        return reply

    def send(self, project: str, data: bytes) -> str:
        """Prove possession of the full chunk before receiving a staging receipt."""
        key = str(
            self.call("stage", project=project, data=base64.b64encode(data).decode()).get("digest")
        )
        if key != hashlib.sha256(data).hexdigest():
            raise ConfigError("The team service returned a conflicting chunk identity.")
        return key

    def fetch(self, project: str, revision: str, index: int) -> bytes:
        """Read a chunk by authorized revision and ordinal, never by a bare object key."""
        try:
            return base64.b64decode(
                self.call("fetch", project=project, revision=revision, index=index)["data"],
                validate=True,
            )
        except (TypeError, ValueError, KeyError):
            raise ConfigError("Invalid chunk response.") from None


def connect(remote: bool = False) -> Client:
    """Bind to the workstation or the explicitly configured network service."""
    if remote:
        filename = os.environ.get("CHEMREFINE_TEAM_TOKEN_FILE", "")
        url = os.environ.get("CHEMREFINE_TEAM_URL", "")
        if not url or not Path(filename).is_absolute():
            raise ConfigError("Set CHEMREFINE_TEAM_URL and an absolute CHEMREFINE_TEAM_TOKEN_FILE.")
        token = private_file(Path(filename)).strip()
        if not token.isascii() or not TOKEN.fullmatch(token.decode()):
            raise ConfigError("Invalid project token file.")
        return Client(url=url, token=token.decode())
    from chemrefine.catalog import default_root
    from chemrefine.team import Team

    return Client(local=Team.local(default_root().parent / "projects"))
