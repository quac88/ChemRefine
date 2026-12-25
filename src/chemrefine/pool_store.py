"""Private, versioned pool configuration and deployment directories."""

from __future__ import annotations

import fcntl
import json
import os
import re
import stat
from collections.abc import Iterator
from contextlib import contextmanager
from pathlib import Path
from typing import Any

from chemrefine import compute, io
from chemrefine.errors import ConfigError
from chemrefine.pool_policy import ComputePool


def check_directory(path: Path) -> None:
    """Reject writable, shared or redirected run directories."""
    info = path.lstat()
    if not stat.S_ISDIR(info.st_mode) or info.st_uid != os.geteuid() or info.st_mode & 0o077:
        raise ConfigError("Use a private user-owned pool directory with mode 0700.")


def state_root() -> Path:
    """Keep managed runs outside workflow input directories."""
    base = Path(os.environ.get("XDG_STATE_HOME", ""))
    if not base.is_absolute():
        base = Path.home() / ".local/state"
    return base / "chemrefine/pools"


def run_path(run_id: str) -> Path:
    """Only local IDs can identify pool deployments."""
    if not re.fullmatch("[0-9a-f]{20}", run_id):
        raise ConfigError("Invalid pool run ID.")
    root = state_root()
    try:
        check_directory(root)
        check_directory(root / run_id)
    except OSError:
        raise ConfigError("Unknown or inaccessible pool run.") from None
    return root / run_id


def read(path: Path) -> dict[str, Any]:
    """Read a single complete private record."""
    try:
        info = path.lstat()
        if (
            not stat.S_ISREG(info.st_mode)
            or info.st_nlink != 1
            or info.st_uid != os.geteuid()
            or info.st_mode & 0o077
        ):
            raise ConfigError("Pool records must be private regular files.")
        return compute.decode_object(path.read_bytes())
    except OSError:
        raise ConfigError("Could not read pool record. Check the name and permissions.") from None


def write(path: Path, data: dict[str, Any]) -> None:
    """Record a transition without leaving partial JSON after a crash."""
    with io.user_write(path):
        io.atomic_write(path, json.dumps(data, allow_nan=False).encode(), mode=0o600)


def parse(data: dict[str, Any]) -> ComputePool:
    """Decode a strict pool definition without exposing untrusted fields in diagnostics."""
    try:
        return ComputePool.model_validate_json(json.dumps(data, allow_nan=False))
    except (TypeError, ValueError):
        raise ConfigError(
            "Invalid pool. Check names, forecast minutes, unique members and policy limits."
        ) from None


def _directory() -> Path:
    """Use a separate store so existing compute.json files stay compatible."""
    return compute.config_directory() / "pools"


def _file(name: str) -> Path:
    """Accept a bare pool name only."""
    if not re.fullmatch("[A-Za-z0-9][A-Za-z0-9_.-]{0,63}", name):
        raise ConfigError("Invalid pool name.")
    return _directory() / f"{name}.json"


def load(name: str) -> ComputePool:
    """Resolve a pool on the local machine without contacting any resources."""
    path = _file(name)
    try:
        compute.check_config_directory(path.parent.parent)
        check_directory(path.parent)
    except OSError:
        raise ConfigError("No accessible pool directory.") from None
    pool = parse(read(path))
    if pool.name != name:
        raise ConfigError("Pool identity mismatch.")
    return pool


def catalog() -> list[dict[str, Any]]:
    """Return saved pools with no provider credentials or host aliases."""
    return [
        load(path.stem).model_dump(mode="json")
        for path, _ in io.tree_entries(_directory())
        if path.suffix == ".json"
    ]


@contextmanager
def _locked() -> Iterator[None]:
    """Serialize updates on a stable lock file."""
    root = _directory()
    with io.user_write(root):
        compute.check_config_directory(root.parent, create=True)
        root.mkdir(mode=0o700, exist_ok=True)
        check_directory(root)
        fd = os.open(root / ".lock", os.O_CREAT | os.O_RDWR | os.O_NOFOLLOW, 0o600)
        with os.fdopen(fd, "r+b") as lock:
            fcntl.flock(lock, fcntl.LOCK_EX)
            yield


def save(pool: ComputePool) -> None:
    """Create a pool using existing profile names. Never implicitly replace one."""
    path = _file(pool.name)
    destinations = set()
    for member in pool.members:
        target = compute.get_resource(member.profile)
        if target.kind == "elastic":
            if not pool.policy.allow_cloud or member.hourly_usd:
                raise ConfigError("Enable cloud use and take the rate from the cloud profile.")
            continue
        profile = compute.get_target(member.profile)
        address = profile.host.casefold() if profile.host else target.kind
        if address in destinations:
            raise ConfigError("A pool can only include each host or local scheduler once.")
        destinations.add(address)
    with _locked():
        if not io.absent(path):
            raise ConfigError("Pool already exists. Choose another name.")
        write(path, pool.model_dump(mode="json"))


def remove(name: str) -> None:
    """Remove a saved definition only. In-flight work owns its recorded plan."""
    with _locked():
        load(name)
        io.remove_user_file(_file(name))
