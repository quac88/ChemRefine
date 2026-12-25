"""Scientific metadata contracts that also run from the universal Python package."""

import json
from dataclasses import replace

import numpy as np
import pytest
from test_cache import _cfg, _results

from chemrefine import _decisions, cache
from chemrefine import _scientific as s
from chemrefine.errors import CacheError, ChemRefineError
from chemrefine.state import StepResults

PROOF = s.Provenance("file:0", "ordered-geometry", "0:1", "hf", "cycle-1", "attempt-1")
WATER = s.Label(PROOF, ("O", "H-left", "H-right"), (0, 1, 2))


def test_two_reorders_retain_each_atoms_original_row():
    once = s.compose(WATER, (1, 2, 0))
    twice = s.compose(once, (1, 2, 0))
    assert twice == s.Label(PROOF, ("H-right", "O", "H-left"), (2, 0, 1))
    assert s.pair(once, once) == "match"
    assert s.pair(once, twice) == "conflict"
    assert s.pair(None, once) == "missing-energy"
    assert s.pair(once, None) == "missing-forces"
    assert s.pair(once, once._replace(provenance=None)) == "unverified"
    assert s.pair(once, once._replace(provenance=PROOF._replace(source=" "))) == "unverified"
    assert s.pair(once, once._replace(provenance=PROOF._replace(attempt="2"))) == "conflict"


@pytest.mark.parametrize("bad", [(0, 1), (0, 1, 1), (0, False, 2), (0, -1, 2), (0, 1, 3)])
def test_ambiguous_rows_cannot_support_an_identity_claim(bad):
    with pytest.raises(ValueError, match="atom correspondence"):
        s.compose(WATER, bad)
    broken = WATER._replace(rows=bad)
    assert s.pair(broken, broken) == "conflict"


def test_invalid_atom_ids_are_not_repaired_by_row_position():
    for ids in ((), ("x", "x", "O"), ("O", "", "H")):
        broken = WATER._replace(atom_ids=ids)
        with pytest.raises(ValueError):
            s.compose(broken, (0, 1, 2))


def test_molecular_claims_require_matching_elements_and_possible_spin():
    water = s.MolecularState(bytes([8, 1, 1]), bytes([1, 8, 1]), (1, 0, 2), 0, 1)
    assert water.compatible()
    assert water._replace(charge=1, multiplicity=2).compatible()
    assert not water._replace(rows=(0, 1, 2)).compatible()
    assert not water._replace(rows=(0, 1, 1)).compatible()
    assert not water._replace(charge=True).compatible()
    assert not s.MolecularState(bytes([119]), bytes([119]), (0,), 0, 2).compatible()
    assert not water._replace(multiplicity=0).compatible()
    assert not water._replace(multiplicity=2).compatible()
    assert not water._replace(multiplicity=13).compatible()
    assert not water._replace(charge=2**70).compatible()


def test_bad_force_block_cannot_replace_a_valid_cache(tmp_path):
    cfg, results = _cfg(), _results()
    key = cache.StepKey.of(cfg, results.structures, None)

    def save(rows):
        cache.save(
            step_cfg=cfg, key=key, results=rows, step_dir=tmp_path, chemrefine_version="test"
        )

    save(results)
    before = {p: p.read_bytes() for p in (tmp_path / "_cache").iterdir()}
    bad = replace(results.structures[0], forces_ev_per_a=np.zeros((2, 3)))
    with pytest.raises(CacheError, match="layout"):
        save(StepResults((bad,)))
    assert before == {p: p.read_bytes() for p in (tmp_path / "_cache").iterdir()}

    def disagree(fact):
        if isinstance(fact, _decisions.Identity):
            return True
        assert isinstance(fact, _decisions.Scientific)
        return ([0], [0])

    with _decisions.using(disagree), pytest.raises(ChemRefineError, match="Scientific"):
        cache.load_if_valid(key=key, step_dir=tmp_path)


def test_non_vector_force_mask_is_a_cache_error(tmp_path):
    with pytest.raises(CacheError, match="mask layout"):
        cache._check_layout([], {"forces_present": np.zeros((0, 1), dtype=bool)}, tmp_path)


def test_equal_data_bytes_do_not_make_a_transposed_force_table_valid(tmp_path):
    records = [cache.structure_record(row) for row in _results().structures]
    arrays = cache._split_arrays(records)
    digest = cache._arrays_digest(arrays)
    arrays["forces"] = arrays["forces"].reshape(3, 2)
    assert cache._arrays_digest(arrays) == digest
    with pytest.raises(CacheError, match="forces layout"):
        cache._check_layout(records, arrays, tmp_path)


@pytest.mark.parametrize("field", ["energy_hartree", "gibbs_hartree", "frequencies"])
def test_nonfinite_metadata_cannot_be_reused(tmp_path, field):
    cfg, results = _cfg(), _results()
    key = cache.StepKey.of(cfg, results.structures, None)
    cache.save(step_cfg=cfg, key=key, results=results, step_dir=tmp_path, chemrefine_version="test")
    doc = tmp_path / "_cache/step.json"
    data = json.loads(doc.read_bytes())
    data["structures"][0][field] = {"1": float("inf")} if field == "frequencies" else float("nan")
    doc.write_text(json.dumps(data), encoding="utf-8")
    with pytest.raises(CacheError, match="non-finite energy or frequency"):
        cache.load(tmp_path)
    assert cache.load_if_valid(key=key, step_dir=tmp_path) is None
