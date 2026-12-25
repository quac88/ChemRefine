"""Trusted Python launchers and the execution boundary for desktop installations."""

from __future__ import annotations

import functools
import os
import subprocess
import sys
from pathlib import Path

from chemrefine.errors import ConfigError


def windows() -> bool:
    """Native Windows lacks the process and shell semantics required by this executor."""
    return sys.platform == "win32"


def bundled() -> bool:
    """Keep a packaged desktop's mutable state out of its installation prefix."""
    return bool(getattr(sys, "frozen", False) or os.environ.get("CHEMREFINE_PYTHON"))


@functools.lru_cache(maxsize=8)
def _probe(executable: str, identity: tuple[int, int, int, int]) -> None:
    """Check the trusted sidecar once per file identity before giving it a workload."""
    result = subprocess.run(  # noqa: S603 - trusted absolute executable and fixed probe
        [
            executable,
            "-I",
            "-S",
            "-c",
            "import sys; print('chemrefine-python' if sys.version_info >= (3, 11) else '')",
        ],
        stdin=subprocess.DEVNULL,
        capture_output=True,
        timeout=10,
        check=False,
    )
    if result.returncode or result.stdout.strip() != b"chemrefine-python":
        raise ConfigError("CHEMREFINE_PYTHON must point to Python 3.11 or later.")


def python() -> str:
    """Return the actual interpreter, preserving its virtual-environment path.

    CHEMREFINE_PYTHON is a trusted launcher setting only. Never interpret it
    as shell text or resolve it against a workflow directory. In a frozen
    installation sys.executable can refer to the GUI bootloader itself.
    """
    from chemrefine import io

    configured = os.environ.get("CHEMREFINE_PYTHON")
    frozen = bool(getattr(sys, "frozen", False))
    if not configured:
        if frozen or not sys.executable:
            raise ConfigError(
                "A Python worker is required. Repair the installation or set "
                "CHEMREFINE_PYTHON to its private Python executable."
            )
        return sys.executable
    try:
        candidate = Path(configured)
        if (
            not candidate.is_absolute()
            or not io.file_there(candidate)
            or not os.access(candidate, os.X_OK)
        ):
            raise ConfigError("CHEMREFINE_PYTHON must name an absolute executable file.")
        if frozen and sys.executable and candidate.samefile(sys.executable):
            raise ConfigError("CHEMREFINE_PYTHON points to the desktop launcher.")
        if frozen or configured != sys.executable:
            info = candidate.stat()
            _probe(configured, (info.st_dev, info.st_ino, info.st_size, info.st_mtime_ns))
    except (OSError, subprocess.TimeoutExpired):
        raise ConfigError("Cannot start the configured CHEMREFINE_PYTHON interpreter.") from None
    return configured


def worker_python() -> str:
    """Keep a backend's helpers in that backend's own selected Python environment."""
    if getattr(sys, "frozen", False) or not sys.executable:
        return python()
    return sys.executable


def env_python(prefix: Path, *, conda: bool = False) -> Path:
    """Locate a managed interpreter on POSIX or in a Windows venv or conda prefix."""
    from chemrefine import io

    if not windows():
        return prefix / "bin" / "python"
    scripts = prefix / "Scripts" / "python.exe"
    root = prefix / "python.exe"
    if not io.file_there(scripts) and (conda or io.file_there(root)):
        return root
    return scripts


def require_execution() -> None:
    """Refuse an unsupported worker before mutating a run tree or invalidating a cache."""
    if windows():
        raise ConfigError(
            "Native Windows execution requires a Linux worker. "
            "Use ChemRefine in WSL2 or on a configured remote host."
        )
    python()
