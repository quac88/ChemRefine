"""Resolve user storage independently of both working tree and installation directory."""

from __future__ import annotations

import os
import sys
from pathlib import Path

from chemrefine import io


def _home(variable: str, legacy: Path, component: str) -> Path:
    """Keep explicit XDG settings and established directories, including on Macs."""
    override = Path(os.environ.get(variable, ""))
    if override.is_absolute():
        return override / "chemrefine"
    if sys.platform not in {"darwin", "win32"} or io.dir_there(legacy):
        return legacy
    if sys.platform == "darwin":
        return Path.home() / "Library" / "Application Support" / "ChemRefine" / component
    local = Path(os.environ.get("LOCALAPPDATA", ""))
    if not local.is_absolute():
        local = Path.home() / "AppData" / "Local"
    return local / "ChemRefine" / component


def config_home() -> Path:
    """Private target and pool settings."""
    return _home("XDG_CONFIG_HOME", Path.home() / ".config/chemrefine", "Config")


def data_home() -> Path:
    """Durable scientific publications and local projects."""
    return _home("XDG_DATA_HOME", Path.home() / ".local/share/chemrefine", "Data")


def state_home() -> Path:
    """Receipts and local copies of remote results."""
    return _home("XDG_STATE_HOME", Path.home() / ".local/state/chemrefine", "State")


def backend_home() -> Path:
    """Managed environment base when no explicit installation root is supplied."""
    legacy = Path.home() / ".chemrefine"
    if sys.platform not in {"darwin", "win32"} or io.dir_there(legacy):
        return legacy
    return data_home()
