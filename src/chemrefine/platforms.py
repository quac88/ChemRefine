"""Host capabilities used by desktop controls and non-interactive entry points."""

from __future__ import annotations

import shutil
import sys

from chemrefine import runtime
from chemrefine.errors import ConfigError
from chemrefine.wsl import wsl_executable


def capabilities() -> dict[str, str | bool]:
    """Describe this host offline. An installed command does not prove remote access."""
    windows = runtime.windows()
    system = {"win32": "Windows", "linux": "Linux", "darwin": "macOS"}.get(
        sys.platform, sys.platform
    )
    bash = shutil.which("bash") is not None
    slurm = not windows and shutil.which("sbatch") is not None
    return {
        "system": system,
        "native_windows": windows,
        "run": not windows and (bash or slurm),
        "slurm": slurm,
        "remote": shutil.which("ssh") is not None,
        "cloud": not windows,
        "pools": not windows,
        "wsl": windows and wsl_executable() is not None,
        "message": (
            "Local execution, Slurm and provisioning need a Linux worker. "
            "Use SSH or run chemrefine wsl run input.yaml in a configured WSL distribution."
            if windows
            else ""
            if bash or slurm
            else "Install Bash or connect to an SSH worker."
        ),
    }


def require_posix(feature: str) -> None:
    """Refuse an unsupported operation before transferring data or mutating state."""
    if runtime.windows():
        raise ConfigError(
            f"{feature} requires a POSIX host. Use ChemRefine inside WSL or on Linux."
        )


def require_peer_credentials() -> None:
    """Unix services depend on the kernel's authenticated local peer identity."""
    import os
    import socket
    import socketserver

    if not (
        sys.platform.startswith("linux")
        and hasattr(socket, "SO_PEERCRED")
        and hasattr(socket, "AF_UNIX")
        and hasattr(os, "geteuid")
        and hasattr(socketserver, "UnixStreamServer")
    ):
        raise ConfigError("Local sharing requires Linux peer credentials. Use the team service.")
