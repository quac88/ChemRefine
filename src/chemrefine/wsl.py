"""Explicit execution in an existing Windows Subsystem for Linux installation."""

from __future__ import annotations

import os
import re
import subprocess
from pathlib import Path, PurePosixPath
from typing import Annotated

import typer

from chemrefine import runtime
from chemrefine.compute_commands import report
from chemrefine.errors import ConfigError


def wsl_executable() -> str | None:
    """Find Windows' own WSL client. Never trust a binary beside the open workflow."""
    from chemrefine import io

    if not runtime.windows():
        return None
    root = Path(os.environ.get("SYSTEMROOT", ""))
    if not root.is_absolute() or ".." in root.parts or root.anchor.startswith("\\\\"):
        return None
    # A 32-bit process sees the 64-bit system directory via the Sysnative alias.
    system = "Sysnative" if os.environ.get("PROCESSOR_ARCHITEW6432") else "System32"
    exe = root / system / "wsl.exe"
    return str(exe) if io.file_there(exe) else None


def _linux_path(value: str) -> str:
    """Validate a Linux path as written. Only the distro can check whether it exists."""
    if (
        not value.startswith("/")
        or value.startswith("//")
        or "\\" in value
        or ".." in PurePosixPath(value).parts
        or not value.isprintable()
    ):
        raise ConfigError("Use an absolute Linux path, for example /home/me/study or /mnt/c/study.")
    return value


def _invoke(
    action: str,
    arguments: list[str],
    distribution: str | None,
    directory: str | None,
    python: str | None,
) -> int:
    """Run a known ChemRefine action directly, preserving arguments and standard streams."""
    from chemrefine.recovery import Action

    exe = wsl_executable()
    if exe is None:
        raise ConfigError(
            "This command requires Windows with WSL2 installed. On Linux or macOS use "
            "`chemrefine` directly."
        )
    if action not in {a.value for a in Action} | {
        "gui",
        "validate",
        "history",
        "reconcile",
        "engines",
        "schema",
    }:
        raise ConfigError("Choose a ChemRefine run, recovery, inspection or GUI command.")
    argv = [exe]
    if distribution is not None:
        if not re.fullmatch(
            r"[A-Za-z0-9][A-Za-z0-9_. -]{0,127}", distribution
        ) or distribution.endswith(" "):
            raise ConfigError("Use a distribution name from `wsl.exe --list --quiet`.")
        argv.extend(("--distribution", distribution))
    if directory is not None:
        argv.extend(("--cd", _linux_path(directory)))
    argv.append("--exec")
    if python is not None:
        path = _linux_path(python)
        if not re.fullmatch(r"python(?:3(?:\.\d+)?)?", PurePosixPath(path).name):
            raise ConfigError(
                "Point --python to a Linux Python executable such as /opt/env/bin/python."
            )
        argv.extend((path, "-I", "-m", "chemrefine"))
    else:
        argv.append("chemrefine")
    argv.extend((action, *arguments))
    try:
        code = subprocess.run(argv, check=False).returncode  # noqa: S603 - fixed WSL binary, no shell
    except OSError:
        raise ConfigError("Cannot start wsl.exe. Check the installed Windows WSL client.") from None
    if code in (126, 127):
        typer.echo(
            "Check the Linux ChemRefine installation and PATH, or specify --python "
            "/opt/env/bin/python before the action.",
            err=True,
        )
    return code


def wsl(
    ctx: typer.Context,
    action: Annotated[
        str, typer.Argument(help="Linux ChemRefine command followed by its own arguments.")
    ],
    distribution: Annotated[
        str | None, typer.Option("--distribution", help="Installed WSL distribution.")
    ] = None,
    directory: Annotated[
        str | None, typer.Option("--directory", help="Absolute Linux working directory.")
    ] = None,
    python: Annotated[
        str | None,
        typer.Option("--python", help="Absolute path to a Linux Python with ChemRefine installed."),
    ] = None,
) -> None:
    """Run ChemRefine inside WSL2 using the distribution's software and Linux paths.

    For example, chemrefine wsl --directory /home/me/study run input.yaml --dry-run.
    Use chemrefine wsl gui --no-browser to print a private GUI URL.
    """
    with report():
        code = _invoke(action, ctx.args, distribution, directory, python)
    raise typer.Exit(code=code)
