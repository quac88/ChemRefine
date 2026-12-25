"""Small Linux-only protocol. One bounded JSON request per local stream socket."""

from __future__ import annotations

import json
import os
import socket
import socketserver
import stat
import struct
import threading
import time
from collections.abc import Iterator
from contextlib import contextmanager
from pathlib import Path
from typing import TYPE_CHECKING, Any, cast

from chemrefine import io, platforms, sharing
from chemrefine.compute import decode_object
from chemrefine.errors import ConfigError, WriteRefusedError

_MAX_BYTES = 4096


def _peer(connection: socket.socket) -> int:
    """Read the kernel's connect-time UID. Never trust a field in the request."""
    credentials = connection.getsockopt(socket.SOL_SOCKET, socket.SO_PEERCRED, 12)
    return int(struct.unpack("=iII", credentials)[1])


def _read(connection: socket.socket) -> dict[str, Any]:
    """Accept one UTF-8 object with unique fields and a bounded line length."""
    # A per-recv timeout alone lets a slow sender monopolize a worker.
    deadline = time.monotonic() + (connection.gettimeout() or 5)
    line = bytearray()
    while not line.endswith(b"\n"):
        remaining = deadline - time.monotonic()
        if remaining <= 0:
            raise TimeoutError
        connection.settimeout(remaining)
        part = connection.recv(_MAX_BYTES + 1 - len(line))
        if not part or len(line) + len(part) > _MAX_BYTES:
            raise ConfigError("Invalid sharing message.")
        line.extend(part)
    return decode_object(bytes(line))


def _send(connection: socket.socket, data: dict[str, Any]) -> None:
    """Use JSON only, without executable deserialization or arbitrary file descriptors."""
    connection.sendall(json.dumps(data, allow_nan=False).encode("utf-8") + b"\n")


class _Handler(socketserver.BaseRequestHandler):
    """Only explicitly public refusal text may cross this trust boundary."""

    def handle(self) -> None:
        """A lost response does not affect a committed submission or reservation."""
        connection = cast(socket.socket, self.request)
        connection.settimeout(5)
        try:
            uid = _peer(connection)
            reply = sharing.respond(cast(_Server, self.server).state, uid, _read(connection))
        except sharing.Refusal as exc:
            reply = {"error": str(exc)}
        except Exception:
            reply = {"error": "Request refused. Check the message or contact the administrator."}
        _send(connection, reply)


# Importing CLI commands must also work on platforms without Unix sockets.
# The authenticated listener refuses an unsupported host before construction.
if TYPE_CHECKING:
    _UnixServer = socketserver.UnixStreamServer
else:
    _UnixServer = getattr(socketserver, "UnixStreamServer", socketserver.BaseServer)


class _Server(socketserver.ThreadingMixIn, _UnixServer):
    """Bound simultaneous work, including stalled clients. Leave extra requests queued."""

    state: Path

    def process_request(self, request: Any, client_address: Any) -> None:
        """Keep the thread count independent of connection bursts."""
        self.slots.acquire()
        super().process_request(request, client_address)

    slots = threading.BoundedSemaphore(8)

    def process_request_thread(self, request: Any, client_address: Any) -> None:
        """Release the slot even if the caller disconnected during launch."""
        try:
            super().process_request_thread(request, client_address)
        finally:
            self.slots.release()

    def handle_error(self, request: Any, client_address: Any) -> None:
        """Discard a broken connection without printing private exception details."""


@contextmanager
def listener(state: Path, endpoint: Path) -> Iterator[_Server]:
    """Bind a group-only pathname in a service-controlled directory. Never unlink a live peer."""
    platforms.require_peer_credentials()
    endpoint = endpoint.absolute()
    try:
        directory = endpoint.parent.stat()
        if (
            endpoint.parent.resolve(strict=True) != endpoint.parent
            or directory.st_uid != os.geteuid()
            or directory.st_mode & 0o022
        ):
            raise ConfigError("Use a protected socket directory on a Linux host.")
        with _Server(str(endpoint), _Handler, bind_and_activate=False) as server:
            server.state = state.absolute()
            server.server_bind()
            try:
                with io.user_write(endpoint):
                    endpoint.chmod(0o660)
                server.server_activate()
                yield server
            finally:
                io.remove_user_file(endpoint)
    except (OSError, WriteRefusedError):
        raise ConfigError("Cannot serve sharing requests. Check the local socket.") from None


def request(endpoint: Path, message: dict[str, Any]) -> dict[str, Any]:
    """Contact only the service that owns the selected local socket."""
    platforms.require_peer_credentials()
    try:
        info = endpoint.lstat()
        if not stat.S_ISSOCK(info.st_mode):
            raise ConfigError("Expected a Linux sharing socket.")
        with socket.socket(socket.AF_UNIX, socket.SOCK_STREAM) as connection:
            connection.settimeout(120)
            connection.connect(str(endpoint))
            if _peer(connection) != info.st_uid:
                raise ConfigError("Sharing service identity mismatch.")
            _send(connection, message)
            result = _read(connection)
    except OSError:
        raise ConfigError(
            "Sharing service unavailable. Check the submission ID before retrying."
        ) from None
    if "error" in result:
        raise ConfigError(result["error"])
    return result
