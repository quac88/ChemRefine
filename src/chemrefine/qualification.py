"""Repeatable offline desktop checks. No user workflow, scheduler or cloud credentials."""

from __future__ import annotations

import csv
import hashlib
import importlib
import json
import math
import os
import secrets
import subprocess
import sys
import tempfile
import time
from collections.abc import Callable
from pathlib import Path
from typing import Any

import yaml

from chemrefine import (
    __version__,
    io,
    paths,
    portable_files,
    quantities,
    role_actions,
    role_catalog,
    roles,
    runtime,
    worker_setup,
    workflows,
)
from chemrefine.engines import backend_env_python, chemrefine_home
from chemrefine.engines.api import ENGINES, get_engine
from chemrefine.errors import ConfigError

Reference = dict[str, tuple[str, str, float, float]]
SCHEMA = "chemrefine.validation/1"
BASE: Reference = {
    "bohr": ("Length · 1 bohr", "Å", 0.529177210903, 1e-12),
    "electronvolt": ("Energy · 1 Hartree", "eV", 27.211386245988, 1e-11),
    "boltzmann": (
        "Conformer weight · 1 kcal/mol gap at 298.15 K",
        "fraction",
        0.8439354867065084,
        1e-10,
    ),
    "shift": ("Population stability after energy shift", "fraction", 0.0, 1e-12),
    "saddle": ("First-order saddle · imaginary modes", "modes", 1.0, 0.0),
    "ranking": ("Mapped reaction · ranked paths", "paths", 1.0, 0.0),
    "roles": ("Local evidence replay", "roles", 24.0, 0.0),
    "plan": ("Water · linked scientific roles", "nodes", 4.0, 0.0),
}
_PROBE = """import importlib,json,sys,contextlib,io,chemrefine
from importlib.metadata import version
if chemrefine.__version__ != sys.argv[2]: raise SystemExit(2)
with contextlib.redirect_stdout(io.StringIO()):
    result=importlib.import_module(sys.argv[1]).measure()
print(json.dumps(dict(measurements=result,version=version(sys.argv[3])),allow_nan=False))
"""


def _studies() -> dict[str, str]:
    """Discover numerical studies from registered engine packages."""
    return {
        key: module
        for key in sorted(ENGINES)
        if (module := getattr(get_engine(key), "qualification_module", None))
    }


def suites() -> list[dict[str, Any]]:
    """Distinguish bundled core checks from tests requiring a real engine installation."""
    items = [{"id": "core", "title": "Scientific contracts", "count": len(BASE), "ready": True}]
    for name, module in _studies().items():
        ref = importlib.import_module(module).REFERENCE
        water = name == workflows.slurm_reference()["extra"]
        items.append(
            {
                "id": name,
                "title": getattr(get_engine(name), "label", name)
                + (" · water & hydrogen" if water else " · exact H₂"),
                "count": len(ref) + int(water),
                "ready": not runtime.windows() and io.file_there(backend_env_python(name)),
            }
        )
    return items


def _core() -> dict[str, float]:
    """Evaluate independent physical constants, weighted selection and evidence checks."""
    examples = role_actions.examples()
    verified = {}
    for name in sorted(role_catalog.ACTIONS):
        inputs = examples[name]
        result = role_actions.evaluate(name, inputs["inputs"], inputs["settings"])
        role_actions.validate_evidence(name, result)
        verified[name] = result["outputs"]
    plan = roles.review(yaml.safe_load(workflows.water_inputs()["input.yaml"]))
    if not plan["ready"] or [r["role"] for r in plan["nodes"]] != ["T01", "T05", "T28", "T31"]:
        raise ConfigError("The reference workflow did not pass scientific review.")
    basic = quantities.boltzmann_weights([0.0, 1.0], 298.15)
    shifted = quantities.boltzmann_weights([-10000.0, -9999.0], 298.15)
    return {
        "bohr": quantities.convert(1.0, "bohr", "angstrom"),
        "electronvolt": quantities.convert(1.0, "hartree", "ev"),
        "boltzmann": float(basic[0]),
        "shift": float(abs(basic - shifted).max()),
        "roles": len(verified),
        "plan": len(plan["nodes"]),
        "saddle": verified["T26"]["D16"]["imaginary_count"],
        "ranking": len(verified["T61"]["D18"]["ranked"]),
    }


def _compare(reference: Reference, measurements: dict[str, float]) -> list[dict[str, Any]]:
    """Reject partial/nonfinite results. Preserve the full precision of each comparison."""
    if measurements.keys() != reference.keys():
        raise ConfigError("The numerical suite returned an incomplete set of measurements.")
    cases = []
    for key, (label, unit, expected, limit) in reference.items():
        observed = measurements[key]
        if type(observed) not in (int, float) or not math.isfinite(observed):
            raise ConfigError("A numerical result was missing or nonfinite.")
        delta = abs(observed - expected)
        cases.append(
            {
                "id": key,
                "title": label,
                "unit": unit,
                "reference": expected,
                "observed": observed,
                "absolute_error": delta,
                "tolerance": limit,
                "passed": delta <= limit,
            }
        )
    return cases


def _process(argv: list[str], folder: Path) -> bytes:
    """Run fixed packaged probes on this CPU only. Never inherit service or scheduler state."""
    env = {key: os.environ[key] for key in ("LANG", "LC_ALL", "SystemRoot") if key in os.environ}
    env.update(
        HOME=str(folder),
        PATH=os.defpath,
        OMP_NUM_THREADS="1",
        OPENBLAS_NUM_THREADS="1",
        MKL_NUM_THREADS="1",
        RAYON_NUM_THREADS="1",
        CHEMREFINE_PYTHON=sys.executable,
        CHEMREFINE_HOME=str(chemrefine_home().resolve()),
        PYTHONNOUSERSITE="1",
        XDG_DATA_HOME=str(folder / "data"),
        XDG_CONFIG_HOME=str(folder / "config"),
        XDG_STATE_HOME=str(folder / "state"),
        XDG_CACHE_HOME=str(folder / "cache"),
    )
    task = subprocess.run(  # noqa: S603 - fixed bundled CPU tests, no external inputs
        argv,
        cwd=folder,
        env=env,
        stdin=subprocess.DEVNULL,
        capture_output=True,
        check=False,
        timeout=300,
    )
    if task.returncode or len(task.stdout) > 1024**2:
        raise ConfigError(
            "Local calculation failed. Check the engine in Tools and try the test again."
        )
    return task.stdout


def _water(folder: Path) -> float:
    """Exercise the real driver, local dispatch, parser and energy table in an empty directory."""
    for key, body in workflows.water_inputs().items():
        io.write_tree_file(folder / key, body, mode=0o600)
    _process(
        [sys.executable, "-I", "-B", "-m", "chemrefine", "run", "input.yaml", "--compute", "here"],
        folder,
    )
    path = folder / "outputs" / "steps.csv"
    with path.open(encoding="utf-8", newline="") as stream:
        rows = list(csv.DictReader(stream))
    if len(rows) != 1 or rows[0]["Step"] != "1" or rows[0]["Energy type"] != "electronic":
        raise ConfigError("Expected one electronic energy from the reference workflow.")
    return float(rows[0]["Energy (Hartree)"])


def _measure(name: str, progress: Callable[[str], None]) -> tuple[Reference, dict[str, float], str]:
    """Select only fixed controller-owned cases, never a client-provided procedure."""
    if name == "core":
        progress("Checking units, role evidence, populations and the water plan")
        return BASE, _core(), __version__
    module = _studies().get(name)
    if not module or not io.file_there(backend_env_python(name)):
        raise ConfigError("Install the selected engine in Tools first.")
    runtime.require_execution()
    spec = dict(importlib.import_module(module).REFERENCE)
    progress("Running fixed molecular checks on this CPU")
    with (
        io.user_write(Path(tempfile.gettempdir())),
        tempfile.TemporaryDirectory(prefix="chemrefine-check-") as tmp,
    ):
        folder = Path(tmp).resolve()
        result = json.loads(
            _process(
                [
                    str(backend_env_python(name)),
                    "-I",
                    "-B",
                    "-c",
                    _PROBE,
                    module,
                    __version__,
                    name,
                ],
                folder,
            )
        )
        values = result["measurements"]
        ref = workflows.slurm_reference()
        if name == ref["extra"]:
            progress("Running the bundled water workflow locally")
            spec["water"] = (ref["title"], "Eh", ref["energy_hartree"], ref["tolerance_hartree"])
            values["water"] = _water(folder)
        return spec, values, result["version"]


def run(name: str, progress: Callable[[str], None]) -> dict[str, Any]:
    """Store a private versioned report, including numerical failures, for later comparisons."""
    started = time.monotonic()
    spec, values, version = _measure(name, progress)
    rows = _compare(spec, values)
    body = {
        "schema": SCHEMA,
        "controller_version": __version__,
        "python_version": sys.version.split()[0],
        "suite": name,
        "version": version,
        "build": worker_setup.desktop_build(),
        "cases": rows,
        "passed": all(r["passed"] for r in rows),
        "created": int(time.time()),
        "reference_sha256": hashlib.sha256(json.dumps(spec, sort_keys=True).encode()).hexdigest(),
        "seconds": round(time.monotonic() - started, 3),
    }
    from chemrefine import desktop_updates

    app = desktop_updates.identity()
    body.update(edition=app.edition, revision=app.revision, target=app.target)
    if name == workflows.slurm_reference()["extra"]:
        body["slurm_payload_sha256"] = workflows.slurm_reference()["payload"]
        inputs = {
            name: hashlib.sha256(data.encode()).hexdigest()
            for name, data in workflows.water_inputs().items()
        }
        body["input_files"] = inputs
        body["input_sha256"] = hashlib.sha256(
            json.dumps(inputs, sort_keys=True).encode()
        ).hexdigest()
    path = paths.data_home() / "validation" / (secrets.token_hex(12) + ".json")
    with io.user_write(path):
        portable_files.mkdir_private(path.parent, parents=True, exist_ok=True)
        io.write_tree_file(path, json.dumps(body, indent=2, allow_nan=False) + "\n", mode=0o600)
    return {**body, "path": str(path)}
