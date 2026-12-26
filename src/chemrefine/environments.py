"""Install engine libraries outside the desktop, publishing only complete verified generations."""

from __future__ import annotations

import errno
import hashlib
import json
import os
import re
import secrets
import shutil
import subprocess
import sys
import tempfile
import venv
from collections.abc import Callable
from pathlib import Path
from typing import Any

from chemrefine import __version__, io, portable_files, runtime, worker_wheels
from chemrefine.errors import ConfigError

Progress = Callable[[str], None]
_EXTRA = r"[a-z][a-z0-9-]{0,63}"
_GENERATION = r"[0-9a-f]{24}"


def _app() -> tuple[Path, str]:
    """Resolve only the packaged application wheel, never an ambient checkout or index build."""
    try:
        root = Path(sys.prefix)
        record = json.loads((root.parent / "manifest.json").read_bytes())
        app = record["application"]
        name = app["wheel"]
        digest = app["sha256"]
        if (
            record["version"] == __version__
            and re.fullmatch(r"chemrefine-[A-Za-z0-9._+-]+\.whl", name)
            and re.fullmatch("[0-9a-f]{64}", digest)
        ):
            return root / "chemrefine-wheel" / name, digest
    except (ValueError, OSError, TypeError, KeyError):
        pass
    raise ConfigError("Use the installed desktop to manage local engine packages.")


def _root(home: Path, extra: str) -> Path:
    """Separate the same engine installed by distinct builds and locations."""
    wheel, digest = _app()
    token = hashlib.sha256((str(wheel) + digest).encode()).hexdigest()[:24]
    return home / "desktop-engines" / token / extra


def selected(home: Path, extra: str) -> Path | None:
    """Select an acknowledged immutable environment. Other installations remain unchanged."""
    if not runtime.bundled() or not re.fullmatch(_EXTRA, extra):
        return None
    try:
        root = _root(home, extra)
    except ConfigError:
        return None
    pointer = root / "active"
    if io.absent(pointer):
        return None
    if not portable_files.is_private(pointer) or pointer.resolve() != pointer:
        raise ConfigError("Check the engine selection file and its permissions.")
    return _folder(root, io.read_utf8(pointer, what="active engine"))


def _folder(root: Path, key: str) -> Path:
    """Validate generation, owner, path and ready marker before use."""
    if re.fullmatch(_GENERATION, key):
        folder = root / key / root.name
        if (
            folder.resolve() == folder
            and io.file_there(folder / ".ready")
            and portable_files.is_private(folder, directory=True)
            and portable_files.is_private(folder / ".ready")
        ):
            if sys.platform == "darwin":
                _bundle_link(folder)
            return folder
    raise ConfigError("Incomplete or unsafe engine environment. Repair it in a new folder.")


def probes() -> dict[str, tuple[str, ...]]:
    """Discover the libraries each registered provider needs for a real import check."""
    from chemrefine.engines.api import ENGINES, get_engine

    checks = {}
    for name in ENGINES:
        probe = getattr(get_engine(name), "backend_probes", None)
        if probe:
            checks.update(probe())
    return checks


def _pinned(extra: str) -> bool:
    """Use the pre-verified Linux CPU catalog where the wheel tags match."""
    import platform

    return (
        extra in worker_wheels.ENGINES
        and sys.platform == "linux"
        and platform.machine() == "x86_64"
        and sys.version_info[:2] == (3, 12)
    )


def inventory() -> dict[str, Any]:
    """List known executable names and local environments without starting external tools."""
    from chemrefine.engines import backend_env_python, chemrefine_home
    from chemrefine.engines.api import ENGINES, get_engine

    packages = []
    for extra in sorted(probes()):
        choices = []
        current = ""
        try:
            root = _root(chemrefine_home(), extra)
            active = selected(chemrefine_home(), extra)
            current = active.parent.name if active else ""
            for sub, folder in io.tree_entries(root):
                if (
                    folder
                    and re.fullmatch(_GENERATION, sub.name)
                    and io.file_there(sub / extra / ".ready")
                ):
                    choices.append(sub.name)
            present = io.file_there(backend_env_python(extra))
            state = "Installed" if present else "Available"
        except (OSError, ConfigError):
            state = "Check installation"
        packages.append(
            {
                "extra": extra,
                "state": state,
                "pinned": _pinned(extra),
                "current": current,
                "previous": sorted(key for key in choices if key != current),
            }
        )
    programs: dict[str, tuple[str, ...]] = {}
    for name in sorted(ENGINES):
        programs.update(getattr(get_engine(name), "desktop_programs", {}))
    executables = []
    for name, helpers in sorted(programs.items()):
        located = shutil.which(name)
        if located and not all(
            io.file_there(Path(located).resolve().parent / helper) for helper in helpers
        ):
            located = None
        executables.append({"name": name, "path": located})
    return {"packages": packages, "executables": executables, "local": not runtime.windows()}


def _run(argv: list[str], cwd: Path, timeout: int, error: str) -> None:
    """Use fixed commands in an isolated environment and never surface package-manager output."""
    env = {
        key: os.environ[key]
        for key in (
            "HOME",
            "PATH",
            "LANG",
            "TMPDIR",
            "TEMP",
            "USERPROFILE",
            "SystemRoot",
            "SSL_CERT_FILE",
        )
        if key in os.environ
    }
    env.update(
        PIP_CONFIG_FILE=os.devnull,
        OMP_NUM_THREADS="1",
        MKL_NUM_THREADS="1",
        OPENBLAS_NUM_THREADS="1",
    )
    result = subprocess.run(  # noqa: S603 - fixed venv, pip and registered import commands
        argv,
        cwd=cwd,
        env=env,
        stdin=subprocess.DEVNULL,
        stdout=subprocess.DEVNULL,
        stderr=subprocess.DEVNULL,
        timeout=timeout,
        check=False,
    )
    if result.returncode:
        if sys.platform == "darwin" and result.returncode < 0:
            raise ConfigError(
                f"macOS ended the engine process (signal {-result.returncode}). "
                "Check system security messages and resource limits before trying again. "
                "No installation was selected by this operation."
            )
        raise ConfigError(error)


def _verify(python: Path, imports: tuple[str, ...], version: str) -> None:
    """Check dependency metadata, the controlling package version and every declared import."""
    command = [str(python), "-I", "-B"]
    _run(
        [*command, "-m", "pip", "--isolated", "--disable-pip-version-check", "check"],
        python.parent,
        180,
        "Dependency check failed. Keep existing jobs in their original environment.",
    )
    _run(
        [
            *command,
            "-c",
            "import importlib,sys,chemrefine\nif chemrefine.__version__!=sys.argv[1]:sys.exit(4)\n"
            "[importlib.import_module(name) for name in sys.argv[2:]]",
            version,
            *imports,
        ],
        python.parent,
        240,
        "The engine import or version check failed. Try a separate repair.",
    )


def _bundle_link(folder: Path) -> Path:
    """Reject copy fallback or a different interpreter before starting an environment."""
    python = runtime.env_python(folder)
    try:
        if not python.is_symlink() or not python.samefile(sys.executable):
            raise ValueError
    except (OSError, ValueError):
        raise ConfigError(
            "The engine folder must link to this app's Python. "
            "Use a local filesystem that supports symbolic links."
        ) from None
    return python


def prepare_macos(folder: Path, progress: Progress) -> None:
    """Use the installed application interpreter with a separate, verified package prefix."""
    progress("Creating a private engine folder linked to the application runtime")
    try:
        # Do not let the library bootstrap pip until we have ruled out copying Python.
        venv.EnvBuilder(symlinks=True, with_pip=False).create(str(folder))
    except (OSError, ValueError) as exc:
        if getattr(exc, "errno", None) in (errno.ENOSPC, errno.EDQUOT):
            raise ConfigError("Insufficient space or quota for the engine folder.") from None
        raise ConfigError(
            "Cannot create a linked engine folder. Check the local storage location and access."
        ) from None
    python = _bundle_link(folder)
    command = [str(python), "-I", "-B"]
    progress("Verifying the app interpreter and private package location")
    _run(
        [
            *command,
            "-c",
            "import os,sys; same=os.path.samefile;"
            "sys.exit(0 if same(sys.prefix,sys.argv[1]) and "
            "same(sys.base_prefix,sys.argv[2]) and not same(sys.prefix,sys.base_prefix) else 1)",
            str(folder),
            sys.prefix,
        ],
        folder,
        60,
        "The engine interpreter could not verify its private package location.",
    )
    progress("Initializing pip in the verified private engine folder")
    _run(
        [*command, "-m", "ensurepip", "--upgrade", "--default-pip"],
        folder,
        180,
        "Could not initialize pip with the app's Python. Check the desktop installation.",
    )


def _install(root: Path, extra: str, progress: Progress) -> Path:
    """Never run pip against the app or a previous environment, including during repair."""
    wheel, expected = _app()
    if hashlib.sha256(wheel.read_bytes()).hexdigest() != expected:
        raise ConfigError("The bundled application wheel changed. Repair the desktop first.")
    folder = root / secrets.token_hex(12) / extra
    portable_files.mkdir_private(folder, parents=True)
    if sys.platform == "darwin":
        prepare_macos(folder, progress)
    else:
        progress("Creating an isolated environment")
        _run(
            [sys.executable, "-I", "-B", "-m", "venv", "--copies", str(folder)],
            folder,
            180,
            "Cannot create a private environment. Check free space and permissions.",
        )
    pip = [
        str(runtime.env_python(folder)),
        "-I",
        "-B",
        "-m",
        "pip",
        "--isolated",
        "--disable-pip-version-check",
        "install",
        "--no-input",
        "--no-compile",
        "--only-binary=:all:",
        "--no-cache-dir",
    ]
    with io.user_write(root), tempfile.TemporaryDirectory(dir=root) as tmp:
        if _pinned(extra):
            files = worker_wheels.prepare_local(
                extra,
                Path(tmp),
                lambda _, n, total: progress(f"Checking pinned wheels · {n}/{total}"),
            )
            args = ["--no-index", "--no-deps", str(wheel), *files]
        else:
            args = [
                "--index-url",
                "https://pypi.org/simple",
                f"chemrefine[{extra}] @ {wheel.as_uri()}",
            ]
        progress("Installing binary packages in the new folder")
        _run(
            [*pip, *args],
            Path(tmp),
            3600,
            "Install failed. Check space, network and compatible binary wheels.",
        )
    return folder


def manage(action: str, extra: str, generation: str, progress: Progress) -> dict[str, str]:
    """Only flip the active pointer after a successful check. Never delete a generation."""
    from chemrefine.engines import backend_env_python, chemrefine_home

    runtime.require_execution()
    checks = probes()
    if (
        not runtime.bundled()
        or extra not in checks
        or action not in ("install", "verify", "restore")
    ):
        raise ConfigError("Choose an engine from the installed desktop.")
    root = _root(chemrefine_home(), extra)
    if action == "verify":
        progress("Verifying installed libraries")
        _verify(backend_env_python(extra), checks[extra], __version__)
        return {"message": "Dependency and import checks passed."}
    with io.user_write(root):
        portable_files.mkdir_private(root, parents=True, exist_ok=True)
        if root.resolve() != root or not portable_files.is_private(root, directory=True):
            raise ConfigError("Choose a private engine folder without links.")
        with (root / "change.lock").open("a+b") as lock:
            portable_files.lock(lock.fileno(), blocking=False)
            folder = (
                _folder(root, generation)
                if action == "restore"
                else _install(root, extra, progress)
            )
            progress("Checking dependency versions and engine imports")
            _verify(runtime.env_python(folder), checks[extra], __version__)
            io.write_tree_file(folder / ".ready", __version__, mode=0o600)
            io.write_tree_file(root / "active", folder.parent.name, mode=0o600)
    return {
        "message": "Verified and selected for new calculations. Earlier environments were kept."
    }
