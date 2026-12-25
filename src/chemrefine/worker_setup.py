"""Explicit, single-host installation of the desktop's portable ChemRefine worker."""

from __future__ import annotations

import hashlib
import json
import shlex
import subprocess
import sys
from pathlib import Path

from chemrefine import __version__, compute, io, remote
from chemrefine.errors import ConfigError

_FAILURES = {
    40: "Worker archive verification failed.",
    41: "The host needs Python 3.11 to 3.14 with venv and pip. On G2, check the miniconda module.",
    42: "The worker folder is linked, shared or not owned by the SSH user.",
    43: "Check the existing worker directory for a different or incomplete installation.",
    44: "This installation lacks the requested engine. Use a prepared environment.",
    45: "The host could not install dependencies. Check disk space and access to Python packages.",
    46: "The installed worker failed its version or import check.",
}


def worker_python() -> str:
    """The one installer-owned environment used by SSH and scheduler workers."""
    return f"~/.local/share/chemrefine/workers/{__version__}/bin/python"


def _wheel() -> tuple[bytes, str]:
    """Check the local transport wheel against the private desktop build manifest."""
    root = Path(sys.prefix)
    try:
        data = json.loads((root.parent / "manifest.json").read_bytes())
        wheel = root / "worker-wheel" / f"chemrefine-{__version__}-py3-none-any.whl"
        body = wheel.read_bytes()
        digest = hashlib.sha256(body).hexdigest()
        if data["version"] == __version__ and digest == data["worker_sha256"]:
            return body, digest
    except (OSError, KeyError, TypeError, ValueError):
        pass
    raise ConfigError("Install or repair the standalone desktop to use its bundled remote worker.")


def install(name: str, *, confirm: bool, extra: str) -> dict[str, str]:
    """Install on the selected host only on confirmation. Never starts a calculation."""
    if not confirm:
        raise ConfigError("Confirm the private worker installation first.")
    from chemrefine.engines import known_backend_extras

    if extra != "core" and extra not in known_backend_extras():
        raise ConfigError("Choose one registered backend or just the core worker.")
    target = compute.get_target(name)
    if not target.host:
        raise ConfigError("Choose a saved SSH or Remote Slurm target.")
    body, digest = _wheel()
    script = io.read_utf8(
        Path(__file__).with_name("data") / "install_worker.py.txt",
        what="desktop worker installer",
    )
    # Use the site's module only for scheduler installations. No profile edits.
    module = (
        "if type module >/dev/null 2>&1; then module load miniconda >/dev/null 2>&1 || :; fi; "
        if target.kind == "cluster"
        else ""
    )
    cmd = (
        module + "for p in python3.12 python3.11 python3.13 python3.14 python3; do "
        'if command -v "$p" >/dev/null; then exec "$p" -I -B -c '
        + shlex.quote(script)
        + " "
        + shlex.join([__version__, digest, extra])
        + "; fi; done; exit 41"
    )
    try:
        result = subprocess.run(  # noqa: S603 - fixed install script, bounded verified payload
            remote.ssh_command(target.host, "bash -lc " + shlex.quote(cmd)),
            input=body,
            capture_output=True,
            timeout=720,
            env=remote.ssh_environment(),
            check=False,
        )
    except (OSError, subprocess.TimeoutExpired):
        raise ConfigError(
            "Worker setup interrupted. Test the connection before retrying."
        ) from None
    if result.returncode == 255:
        raise ConfigError(remote.ssh_error(result.stderr))
    if result.returncode or result.stdout.strip() != f"chemrefine-worker {__version__}".encode():
        raise ConfigError(
            _FAILURES.get(
                result.returncode, "Worker setup failed. Check remote disk quota and Python."
            )
        )
    return {"name": name, "python": worker_python(), "version": __version__}
