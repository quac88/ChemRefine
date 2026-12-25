"""Opt-in provenance is checked before training and never spills over into ordinary runs."""

import hashlib
import json
from dataclasses import replace

import numpy as np
import pytest
from ase import Atoms

from chemrefine import _evidence as e
from chemrefine import _scientific as s
from chemrefine.engines.mlip.train.base import split_structures
from chemrefine.errors import ConfigError
from chemrefine.state import Structure


def _document(version=1):
    frame = {
        "structure_id": "0",
        "atom_ids": ["L", "R"],
        "symbols": ["H", "H"],
        "source_digest": "d" * 64,
        "source_index": 0,
    }
    row = {
        "structure_id": "0",
        "evaluation_id": "e" * 64,
        "atom_ids": ["R", "L"],
        "source_rows": [1, 0],
        "output_sha256": "c" * 64,
        "positions_angstrom": [[0, 0, 0], [0.74, 0, 0]],
        "energy_hartree": -1.1,
        "forces_ev_per_a": [[0.3, 0, 0], [-0.3, 0, 0]],
    }
    step = {"request_id": "a" * 64, "evaluations": [row]}
    state = {"charge": 0, "multiplicity": 1}
    doc = {"version": f"chemrefine.scientific/{version}", "status": "verified"}
    if version == 1:
        return {**doc, **step, "request": dict(frames=[frame], fingerprint="key", **state)}
    return {
        **doc,
        "steps": [dict(fingerprint="key", **step)],
        "frames": [frame],
        "plan": [dict(number=1, kind="engrad", **state)],
    }


def _receipt(doc):
    raw = json.dumps(doc).encode()
    return e.Receipt(raw, hashlib.sha256(raw).hexdigest(), 1, "key", ("e" * 64,), 0, 1)


def _input():
    atoms = Atoms("HH", positions=[[0, 0, 0], [0.74, 0, 0]])
    atoms.new_array("atom_id", np.array(["R", "L"]))
    return Structure(
        id="0",
        atoms=atoms,
        energy_hartree=-1.1,
        forces_ev_per_a=np.array([[0.3, 0, 0], [-0.3, 0, 0]]),
    )


def _split(row):
    return split_structures([row], valid_fraction=0, test_fraction=0, seed=42)


@pytest.mark.parametrize("version", range(1, 6))
def test_scientific_rows_follow_evaluated_atom_order(version):
    proof = _receipt(_document(version))
    row = _input()
    (pair,) = proof.labels([row])
    assert s.pair(*pair) == "match"
    assert pair.energy.atom_ids == ("R", "L")
    assert pair.energy.rows == (1, 0)
    assert pair.energy.provenance.evaluation == "e" * 64
    with e.using(proof):
        assert _split(row).train[0] is row
    assert e.current() is None


@pytest.mark.parametrize(
    "changes",
    [
        {"sha256": "0" * 64},
        {"step": 0},
        {"step": 2},
        {"charge": 1},
        {"fingerprint": "other"},
        {"selected": ("b" * 64,)},
        {"selected": ()},
    ],
)
def test_an_independent_receipt_must_match(changes):
    original = _receipt(_document())
    with e.using(original):
        with (
            e.using(replace(original, **changes)),
            pytest.raises(ConfigError, match="scientific evidence"),
        ):
            _split(_input())
        assert e.current() is original
    assert e.current() is None


@pytest.mark.parametrize(
    "problem",
    [
        "partial",
        "unknown",
        "empty",
        "step",
        "duplicate",
        "missing",
        "alias",
        "null",
        "ambiguous",
        "negative",
        "large",
        "bool",
        "misordered",
        "incomplete",
        "spin",
        "absent-energy",
        "nonfinite",
        "bad-forces",
    ],
)
def test_invalid_history_cannot_supply_training_labels(problem):
    doc = _document(4)
    row = doc["steps"][0]["evaluations"][0]
    if problem == "partial":
        doc["status"] = "prepared"
    elif problem == "unknown":
        doc["version"] = "chemrefine.scientific/99"
    elif problem == "empty":
        doc["steps"] = []
    elif problem == "step":
        doc["plan"][0]["number"] = 2
    elif problem == "duplicate":
        doc["frames"] *= 2
    elif problem == "missing":
        doc["frames"] = []
    elif problem == "alias":
        row["atom_ids"] = ["R", "R"]
    elif problem == "null":
        row["source_rows"] = [None, 0]
    elif problem == "ambiguous":
        row["atom_ids"] = ["R", " "]
    elif problem == "negative":
        row["source_rows"] = [-1, 0]
    elif problem == "large":
        row["source_rows"] = [1, 2**100]
    elif problem == "bool":
        row["source_rows"] = [True, 0]
    elif problem == "misordered":
        row["source_rows"] = [0, 1]
    elif problem == "incomplete":
        doc["frames"][0]["symbols"].pop()
    elif problem == "spin":
        doc["frames"][0]["symbols"][0] = "He"
    elif problem == "absent-energy":
        row["energy_hartree"] = None
    elif problem == "nonfinite":
        row["energy_hartree"] = float("nan")
    else:
        row["forces_ev_per_a"].pop()
    with pytest.raises(ConfigError, match="scientific evidence"):
        _receipt(doc).labels([_input()])


@pytest.mark.parametrize(
    "field", ["forces", "positions", "ids", "symbols", "state", "winner", "parent"]
)
def test_data_are_rechecked_at_point_of_consumption(field):
    before = _input()
    if field == "forces":
        row = replace(before, forces_ev_per_a=before.forces_ev_per_a[::-1])
    elif field == "positions":
        row = before
        row.atoms.positions[1, 0] += 1e-8
    elif field == "ids":
        row = before
        row.atoms.arrays["atom_id"][:] = ["L", "R"]
    elif field == "symbols":
        row = before
        row.atoms.numbers[0] = 2
    elif field == "state":
        row = replace(before, energy_hartree=-1.100001)
    elif field == "winner":
        row = replace(before, resolved_from="child")
    else:
        row = replace(before, parent_id="other")
    with e.using(_receipt(_document())), pytest.raises(ConfigError, match="scientific evidence"):
        _split(row)
    # No implicit lookup or sticky receipt in legacy training.
    assert _split(row).train[0] is row


@pytest.mark.parametrize("alias", [True, np.bool_(True), np.array([1.0])])
def test_boolean_or_array_cannot_prove_a_scalar_energy(alias):
    doc = _document()
    doc["evaluations"][0]["energy_hartree"] = 1.0
    with pytest.raises(ConfigError, match="scientific evidence"):
        _receipt(doc).labels([replace(_input(), energy_hartree=alias)])


def test_boolean_force_table_cannot_prove_zero_forces():
    doc = _document()
    doc["evaluations"][0]["forces_ev_per_a"] = [[0.0, 0.0, 0.0]] * 2
    with pytest.raises(ConfigError, match="scientific evidence"):
        _receipt(doc).labels([replace(_input(), forces_ev_per_a=np.zeros((2, 3), dtype=bool))])


def test_rounding_the_observed_energy_cannot_lower_the_reference_precision():
    observed = replace(_input(), energy_hartree=np.float32(-1.1))
    with pytest.raises(ConfigError, match="scientific evidence"):
        _receipt(_document()).labels([observed])


def test_explicit_additions_and_no_force_table():
    doc = _document(3)
    doc["plan"][0].update(kind="docker", charge=1)
    row = doc["steps"][0]["evaluations"][0]
    row["inventory"] = {
        "root_id": "0",
        "parent_id": "0",
        "symbols": ["H", "He", "H"],
        "additions": [{"atom_ids": ["guest"], "symbols": ["He"]}],
    }
    row.update(atom_ids=["R", "guest", "L"], source_rows=[1, None, 0], forces_ev_per_a=None)
    row["positions_angstrom"].insert(1, [2, 1, 0])
    observed = Structure(
        id="0",
        atoms=Atoms("HHeH", positions=row["positions_angstrom"]),
        parent_id="0",
        energy_hartree=-1.1,
    )
    receipt = _receipt(doc)
    (pair,) = receipt.labels([observed])
    assert pair.energy.rows == (1, 2, 0) and pair.forces is None
    with e.using(receipt), pytest.raises(ConfigError, match="has no forces"):
        _split(observed)
    row["inventory"]["symbols"][1] = "H"
    with pytest.raises(ConfigError):
        _receipt(doc).labels([observed])


def test_revisions_identify_occurrences_without_guessing_from_structure_id():
    a, b, c = ("a", "1"), ("a", "2"), ("b", "3")
    link = e.Binding("abc", "abc", (a, b, c), (c, a))
    assert link.indices() == [2, 0]
    assert link._replace(selected=(a, a)).indices() is None
    assert link._replace(available=(a, b, c, a)).indices() is None
    assert link._replace(selected=(("b", "1"),)).indices() is None
    assert e.Inventory(("X",), (), ("X",), (False,)).indices() is None
