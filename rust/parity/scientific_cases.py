"""Cross-check dimension, identity and provenance decisions without external engines."""

# ruff: noqa: S101 -- regression checks
from itertools import permutations, product
from typing import get_args

import _chemrefine_planner_test as native
import numpy as np
import pytest
from ase import Atoms
from native_planner import NativePlanner
from test_cache import _cfg, _results

from chemrefine import _decisions as d
from chemrefine import _scientific as s
from chemrefine import cache, filtering, quantities
from chemrefine.config import EnergyType, MinSample
from chemrefine.engines._job import build_structures
from chemrefine.engines.api import ParsedResult
from chemrefine.errors import ChemRefineError
from chemrefine.state import PipelineState, Structure

PROOF = s.Provenance("input:3", "revision", "0:1", "hf", "final", "attempt2")
WATER = s.Label(PROOF, ("O", "H-left", "H-right"), (0, 1, 2))
UNITS = ("hartree", "ev", "kj/mol", "kcal/mol", "bohr", "angstrom", "ev/angstrom", "hartree/bohr")


@pytest.mark.parametrize("source,target", list(product(UNITS, repeat=2)))
def test_conversion_matrix(source, target):
    """Keep the exact factor and array bytes, including signed zeros and strided arrays."""
    planner = NativePlanner()
    array = np.array([[-0.0, 1.5, -3.0], [1e-100, 0, 1e100]])[:, ::-1]
    for value in (array, 3, -1.125):
        with d.using(None):
            try:
                expected = quantities.convert(value, source, target)
            except ValueError as exc:
                with d.using(planner.recovery), pytest.raises(ValueError) as actual:
                    quantities.convert(value, source, target)
                assert str(actual.value) == str(exc)
                continue
        with d.using(planner.recovery):
            actual = quantities.convert(value, source, target)
        if source == target:
            assert actual is value
        elif isinstance(value, np.ndarray):
            assert actual.dtype == expected.dtype and actual.shape == expected.shape
            assert actual.tobytes() == expected.tobytes()
        else:
            assert actual.hex() == expected.hex()
    assert planner.decisions == ([] if source == target else ["units"] * 3)


def test_aliases_preserve_existing_spelling_and_unknown_same_unit_noops():
    with d.using(NativePlanner().recovery):
        for a, b in quantities._ALIASES.items():
            assert quantities.convert(1.0, f" {a.upper()} ", b) == 1.0
        assert quantities.convert(1.0, " Å ", "bohr") == 1 / quantities.BOHR_TO_ANGSTROM
        marker = np.zeros(3)
        assert quantities.convert(marker, "other", " OTHER ") is marker
        with pytest.raises(ValueError, match="unknown unit"):
            quantities.convert(1.0, chr(0xD800), "ev")
        for sign in (0.0, -0.0, 1.0, -1.0):
            scale = quantities.convert(sign, "hartree/bohr", "ev/angstrom")
            force = sign * native.factor_v6("hartree/bohr", "ev/angstrom", True)
            assert force.hex() == (-scale).hex()


@pytest.mark.parametrize("kind", get_args(EnergyType))
def test_equal_energy_units_do_not_allow_interchanging_thermochemistry(kind):
    sample = MinSample(method="min", count=1, energy_type=kind)
    expected = filtering.ranking_energy(sample)
    planner = NativePlanner()
    with d.using(planner.recovery):
        assert filtering.ranking_energy(sample) == expected
    assert planner.decisions == ["ranking"]


@pytest.mark.parametrize("sid", ["0-5", "7_m2_pos", "001", "μ", chr(0xD800), r"\ud800"])
@pytest.mark.parametrize("size", [0, 1, 3])
def test_step_identity_and_fanout_keep_original_objects(sid, size):
    forces = np.array([[0.0, -0.0, 1.0]])
    item = ParsedResult(("H",), np.zeros((1, 3)), -1.0, forces)
    parent = Structure(sid, Atoms("H"), parent_id="source")
    planner = NativePlanner()
    with d.using(planner.recovery):
        built = build_structures([(sid, [item] * size)], PipelineState((parent,)))
    assert planner.decisions == ["lineage"] * size
    for i, child in enumerate(built.structures):
        expected = (sid, "source") if size == 1 else (f"{sid}-{i}", sid)
        assert (child.id, child.parent_id) == expected
        assert child.forces_ev_per_a is forces and not forces.flags.writeable


def test_atom_correspondence_across_two_step_orders():
    orders = list(permutations(range(3)))
    with d.using(NativePlanner().recovery):
        for first, second in product(orders, repeat=2):
            out = s.compose(s.compose(WATER, first), second)
            assert out.rows == tuple(first[i] for i in second)
            assert out.atom_ids == tuple(WATER.atom_ids[i] for i in out.rows)
            assert s.pair(out, out) == "match"
            assert s.pair(out, WATER) == ("match" if out.rows == WATER.rows else "conflict")


@pytest.mark.parametrize("bad", [(1, 0, 0), (2, 1), (-1, 0, 1), (False, 1, 2), (2**100, 0, 1)])
def test_invalid_indices_do_not_establish_a_proof(bad):
    with d.using(NativePlanner().recovery):
        incorrect = WATER._replace(rows=bad)
        assert s.pair(incorrect, incorrect) == "conflict"
        with pytest.raises(ValueError, match="atom correspondence"):
            s.compose(WATER, bad)
    with pytest.raises((TypeError, ValueError, OverflowError)):
        native.compose_v6(WATER.atom_ids, WATER.rows, bad)


def test_missing_evidence_and_opaque_atom_names():
    with d.using(NativePlanner().recovery):
        for blank in ("", "\x1c", "  ", "\t"):
            unknown = WATER._replace(provenance=PROOF._replace(geometry=blank))
            assert s.pair(unknown, WATER) == "unverified"
            bad = WATER._replace(atom_ids=("O", blank, "H"))
            assert s.pair(bad, bad) == "conflict"
        opaque = WATER._replace(atom_ids=("O", chr(0xD800), r"\ud800"))
        assert s.pair(opaque, opaque) == "match"
        assert s.compose(opaque, (0, 2, 1)).atom_ids == ("O", r"\ud800", chr(0xD800))


@pytest.mark.parametrize("charge, multiplicity", [(False, 1), (0, True)])
def test_molecular_state_rejects_boolean_aliases(charge, multiplicity):
    with pytest.raises(TypeError):
        native.molecular_v6(b"\x02", b"\x02", [0], charge, multiplicity)


@pytest.mark.parametrize("charge", [-1, 0, 1, 11])
def test_full_electron_state_and_element_permutations(charge):
    for multiplicity, order in product(range(15), permutations(range(3))):
        state = s.MolecularState(bytes([8, 1, 1]), bytes([1, 8, 1]), order, charge, multiplicity)
        expected = state.compatible()
        with d.using(NativePlanner().recovery):
            assert state.compatible() is expected


@pytest.mark.parametrize("answer", [([0, 1, 2], [0, True, 2]), ([0, 2, 2], [0, 1, 2]), ([], [])])
def test_bad_layout_from_planner_never_causes_a_cache_miss_or_overwrite(
    tmp_path, monkeypatch, answer
):
    cfg, results = _cfg(), _results()
    key = cache.StepKey.of(cfg, results.structures, None)

    def save():
        cache.save(
            step_cfg=cfg, key=key, results=results, step_dir=tmp_path, chemrefine_version="test"
        )

    save()
    before = {p: p.read_bytes() for p in (tmp_path / "_cache").iterdir()}
    monkeypatch.setattr(native, "scientific_v6", lambda *_: answer)
    with d.using(NativePlanner().recovery):
        with pytest.raises(ChemRefineError, match="Scientific"):
            cache.load_if_valid(key=key, step_dir=tmp_path)
        with pytest.raises(ChemRefineError, match="Scientific"):
            save()
    assert before == {p: p.read_bytes() for p in (tmp_path / "_cache").iterdir()}


def test_wrong_unit_or_provenance_verdict_is_refused(monkeypatch):
    monkeypatch.setattr(native, "factor_v6", lambda *_: 1.0)
    monkeypatch.setattr(native, "pair_v6", lambda *_: "match")
    with d.using(NativePlanner().recovery):
        with pytest.raises(ChemRefineError, match="UnitScale"):
            quantities.convert(1.0, "ev", "hartree")
        with pytest.raises(ChemRefineError, match="Pair"):
            s.pair(WATER, WATER._replace(provenance=PROOF._replace(evaluation="different")))


@pytest.mark.parametrize("bad", [float("inf"), float("-inf"), float("nan")])
def test_optional_scalar_measurements(bad):
    planner = NativePlanner()
    with d.using(planner.recovery):
        assert d.choose(d.Measurements((None, 0.0, None, None), (-1.0, 0.0)), True)
        for i in range(4):
            energies = tuple(bad if j == i else None for j in range(4))
            assert not d.choose(d.Measurements(energies, ()), False)
        assert not d.choose(d.Measurements((None,) * 4, (0.0, bad)), False)
    assert planner.decisions == ["measurements"] * 6
