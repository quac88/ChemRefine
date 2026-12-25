"""Read-only access to a separately published results catalog over a Linux socket.

Each authorized connection sends one bounded UTF-8 JSON object followed by
a write shutdown. The reply is a status byte followed by JSON or one bundle.
Only the client can choose an import destination.
"""

from __future__ import annotations

import json
import os
import re
import socket
import socketserver
import stat
import struct
import threading
import time
from collections.abc import Iterator, Sequence
from contextlib import contextmanager, suppress
from pathlib import Path
from typing import TYPE_CHECKING, Annotated, Any, Literal, cast

from pydantic import BaseModel, ConfigDict, Field, TypeAdapter, ValidationError

from chemrefine import io, platforms
from chemrefine.catalog import MAX_BUNDLE_BYTES, Catalog, default_root
from chemrefine.catalog_models import ResultManifest
from chemrefine.compute import decode_object
from chemrefine.errors import ConfigError, WriteRefusedError

_VERSION = "catalog/1"
_REQUEST_BYTES = 4096
_REVISION = r"^[a-f0-9]{64}$"


class _Request(BaseModel):
    """Refuse extra fields, including a user, database, file or destination path."""

    model_config = ConfigDict(strict=True, extra="forbid", hide_input_in_errors=True)
    version: Literal["catalog/1"]


class _Search(_Request):
    """Bound query size and response cardinality independently of the catalog size."""

    action: Literal["search"]
    query: str = Field("", max_length=128, pattern=r"^[^/\\\x00-\x1f\x7f]*$")
    engine: str | None = Field(None, pattern=r"^[A-Za-z0-9][A-Za-z0-9_.-]{0,63}$")
    evidence: Literal["scientific", "cache"] | None = None
    limit: int = Field(50, ge=1, le=100)
    offset: int = Field(0, ge=0, le=2**31 - 1)


class _Read(_Request):
    """Select one immutable revision by its entire digest."""

    action: Literal["show", "fetch"]
    revision: str = Field(pattern=_REVISION)


_REQUEST = TypeAdapter(Annotated[_Search | _Read, Field(discriminator="action")])


def _peer(connection: socket.socket) -> int:
    """Identify the account that opened this connection without accepting a claimed UID."""
    return int(
        struct.unpack("=iII", connection.getsockopt(socket.SOL_SOCKET, socket.SO_PEERCRED, 12))[1]
    )


def _receive(connection: socket.socket, limit: int, seconds: int) -> bytes:
    """Read to EOF with an absolute deadline, including for a slow sender."""
    deadline = time.monotonic() + seconds
    body = bytearray()
    while len(body) <= limit:
        remaining = deadline - time.monotonic()
        if remaining <= 0:
            raise TimeoutError
        connection.settimeout(remaining)
        block = connection.recv(min(65536, limit + 1 - len(body)))
        if not block:
            return bytes(body)
        body.extend(block)
    raise ConfigError("Catalog message exceeds the transfer limit.")


def _answer(db: Catalog, data: bytes) -> bytes:
    """Use closed request types and only public catalog read methods."""
    item = _REQUEST.validate_python(decode_object(data))
    if isinstance(item, _Search):
        rows = db.search(
            item.query,
            engine=item.engine,
            evidence=item.evidence,
            limit=item.limit,
            offset=item.offset,
        )
        return json.dumps({"runs": rows}, allow_nan=False).encode()
    if item.action == "show":
        return db.get(item.revision).model_dump_json().encode()
    return db.bundle(item.revision)


class _Handler(socketserver.BaseRequestHandler):
    """Return a fixed refusal on every error, including database corruption."""

    def handle(self) -> None:
        """Check the caller before reading any request or consulting the database."""
        connection = cast(socket.socket, self.request)
        server = cast(_Server, self.server)
        try:
            if _peer(connection) not in server.members:
                raise PermissionError
            body = _answer(server.db, _receive(connection, _REQUEST_BYTES, 5))
            if len(body) > MAX_BUNDLE_BYTES:
                raise ValueError
        except Exception:
            connection.sendall(b"-")
            return
        connection.settimeout(30)
        connection.sendall(b"+")
        connection.sendall(body)


# Importing CLI commands must also work on platforms without Unix sockets.
# The authenticated listener refuses an unsupported host before construction.
if TYPE_CHECKING:
    _UnixServer = socketserver.UnixStreamServer
else:
    _UnixServer = getattr(socketserver, "UnixStreamServer", socketserver.BaseServer)


class _Server(socketserver.ThreadingMixIn, _UnixServer):
    """Keep a small, fixed upper bound on the number of concurrent responses."""

    db: Catalog
    members: frozenset[int]
    slots: threading.BoundedSemaphore

    def process_request(self, request: Any, client_address: Any) -> None:
        """Apply back pressure before spawning another worker."""
        self.slots.acquire()
        super().process_request(request, client_address)

    def process_request_thread(self, request: Any, client_address: Any) -> None:
        """Free the slot even on a timeout or interrupted transfer."""
        try:
            super().process_request_thread(request, client_address)
        finally:
            self.slots.release()

    def handle_error(self, request: Any, client_address: Any) -> None:
        """A disconnected peer needs no traceback or further response."""


@contextmanager
def listener(root: Path, endpoint: Path, uids: Sequence[int] = ()) -> Iterator[_Server]:
    """Serve only an operator-prepared project. Omitted UIDs permit the owner alone."""
    platforms.require_peer_credentials()
    owner = os.geteuid()
    members = uids or (owner,)
    if any(type(uid) is not int or not 0 <= uid < 2**32 - 1 or uid == 65534 for uid in members):
        raise ConfigError("Invalid catalog member UID.")
    endpoint = endpoint.absolute()
    try:
        db = Catalog(root)
        if db.root.resolve() == default_root().resolve():
            raise ConfigError("Publish a separate project catalog. The default catalog is private.")
        directory = endpoint.parent.stat()
        if (
            endpoint.parent.resolve(strict=True) != endpoint.parent
            or directory.st_uid != owner
            or directory.st_mode & 0o022
        ):
            raise ConfigError("Use a protected, operator-owned catalog socket directory.")
        db.verify()
        with _Server(str(endpoint), _Handler, bind_and_activate=False) as server:
            server.db = db
            server.members = frozenset(members)
            server.slots = threading.BoundedSemaphore(4)
            server.server_bind()
            identity = endpoint.lstat()
            try:
                with io.user_write(endpoint):
                    endpoint.chmod(0o660)
                server.server_activate()
                yield server
            finally:
                with suppress(FileNotFoundError):
                    if os.path.samestat(identity, endpoint.lstat()):
                        io.remove_user_file(endpoint)
    except (OSError, RuntimeError, WriteRefusedError):
        raise ConfigError("Cannot serve the catalog. Check the project and socket.") from None


def _request(endpoint: Path, **selectors: Any) -> bytes:
    """Send one validated request, checking the service against its socket's owner."""
    platforms.require_peer_credentials()
    try:
        message = (
            _REQUEST.validate_python({"version": _VERSION, **selectors}).model_dump_json().encode()
        )
    except ValidationError:
        raise ConfigError("Invalid catalog filters or revision.") from None
    try:
        info = endpoint.lstat()
        if not stat.S_ISSOCK(info.st_mode) or info.st_mode & 0o007:
            raise ConfigError("Expected a protected catalog socket.")
        with socket.socket(socket.AF_UNIX, socket.SOCK_STREAM) as connection:
            connection.settimeout(5)
            connection.connect(str(endpoint))
            if _peer(connection) != info.st_uid:
                raise ConfigError("Catalog service identity mismatch.")
            connection.sendall(message)
            connection.shutdown(socket.SHUT_WR)
            response = _receive(connection, MAX_BUNDLE_BYTES + 1, 60)
    except OSError:
        raise ConfigError("Catalog unavailable. Check the socket and your access.") from None
    if len(response) < 2 or response[:1] != b"+":
        raise ConfigError("Catalog request refused. Check your access and the selected revision.")
    return response[1:]


def search(
    endpoint: Path,
    query: str = "",
    *,
    engine: str | None = None,
    evidence: str | None = None,
    limit: int = 50,
    offset: int = 0,
) -> list[dict[str, Any]]:
    """Search a shared project without exposing the caller's local catalog."""
    data = _request(
        endpoint,
        action="search",
        query=query,
        engine=engine,
        evidence=evidence,
        limit=limit,
        offset=offset,
    )
    reply = decode_object(data)
    rows = reply.get("runs")
    if (
        set(reply) != {"runs"}
        or not isinstance(rows, list)
        or len(rows) > limit
        or any(
            not isinstance(r, dict)
            or not isinstance(r.get("revision"), str)
            or not re.fullmatch(_REVISION, r["revision"])
            for r in rows
        )
    ):
        raise ConfigError("Malformed catalog search response.")
    return rows


def get(endpoint: Path, revision: str) -> ResultManifest:
    """Return the validated manifest only if it matches the requested revision."""
    data = _request(endpoint, action="show", revision=revision)
    try:
        result = ResultManifest.model_validate_json(data)
    except ValidationError:
        raise ConfigError("Malformed catalog manifest.") from None
    if result.revision != revision:
        raise ConfigError("Catalog revision mismatch.")
    return result


def pull(endpoint: Path, revision: str, destination: Catalog) -> dict[str, Any]:
    """Pull one revision and require the local importer to check its identity."""
    data = _request(endpoint, action="fetch", revision=revision)
    return destination.ingest_bundle(data, expected_revision=revision)
