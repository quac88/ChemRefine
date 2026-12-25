"""Portable command-line interface for the same non-executing scientific planner as the GUI."""

from __future__ import annotations

import json
from pathlib import Path
from typing import Any

import typer
import yaml

from chemrefine import io, role_bridge
from chemrefine.compute_commands import report
from chemrefine.errors import ConfigError

app = typer.Typer(no_args_is_help=True)


def _load(path: Path) -> dict[str, Any]:
    """Read only workflow data from a supplied file, never a template or command."""
    try:
        value = yaml.safe_load(io.read_utf8(path, what="role definition"))
    except (yaml.YAMLError, RecursionError):
        raise ConfigError("Invalid scientific workflow YAML.") from None
    if not isinstance(value, dict):
        raise ConfigError("Expected a workflow or review record mapping.")
    return value


@app.command()
def catalog() -> None:
    """Print the installed role catalog as JSON."""
    typer.echo(json.dumps(role_bridge.directory()))


@app.command()
def review(path: Path) -> None:
    """Review a draft and report conflicts. Exit 2 when it cannot run."""
    with report():
        result = role_bridge.preview(_load(path))
        typer.echo(json.dumps(result))
        if not result["ready"]:
            raise typer.Exit(2)


@app.command("compile")
def compile_roles(path: Path) -> None:
    """Print a reviewed and lowered configuration to stdout without submitting work."""
    with report():
        result = role_bridge.preview(_load(path), compile_steps=True)
        typer.echo(yaml.safe_dump(result["config"], sort_keys=False))


@app.command()
def evaluate(role: str, path: Path) -> None:
    """Evaluate a local role against explicit input records and settings."""
    from chemrefine.role_actions import evaluate as run_action

    with report():
        request = _load(path)
        if request.keys() != {"inputs", "settings"}:
            raise ConfigError("Expected inputs and settings in the review file.")
        typer.echo(json.dumps(run_action(role, request["inputs"], request["settings"])))
