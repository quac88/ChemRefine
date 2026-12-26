"""Local support exports constructed only from fixed categories, counts and version fields."""

from __future__ import annotations

import hashlib
import json
import os
import re
import secrets
import shutil
import sys
import threading
import time
from importlib import metadata
from pathlib import Path
from typing import Any

from chemrefine import (
    __version__,
    compute,
    desktop_updates,
    environments,
    io,
    paths,
    platforms,
    portable_files,
    worker_progress,
)
from chemrefine.errors import ChemRefineError, ConfigError
from chemrefine.gui import jobs

Row = dict[str, Any]
_TROUBLE = (ChemRefineError, OSError, KeyError, TypeError, ValueError)
_VERSION = r"\d+(?:\.\d+){1,3}(?:(?:\.dev|a|b|rc|\.post)\d+)?"
_DEPENDENCIES = ("ase", "flask", "numpy", "pydantic", "pywebview", "pyyaml", "scipy")


def _versions() -> dict[str, str]:
    """Discard all local version suffixes and any nonstandard metadata."""
    values = {}
    for key in _DEPENDENCIES:
        try:
            raw = metadata.version(key).partition("+")[0]
            values[key] = raw if re.fullmatch(_VERSION, raw, re.ASCII) else "unknown"
        except metadata.PackageNotFoundError:
            values[key] = "absent"
    return values


def _setups() -> dict[str, int]:
    """Count the last known phases. Never copy arbitrary text, file names, or stage values."""
    tally: dict[str, int] = {}
    for path, directory in io.tree_entries(paths.state_home() / "worker-setup"):
        if directory or not re.fullmatch(r"[a-f0-9]{24}\.json", path.name):
            continue
        status = "unreadable"
        try:
            if portable_files.is_private(path) and path.stat().st_size <= 2**20:
                events = compute.decode_object(path.read_bytes())["events"]
                if isinstance(events, list) and events and isinstance(events[-1], dict):
                    key = events[-1].get("stage")
                    if key in worker_progress.MESSAGES:
                        status = key
        except _TROUBLE:
            pass
        tally[status] = tally.get(status, 0) + 1
    return tally


def _host() -> Row:
    """Use coarse capacity ranges without account, host, driver or environment names."""
    flags = platforms.capabilities()
    free = shutil.disk_usage(Path.home()).free // 2**30
    system = flags["system"]
    return {
        "os": system if system in {"Linux", "Windows", "macOS"} else "other",
        "python": ".".join(str(i) for i in sys.version_info[:3]),
        "logical_cpus": os.cpu_count(),
        "home_filesystem_free_gib": next(
            (f"under {n}" for n in (1, 5, 20, 100) if free < n), "100+"
        ),
        "gpu_utility_present": shutil.which("nvidia-smi") is not None,
        "capabilities": {
            k: flags[k] is True for k in ("run", "slurm", "remote", "cloud", "pools", "wsl")
        },
    }


def _profiles() -> Row:
    """Aggregate aliases and services without querying a keychain or provider."""
    values = compute.inventory()
    return {
        **{
            key: sum(t["kind"] == key for t in values["targets"])
            for key in ("local", "slurm", "ssh", "cluster", "cloud")
        },
        "services": len(values["services"]),
        "elastic": len(values["clouds"]),
    }


def _engines() -> Row:
    """Report package and executable totals only, including any local health warnings."""
    data = environments.inventory()
    packages = data["packages"]
    return {
        "installed": sum(v["state"] == "Installed" for v in packages),
        "needs_review": sum(v["state"] == "Check installation" for v in packages),
        "executables_detected": sum(bool(p["path"]) for p in data["executables"]),
    }


def _receipts() -> Row:
    """Summarize existing local records only. Never poll for updates or inspect result data."""
    value = jobs.overview()
    rows = value["rows"]
    return {
        "total": len(rows),
        "attention": sum(r["attention"] is True for r in rows),
        "warnings": len(value["warnings"]),
    }


def report() -> Row:
    """Keep support useful when a local inventory or manifest is itself broken."""
    output: Row = {"schema": "chemrefine.support/1", "version": __version__}
    try:
        app = desktop_updates.identity()
        output["desktop"] = {
            "build": app.build,
            "target": app.target,
            "edition": app.edition,
            "channel": app.channel,
            "revision": app.revision,
        }
    except ConfigError:
        output["desktop"] = "manifest unavailable"
    for key, read in (
        ("host", _host),
        ("dependencies", _versions),
        ("connections", _profiles),
        ("engines", _engines),
        ("jobs", _receipts),
        ("worker_setups", _setups),
    ):
        try:
            output[key] = read()
        except _TROUBLE:
            output[key] = "unavailable"
    return output


class Session:
    """Save exactly the bytes previewed in this desktop session, with no upload facility."""

    def __init__(self) -> None:
        self._lock = threading.Lock()
        self._preview: tuple[str, float, bytes] | None = None

    def handle(self, body: Row) -> Row:
        """One local export per preview. Never write caller-supplied report data."""
        if body == {"action": "preview"}:
            content = (json.dumps(report(), indent=2, sort_keys=True) + "\n").encode()
            ticket = secrets.token_hex(24)
            with self._lock:
                self._preview = (ticket, time.monotonic() + 900, content)
            return {
                "preview": content.decode(),
                "sha256": hashlib.sha256(content).hexdigest(),
                "ticket": ticket,
            }
        folder = body.get("folder")
        if (
            set(body) != {"action", "ticket", "folder", "confirm"}
            or body["action"] != "save"
            or body["confirm"] is not True
            or not isinstance(folder, str)
            or not folder.strip()
            or "\0" in folder
        ):
            raise ConfigError("Preview the report and choose an existing destination folder.")
        target = Path(io.expand_home(folder))
        if not target.is_absolute() or not io.dir_there(target):
            raise ConfigError("Choose an existing absolute destination folder.")
        with self._lock:
            if (
                self._preview is None
                or self._preview[0] != body["ticket"]
                or time.monotonic() >= self._preview[1]
            ):
                raise ConfigError("Preview the current report again before saving.")
            _, _, content = self._preview
            self._preview = None
        file = target / ("ChemRefine-support-" + secrets.token_hex(6) + ".json")
        with (
            io.user_write(file),
            os.fdopen(portable_files.open_private(file, exclusive=True), "wb") as f,
        ):
            f.write(content)
            f.flush()
            os.fsync(f.fileno())
        return {"saved": str(file)}
