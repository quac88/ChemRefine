"""Compare installed CLI and worker contracts between isolated package installs.

Run with the installed interpreter and -I. Optional --worker points at another
venv installed from a matching source. No backend process or installer runs.
"""

# ruff: noqa: S101 -- assertions deliberately fail the packaging check
import argparse
import hashlib
import json
import os
import sys
from importlib.metadata import distribution
from pathlib import Path
from tempfile import TemporaryDirectory

from packaging.requirements import Requirement
from typer.testing import CliRunner

from chemrefine.cli import app


def invoke(*args: str) -> str:
    """Run a read-only CLI command with fixed terminal settings."""
    result = CliRunner().invoke(app, list(args), color=False)
    assert result.exit_code == 0, (args, result.exception)
    return result.output


def worker_contract(prefix: Path) -> dict[str, tuple[str, ...]]:
    """Check the registered extras, marker-derived support and managed launcher."""
    from chemrefine.config import StepConfig
    from chemrefine.engines import _provision as provision
    from chemrefine.engines.api import get_engine

    extras = sorted(provision.known_backend_extras())
    assert extras and set(extras) <= set(
        distribution("ChemRefine").metadata.get_all("Provides-Extra")
    )
    assert invoke("backends", "list").splitlines() == [
        f"{name:16} not provisioned" for name in extras
    ]
    supported = {name: provision._supported_pythons(name) for name in extras}
    assert all(supported.values())

    # PySCF's CPU backend uses a managed interpreter based on its installation
    # metadata. Exercise preflight with the real environment, without importing PySCF.
    engine = get_engine("pyscf")
    assert provision.launcher_for(engine, {}) == sys.executable
    home = provision.backend_env_path("pyscf")
    home.parent.mkdir(parents=True, exist_ok=True)
    home.symlink_to(prefix.resolve(strict=True), target_is_directory=True)
    assert provision._env_distribution(home) is not None, "worker has no ChemRefine metadata"
    provision._require_supported_env("pyscf", home)
    provision.preflight_backends([StepConfig(step=1, engine="pyscf", operation="opt_sp")])
    launcher = provision.launcher_for(engine, {})
    assert launcher == str(home / "bin" / "python")
    assert invoke("backends", "path", "pyscf").strip() == launcher
    assert provision.backend_env_python("pyscf-gpu") == Path(launcher)
    assert provision.launcher_for(engine, {"backend_python": sys.executable}) == sys.executable
    return supported


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--worker", type=Path, default=Path(sys.prefix))
    args = parser.parse_args()
    dist = distribution("ChemRefine")
    with TemporaryDirectory() as home:
        os.environ.update(CHEMREFINE_HOME=home, COLUMNS="80", TERM="dumb", NO_COLOR="1")
        assert invoke("--version").strip() == f"ChemRefine {dist.version}"
        help_text = invoke("--help")
        assert "chemrefine.recovery" not in sys.modules
        schema = json.loads(invoke("schema"))
        assert schema.pop("chemrefine_version") == dist.version
        engines = json.loads(invoke("engines", "--json"))
        assert schema["engines"] == {engine["name"]: engine for engine in engines}
        supported = worker_contract(args.worker)
        assert not {"pyscf", "torch", "_chemrefine_planner_test"}.intersection(sys.modules)
        assert "chemrefine._chemrefine_planner_test" not in sys.modules
        assert "chemrefine._native" not in sys.modules

    # Test the reported version above, then compare the remaining contract across upgrades.
    report = {
        "help": hashlib.sha256(help_text.encode()).hexdigest(),
        "schema": hashlib.sha256(json.dumps(schema, sort_keys=True).encode()).hexdigest(),
        "worker_pythons": supported,
        "requirements": sorted(str(Requirement(item)) for item in dist.requires or []),
        "requires_python": dist.metadata["Requires-Python"],
        "entry_points": sorted((e.group, e.name, e.value) for e in dist.entry_points),
    }
    print(json.dumps(report, sort_keys=True))


if __name__ == "__main__":
    main()
