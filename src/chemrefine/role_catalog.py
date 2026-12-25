"""Installed scientific interfaces and their executable bindings.

The tables retain provenance and conditions, including negative examples. Registry
capabilities determine executable choices. An entry in a handbook cannot register an engine.
"""

from __future__ import annotations

import csv
from copy import deepcopy
from functools import lru_cache
from importlib.resources import files
from typing import Any

from chemrefine.engines.api import (
    ENGINES,
    ArtifactEngine,
    NmsCapableEngine,
    TemplateDriven,
    get_engine,
)

OPERATIONS = {
    "goat": "T02",
    "docker": "T03",
    "solvator": "T04",
    "sp": "T05",
    "opt_sp": "T08",
    "pes": "T12",
    "freq": "T20",
    "train": "T32",
}

# Method selectors are finer grained than operation families. Only offer a
# method when the corresponding operation advertises it in the live registry.
REPORTS = {
    "pauli_measurement": "T38",
    "pauli_estimation": "T38",
    "fermionic_shadows": "T39",
    "rdm_reconstruction": "T40",
    "variational_dynamics": "T41",
    "lattice_dynamics": "T42",
    "double_factorized_evolution": "T43",
    "circuit_cutting": "T44",
    "spacetime_postselection": "T45",
    "pauli_resources": "T46",
    "factorized_resources": "T47",
    "surface_code_resources": "T48",
}
EXCITED = frozenset({"vqd", "qeom", "extended_sqd"})
NMS = {"T23": "random", "T24": "minimum", "T25": "ts"}
SELECTION = {"T28": "min", "T29": "max", "T30": "boltzmann"}
ATTACHED = frozenset({"T06", "T33", "T34", "T37", *NMS, *SELECTION})
ANALYSIS = frozenset({"T21", "T31"})
ACTIONS = frozenset(
    {
        "T07",
        "T11",
        "T16",
        "T17",
        "T18",
        "T19",
        "T22",
        "T26",
        "T27",
        "T35",
        "T36",
        *(f"T{i}" for i in range(49, 62)),
    }
)

_DEFAULTS = {
    "T06": {"charge": 0, "multiplicity": 1},
    "T23": {"seed": 42, "num_random_displacements": 1, "displacement_value": 1.0},
    "T24": {"displacement_value": 1.0},
    "T25": {"displacement_value": 1.0},
    "T28": {"count": 1},
    "T29": {"count": 1},
    "T30": {"percent_cumulative": 99.0, "temperature_k": 298.15},
    "T33": {"model_path": ""},
    "T34": {"localized": False},
    "T37": {"max_bytes": 33554432},
}


def mode(role: str) -> str:
    """Identify whether a role occupies, modifies or is independent of a scheduled step."""
    if role == "T01":
        return "input"
    if role in ATTACHED:
        return "attached"
    if role in ANALYSIS:
        return "report"
    if role in ACTIONS:
        return "review"
    return "calculation"


def _rows(name: str) -> list[list[str]]:
    """Read the installed copy in a wheel, checkout or private desktop interpreter."""
    path = files("chemrefine").joinpath("data", "roles", name + ".csv")
    with path.open("r", encoding="utf-8") as stream:
        return list(csv.reader(stream, strict=True))[1:]


@lru_cache(maxsize=1)
def _directory() -> dict[str, Any]:
    """Assemble the reviewed type dictionary separately from dynamic registry information."""
    tasks: dict[str, dict[str, Any]] = {
        code: {
            "id": code,
            "name": name,
            "kind": kind,
            "unit": unit,
            "source": source,
            "inventory": inventory,
            "inputs": [],
            "outputs": [],
            "mode": mode(code),
            "defaults": _DEFAULTS.get(code, {}),
        }
        for code, name, kind, unit, source, inventory in _rows("tasks")
    }
    records: dict[str, dict[str, Any]] = {}
    for code, title, name, shape, presence, meaning in _rows("fields"):
        row = records.setdefault(code, {"id": code, "name": title, "fields": []})
        row["fields"].append(
            {"name": name, "shape": shape, "presence": presence, "meaning": meaning}
        )
    for task, record, direction, role, condition, source in _rows("ports"):
        side = "inputs" if direction == "in" else "outputs"
        tasks[task][side].append(
            {"record": record, "role": role, "condition": condition, "source": source}
        )
    handoffs = [
        {"source": a, "target": b, "condition": tag, "requirement": rule, "origin": origin}
        for a, b, tag, rule, origin in _rows("handoffs")
    ]
    cases = [
        {
            "id": code,
            "group": group,
            "available": available,
            "requested": requested,
            "expected": expected,
            "reason": reason,
            "next_step": action,
            "tasks": t.split(),
            "records": r.split(),
        }
        for code, group, available, requested, expected, reason, action, t, r in _rows(
            "review-cases"
        )
    ]
    return {
        "version": 1,
        "header": records.pop("Header")["fields"],
        "roles": list(tasks.values()),
        "records": list(records.values()),
        "handoffs": handoffs,
        "cases": cases,
    }


def interfaces() -> dict[str, dict[str, Any]]:
    """Attach provider descriptions without treating installed software as authorization."""
    tasks = {row["id"]: {**row, "bindings": []} for row in _directory()["roles"]}
    for name in sorted(ENGINES):
        provider = get_engine(name)
        methods: dict[str, tuple[str, ...]] = getattr(provider, "role_methods", dict)()
        operations = getattr(provider, "operations", ()) or getattr(
            provider, "script_roles", (getattr(provider, "starter_operation", None),)
        )
        for op in operations:
            binding = {
                "engine": name,
                "operation": op,
                "template": isinstance(provider, TemplateDriven)
                and op not in methods.keys() - {"sp"},
                "default": (op == "sp" and op in methods) or isinstance(provider, ArtifactEngine),
            }
            if op in OPERATIONS:
                tasks[OPERATIONS[op]]["bindings"].append(binding)
            for method in methods.get(op or "", ()):
                role = REPORTS.get(method)
                if op == "sp" and method in EXCITED:
                    role = "T10"
                if role:
                    tasks[role]["bindings"].append({**binding, "algorithm": method})
            if op == "sp" and getattr(provider, "supports_role_forces", False):
                tasks["T09"]["bindings"].append(binding)
            if op == "opt_sp" and isinstance(provider, NmsCapableEngine):
                tasks["T13"]["bindings"].append(binding)
                if "pes" in operations:
                    tasks["T14"]["bindings"].append(binding)
                    tasks["T15"]["bindings"].append(binding)
    return tasks


def handoffs() -> dict[tuple[str, str], dict[str, str]]:
    """Return example rules keyed by the producing and consuming roles, never by row number."""
    return {(r["source"], r["target"]): dict(r) for r in _directory()["handoffs"]}


def catalog() -> dict[str, Any]:
    """Return a fresh, JSON-safe scientific directory for editors and API clients."""
    return deepcopy({**_directory(), "roles": list(interfaces().values())})
