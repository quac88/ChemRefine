"""Desktop cache of pinned Linux CPU wheels for a disconnected worker.

Only the catalog shipped with the desktop may choose archives. Nothing received
over SSH or HTTP can supply a filename, change the source or relax verification.
"""

from __future__ import annotations

import hashlib
import http.client
import importlib
import json
import math
import os
import ssl
from collections.abc import Callable
from pathlib import Path
from typing import BinaryIO, Literal

from pydantic import BaseModel, ConfigDict, Field, ValidationError

from chemrefine import io, paths, portable_files
from chemrefine.errors import ConfigError

CATALOG = Path(__file__).with_name("data") / "worker_wheels.json"
SUPPORTED = ("3.11", "3.12")
ENGINES = {
    item.stem: item
    for plugin, folder in io.entries(Path(__file__).with_name("engines"))
    if folder and not plugin.name.startswith("_") and io.dir_there(plugin / "worker-wheels")
    for item, subdir in io.entries(plugin / "worker-wheels")
    if not subdir and item.suffix == ".json"
}
EXTRAS = ("core", *ENGINES)
SOURCE = "files.pythonhosted.org"
Progress = Callable[[str, int, int], None]

# The host selects an ABI, never a URL. Check it again when receiving the payload.
PROBE = """import os, platform, sys, sysconfig
try:
    libc = os.confstr("CS_GNU_LIBC_VERSION").split()
    valid = (sys.platform == "linux" and platform.machine() == "x86_64"
             and sys.implementation.name == "cpython" and libc[0] == "glibc"
             and tuple(map(int, libc[1].split(".")[:2])) >= (2, 28)
             and not sysconfig.get_config_var("Py_GIL_DISABLED"))
except (AttributeError, OSError, TypeError, IndexError, ValueError):
    valid = False
print("worker-platform", "%s.%s" % sys.version_info[:2] if valid else "unsupported")
"""


class Archive(BaseModel):
    """One bounded binary artifact in the desktop's immutable catalog."""

    model_config = ConfigDict(strict=True, extra="forbid")
    path: str = Field(
        pattern=r"^/packages/[a-f0-9]{2}/[a-f0-9]{2}/[a-f0-9]{60}/[A-Za-z0-9][A-Za-z0-9._+-]*\.whl$"
    )
    sha256: str = Field(pattern=r"^[0-9a-f]{64}$")
    size: int = Field(gt=0, le=128 * 1024**2)

    @property
    def filename(self) -> str:
        """Return the portable basename used in both validation passes."""
        return self.path.rsplit("/", 1)[-1]


def catalog(python: str, extra: str) -> list[Archive]:
    """Select one complete dependency graph with no online fallback."""
    if python not in SUPPORTED or extra not in EXTRAS:
        raise ConfigError(
            "Offline setup requires a supported engine on Linux x86-64, glibc 2.28+ and "
            "CPython 3.11 or 3.12. Choose a supported host or download on the host."
        )
    try:
        names = []
        files = []
        for path in [CATALOG] if extra == "core" else [CATALOG, ENGINES[extra]]:
            data = json.loads(path.read_bytes())
            for name in data["targets"][python]:
                names.append(name)
                files.append(Archive.model_validate(data["files"][name]))
        if (
            not files
            or len(files) > 100
            or len(set(names)) != len(names)
            or names != [f.filename for f in files]
            or sum(f.size for f in files) > 512 * 1024**2
        ):
            raise ValueError
        return files
    except (KeyError, TypeError, OSError, ValidationError, ValueError):
        raise ConfigError(
            "Invalid worker wheel catalog. Repair the desktop installation."
        ) from None


def _download(archive: Archive) -> bytes:
    """Fetch one bounded wheel from the PyPI CDN, refusing redirects and cleartext."""
    from certifi import where

    context = ssl.create_default_context()
    context.load_verify_locations(cafile=where())
    client = http.client.HTTPSConnection(SOURCE, timeout=90, context=context)
    try:
        client.request("GET", archive.path)
        response = client.getresponse()
        if response.status != 200:
            raise ConfigError(
                "Desktop wheel download failed. Check access to files.pythonhosted.org."
            )
        return response.read(archive.size + 1)
    finally:
        client.close()


def _verified(folder: Path, item: Archive) -> tuple[bytes, Literal["cached", "downloaded"]]:
    """Use the checked bytes themselves, including after a cache hit or cache repair."""
    location = folder / item.sha256
    try:
        with io.readonly_fd(location) as fd, os.fdopen(fd, "rb", closefd=False) as stream:
            if not portable_files.is_private(fd):
                raise ConfigError("Check the permissions of the private desktop wheel cache.")
            data = stream.read(item.size + 1)
        if len(data) == item.size and hashlib.sha256(data).hexdigest() == item.sha256:
            return data, "cached"
    except FileNotFoundError:
        pass
    data = _download(item)
    if len(data) != item.size or hashlib.sha256(data).hexdigest() != item.sha256:
        raise ConfigError("Wheel integrity check failed. Nothing has been uploaded.")
    with io.user_write(location):
        io.atomic_write(location, data, mode=0o600)
    return data, "downloaded"


def assemble(python: str, extra: str, output: BinaryIO, emit: Progress) -> str:
    """Append a length-delimited wheel set and return its independent manifest digest."""
    files = catalog(python, extra)
    header = json.dumps([python, [[f.filename, f.size, f.sha256] for f in files]]).encode() + b"\n"
    output.write(header)
    folder = paths.data_home() / "worker-wheels"
    portable_files.mkdir_private(folder, parents=True, exist_ok=True)
    for index, item in enumerate(files, 1):
        emit("downloading", index - 1, len(files))
        data, origin = _verified(folder, item)
        output.write(data)
        emit(origin, index, len(files))
    return hashlib.sha256(header).hexdigest()


def prepare_local(extra: str, folder: Path, emit: Progress) -> list[str]:
    """Materialize the pinned binary wheels for a private local CPU interpreter."""
    files = catalog("3.12", extra)
    cache = paths.data_home() / "worker-wheels"
    portable_files.mkdir_private(cache, parents=True, exist_ok=True)
    resolved = []
    for pos, item in enumerate(files, 1):
        emit("downloading", pos - 1, len(files))
        data, where = _verified(cache, item)
        destination = folder / item.filename
        io.write_tree_file(destination, data, mode=0o600)
        resolved.append(str(destination))
        emit(where, pos, len(files))
    return resolved


def verify_backend(extra: str) -> None:
    """Import the engine-owned probe from the installed worker, if declared."""
    if extra in ENGINES:
        name = json.loads(ENGINES[extra].read_bytes())["import_name"]
        importlib.import_module(name)


def options() -> dict[str, dict[str, int]]:
    """Describe only profiles supplied by the installed wheel. Use the larger ABI estimate."""
    items = {}
    for extra in EXTRAS:
        sets = [catalog(v, extra) for v in SUPPORTED]
        items[extra] = {
            "count": max(len(s) for s in sets),
            "mib": math.ceil(max(sum(f.size for f in s) for s in sets) / 1024**2),
        }
    return items
