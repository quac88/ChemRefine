"""Project-scoped immutable chunks and bounded, verifiable scientific file transfers.

The caller authorizes the project and records a validated Payload after upload.
These backends accept neither member-selected storage roots nor arbitrary keys.
"""

from __future__ import annotations

import ast
import fcntl
import hashlib
import os
import re
import stat
import tempfile
from collections.abc import Callable, Iterator
from contextlib import closing
from functools import cached_property
from importlib import import_module
from pathlib import Path
from typing import Annotated, Any, Protocol, Self

import numpy as np
from numpy.typing import NDArray
from pydantic import BaseModel, ConfigDict, Field, ValidationError, model_validator

from chemrefine import io
from chemrefine.errors import CacheError, ConfigError

CHUNK_BYTES = 4 * 1024**2
MAX_CHUNKS = 262_144
MAX_SLICE_BYTES = 64 * 1024**2
_HEADER_LIMIT = 10_000
_NAME = re.compile("[A-Za-z0-9][A-Za-z0-9_.-]{0,63}")
_DIGEST = re.compile("[a-f0-9]{64}")
_UNITS = ("angstrom", "bohr", "nm")
_DTYPES = ("<f4", ">f4", "<f8", ">f8")
_Digest = Annotated[str, Field(pattern=r"^[a-f0-9]{64}$")]
_Dim = Annotated[int, Field(ge=1, le=MAX_CHUNKS * CHUNK_BYTES)]
_Fetch = Callable[[str], bytes]


class Objects(Protocol):
    """Storage within one authorized project. Each chunk has exactly one key."""

    def put(self, project: str, data: bytes) -> str:
        """Write once and return the SHA-256 digest."""

    def get(self, project: str, digest: str) -> bytes:
        """Return one verified chunk or raise."""


def _key(project: str, digest: str) -> str:
    """Derive storage paths only from validated project and content identities."""
    if (
        not isinstance(project, str)
        or not _NAME.fullmatch(project)
        or not isinstance(digest, str)
        or not _DIGEST.fullmatch(digest)
    ):
        raise ConfigError("Invalid object project or digest.")
    return f"{project}/{digest[:2]}/{digest}"


def _digest(data: bytes) -> str:
    """Bound hashing as well as stored object size."""
    if not isinstance(data, bytes) or not 0 < len(data) <= CHUNK_BYTES:
        raise ConfigError("Expected a nonempty chunk of at most 4 MiB.")
    return hashlib.sha256(data).hexdigest()


def _verified(data: bytes, digest: str) -> bytes:
    """Refuse unverified data, regardless of the provider's metadata or ETag."""
    if _digest(data) != digest:
        raise CacheError("Object checksum mismatch.")
    return data


class LocalObjects:
    """Private local storage with one lock per project and digest prefix."""

    def __init__(self, root: Path) -> None:
        self.root = io.expand_user_path(str(root))

    def _path(self, project: str, digest: str, *, create: bool) -> Path:
        """Never follow a symlink into another project or a shared directory."""
        path = self.root / _key(project, digest)
        if self.root.resolve() != self.root:
            raise ConfigError("Choose a local object directory without symlinks.")
        for folder in (self.root, path.parent.parent, path.parent):
            if create:
                with io.user_write(folder):
                    folder.mkdir(mode=0o700, parents=True, exist_ok=True)
            info = folder.lstat()
            if (
                not stat.S_ISDIR(info.st_mode)
                or info.st_uid != os.geteuid()
                or info.st_mode & 0o077
            ):
                raise ConfigError("Use private, owner-controlled object directories.")
        return path

    def put(self, project: str, data: bytes) -> str:
        """Serialize competing publishers and never replace an existing chunk."""
        digest = _digest(data)
        with io.user_write(self.root):
            path = self._path(project, digest, create=True)
            with io.readonly_fd(path.parent, directory=True) as descriptor:
                fcntl.flock(descriptor, fcntl.LOCK_EX)
                try:
                    path.lstat()
                except FileNotFoundError:
                    io.atomic_write(path, data, mode=0o600)
                    os.fsync(descriptor)
                self.get(project, digest)
        return digest

    def get(self, project: str, digest: str) -> bytes:
        """Check file ownership, length and content before releasing bytes."""
        try:
            path = self._path(project, digest, create=False)
            with io.readonly_fd(path) as descriptor:
                info = os.fstat(descriptor)
                if (
                    not stat.S_ISREG(info.st_mode)
                    or info.st_uid != os.geteuid()
                    or info.st_mode & 0o077
                    or info.st_nlink != 1
                    or info.st_size > CHUNK_BYTES
                ):
                    raise CacheError("Expected a private, regular object file.")
                with os.fdopen(descriptor, "rb", closefd=False) as stream:
                    return _verified(stream.read(info.st_size + 1), digest)
        except OSError:
            raise CacheError("Missing or inaccessible local object.") from None


class S3Objects:
    """A private bucket with conditional writes and per-project key prefixes."""

    def __init__(self, bucket: str, *, prefix: str = "chemrefine", client: Any = None) -> None:
        if (
            not re.fullmatch(r"[a-z0-9][a-z0-9.-]{1,61}[a-z0-9]", bucket)
            or ".." in bucket
            or len(prefix) > 256
            or not all(_NAME.fullmatch(p) for p in prefix.split("/"))
        ):
            raise ConfigError("Invalid S3 bucket or object prefix.")
        self.bucket = bucket
        self.prefix = prefix
        self._client = client

    @cached_property
    def client(self) -> Any:
        """Use the operator's configured client only when an S3 operation is requested."""
        if self._client is not None:
            return self._client
        try:
            return import_module("boto3").client("s3")
        except Exception:
            raise ConfigError("Install chemrefine[team] and configure the S3 client.") from None

    def put(self, project: str, data: bytes) -> str:
        """Require conditional PUT. Verify both new and previously uploaded objects."""
        digest = _digest(data)
        key = f"{self.prefix}/{_key(project, digest)}"
        client = self.client
        try:
            client.put_object(Bucket=self.bucket, Key=key, Body=data, IfNoneMatch="*")
        except Exception as error:
            # A racing writer may have published exactly the same content.
            code = getattr(error, "response", {}).get("Error", {}).get("Code")
            if code not in ("PreconditionFailed", "412"):
                raise CacheError("S3 conditional object write failed.") from None
        self.get(project, digest)
        return digest

    def get(self, project: str, digest: str) -> bytes:
        """Cap the actual response body independently of reported content length."""
        key = f"{self.prefix}/{_key(project, digest)}"
        client = self.client
        try:
            response = client.get_object(Bucket=self.bucket, Key=key)
            with closing(response["Body"]) as body:
                data = body.read(CHUNK_BYTES + 1)
        except Exception:
            raise CacheError("Missing or inaccessible S3 object.") from None
        return _verified(data, digest)


def _header(data: bytes) -> tuple[int, str, tuple[int, int, int]]:
    """Decode only a small NPY dictionary. Never invoke a deserializer on array data."""
    try:
        if data[:6] != b"\x93NUMPY" or data[6:8] not in (b"\x01\x00", b"\x02\x00"):
            raise ValueError
        start = 10 if data[6] == 1 else 12
        end = start + int.from_bytes(data[8:start], "little")
        if end > min(len(data), _HEADER_LIMIT) or data[end - 1] != 10:
            raise ValueError
        tree = ast.parse(data[start:end].decode("ascii").strip(), mode="eval").body
        if not isinstance(tree, ast.Dict) or len(tree.keys) != 3:
            raise ValueError
        fields = ast.literal_eval(tree)
        dtype, shape = fields["descr"], fields["shape"]
        if (
            fields["fortran_order"] is not False
            or dtype not in _DTYPES
            or type(shape) is not tuple
            or len(shape) != 3
            or shape[2] != 3
            or not all(type(n) is int and 1 <= n <= MAX_CHUNKS * CHUNK_BYTES for n in shape)
        ):
            raise ValueError
        return end, dtype, shape
    except (LookupError, ValueError, TypeError, SyntaxError, RecursionError, OverflowError):
        raise ConfigError(
            "Expected a C-order float32 or float64 NPY trajectory (frames, atoms, 3)."
        ) from None


def _width(frame_bytes: int) -> int:
    """A data chunk always ends at a frame boundary."""
    if frame_bytes > CHUNK_BYTES:
        raise ValueError("A single frame exceeds the chunk size.")
    return (CHUNK_BYTES // frame_bytes) * frame_bytes


def _finite(data: bytes, dtype: str) -> None:
    """Require finite Cartesian coordinates without loading any other frames."""
    if not np.isfinite(np.frombuffer(data, dtype=dtype)).all():
        raise ConfigError("Trajectory coordinates must be finite.")


class Payload(BaseModel):
    """An ordered file receipt. An NPY header occupies its own first chunk."""

    model_config = ConfigDict(
        strict=True,
        extra="forbid",
        frozen=True,
        hide_input_in_errors=True,
        revalidate_instances="always",
    )
    chunks: tuple[_Digest, ...] = Field(max_length=MAX_CHUNKS)
    size: int = Field(ge=0, le=MAX_CHUNKS * CHUNK_BYTES)
    sha256: _Digest
    unit: str | None = None
    dtype: str | None = None
    shape: tuple[_Dim, _Dim, _Dim] | None = None
    header_bytes: int = Field(0, ge=0, le=_HEADER_LIMIT)

    @model_validator(mode="after")
    def _check_layout(self) -> Self:
        """Reject contradictory lengths and partial trajectory metadata."""
        width = CHUNK_BYTES
        if self.shape is None:
            if self.unit is not None or self.dtype is not None or self.header_bytes:
                raise ValueError("Unexpected array metadata for an opaque file.")
        else:
            if (
                self.unit not in _UNITS
                or self.dtype not in _DTYPES
                or self.header_bytes < 10
                or self.shape[2] != 3
            ):
                raise ValueError("Invalid trajectory metadata.")
            frame_bytes = self.shape[1] * 3 * np.dtype(self.dtype).itemsize
            width = _width(frame_bytes)
            if self.size != self.header_bytes + frame_bytes * self.shape[0]:
                raise ValueError("Trajectory byte length disagrees with its shape.")
        count = (self.size - self.header_bytes + width - 1) // width
        if len(self.chunks) != count + int(bool(self.header_bytes)):
            raise ValueError("Chunk count disagrees with file size.")
        return self

    def chunk_size(self, index: int) -> int:
        """Expected exact byte count of one zero-based chunk."""
        if type(index) is not int or not 0 <= index < len(self.chunks):
            raise ConfigError("Invalid chunk index.")
        width = CHUNK_BYTES
        if self.shape is not None:
            if index == 0:
                return self.header_bytes
            width = _width(self.shape[1] * 3 * np.dtype(self.dtype).itemsize)
            index -= 1
        return min(width, self.size - self.header_bytes - index * width)

    def check_chunk(self, index: int, data: bytes) -> bytes:
        """Verify alignment, checksum and numerical meaning before serving a chunk."""
        if self.chunk_size(index) != len(data):
            raise CacheError("Incorrect object length.")
        _verified(data, self.chunks[index])
        if self.dtype is not None:
            if index == 0:
                if _header(data) != (self.header_bytes, self.dtype, self.shape):
                    raise CacheError("Trajectory header disagrees with the file receipt.")
            else:
                _finite(data, self.dtype)
        return data


def _stamp(info: os.stat_result) -> tuple[int, ...]:
    """Detect a replacement or edit even when the file length is unchanged."""
    return info.st_dev, info.st_ino, info.st_size, info.st_mtime_ns, info.st_ctime_ns


def upload(source: Path, send: Callable[[bytes], str], *, unit: str | None = None) -> Payload:
    """Stream an opaque file, or a Cartesian NPY trajectory when a unit is specified."""
    chunks: list[str] = []
    whole = hashlib.sha256()

    def submit(block: bytes) -> None:
        key = _digest(block)
        if send(block) != key:
            raise CacheError("Unexpected object receipt.")
        chunks.append(key)
        whole.update(block)

    try:
        if source.resolve(strict=True) != source.absolute():
            raise ConfigError("Choose an input file without links.")
        with (
            io.readonly_fd(source) as descriptor,
            os.fdopen(descriptor, "rb", closefd=False) as stream,
        ):
            info = os.fstat(descriptor)
            if not stat.S_ISREG(info.st_mode):
                raise ConfigError("Choose a regular input file.")
            width, header_bytes = CHUNK_BYTES, 0
            dtype, shape = None, None
            if unit is not None:
                if unit not in _UNITS:
                    raise ConfigError("Choose a trajectory unit of angstrom, bohr or nm.")
                prefix = stream.read(_HEADER_LIMIT)
                header_bytes, dtype, shape = _header(prefix)
                frame_bytes = shape[1] * 3 * np.dtype(dtype).itemsize
                if (
                    frame_bytes > CHUNK_BYTES
                    or header_bytes + shape[0] * frame_bytes != info.st_size
                ):
                    raise ConfigError("Invalid trajectory length or frame larger than 4 MiB.")
                width = _width(frame_bytes)
                stream.seek(header_bytes)
            remaining = info.st_size - header_bytes
            if remaining > width * (MAX_CHUNKS - int(bool(header_bytes))):
                raise ConfigError("File exceeds the maximum number of chunks.")
            if header_bytes:
                submit(prefix[:header_bytes])
            while remaining:
                block = stream.read(min(width, remaining))
                if len(block) != min(width, remaining):
                    raise ConfigError("Input file truncated during upload.")
                if dtype is not None:
                    _finite(block, dtype)
                submit(block)
                remaining -= len(block)
            if _stamp(source.lstat()) != _stamp(info):
                raise ConfigError("Input file changed during upload.")
    except OSError:
        raise ConfigError("Cannot read the upload source.") from None
    return Payload(
        chunks=tuple(chunks),
        size=info.st_size,
        sha256=whole.hexdigest(),
        unit=unit,
        dtype=dtype,
        shape=shape,
        header_bytes=header_bytes,
    )


def _checked(payload: Payload) -> Payload:
    """Reject receipts forged via unchecked model construction or copies."""
    try:
        return Payload.model_validate(payload)
    except ValidationError:
        raise ConfigError("Invalid file receipt.") from None


def _stream(payload: Payload, fetch: _Fetch) -> Iterator[bytes]:
    """Check every object and the ordered whole before a complete transfer succeeds."""
    payload = _checked(payload)
    whole = hashlib.sha256()
    for i, key in enumerate(payload.chunks):
        block = payload.check_chunk(i, fetch(key))
        whole.update(block)
        yield block
    if whole.hexdigest() != payload.sha256:
        raise CacheError("File checksum mismatch.")


def verify(payload: Payload, fetch: _Fetch) -> None:
    """Verify the complete receipt without materializing the file."""
    for _ in _stream(payload, fetch):
        pass


def download(payload: Payload, fetch: _Fetch, destination: Path) -> None:
    """Stream to private staging, then install a verified file without overwriting."""
    with io.user_write(destination), tempfile.TemporaryDirectory(dir=destination.parent) as tmp:
        staged = Path(tmp) / "download"
        with staged.open("xb") as stream:
            os.fchmod(stream.fileno(), 0o600)
            for block in _stream(payload, fetch):
                stream.write(block)
            stream.flush()
            os.fsync(stream.fileno())
            observed = os.fstat(stream.fileno())
        if not os.path.samestat(observed, staged.lstat()) or observed.st_size != payload.size:
            raise CacheError("Staged download changed before installation.")
        os.link(staged, destination, follow_symlinks=False)


def frames(payload: Payload, fetch: _Fetch, start: int, stop: int) -> NDArray[Any]:
    """Read [start, stop) Cartesian frames using only verified intersecting objects."""
    payload = _checked(payload)
    if payload.shape is None or payload.dtype is None:
        raise ConfigError("Frame slicing requires an NPY trajectory.")
    count, atoms, _ = payload.shape
    if type(start) is not int or type(stop) is not int or not 0 <= start < stop <= count:
        raise ConfigError("Choose a nonempty frame range inside the trajectory.")
    dtype = np.dtype(payload.dtype)
    frame_bytes = atoms * 3 * dtype.itemsize
    if (stop - start) * frame_bytes > MAX_SLICE_BYTES:
        raise ConfigError("Choose a smaller frame range (maximum 64 MiB).")
    payload.check_chunk(0, fetch(payload.chunks[0]))
    stride = _width(frame_bytes) // frame_bytes
    result = np.empty((stop - start, atoms, 3), dtype=dtype)
    for block in range(start // stride, (stop - 1) // stride + 1):
        raw = payload.check_chunk(block + 1, fetch(payload.chunks[block + 1]))
        first = block * stride
        a, b = max(first, start), min(first + stride, stop)
        values = np.frombuffer(raw, dtype=dtype).reshape(-1, atoms, 3)
        result[a - start : b - start] = values[a - first : b - first]
    return result
