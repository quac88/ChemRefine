"""Consumer rules that must hold with the ordinary Python installation."""

import json
from dataclasses import replace

import numpy as np
import pytest
from test_step import _config, _seed_state
from test_step_artifact import _StubArtifactEngine

from chemrefine import _handoff, _scientific, cache, step
from chemrefine.errors import CacheError
from chemrefine.state import PipelineState


@pytest.mark.parametrize(
    ("required", "verdict"),
    [
        ((("a", "1"), ("b", "2")), "match"),
        ((("a", "1"),), "count"),
        ((("b", "2"), ("a", "1")), "order"),
        ((("a", "1"), ("b", "3")), "revision"),
        ((("a", "1"), ("b", None)), "unverified"),
        ((("a", " "), ("b", "3")), "revision"),
    ],
)
def test_ordered_handoff_checks_every_occurrence(required, verdict):
    inputs = (("a", "1"), ("b", "2"))
    assert _handoff.Parents(inputs, required).check() == verdict


def test_unverified_labels_remain_usable_only_for_ordinary_training():
    legacy = _scientific.Label(None, (), ())
    labels = [_scientific.Pair(legacy, legacy), _scientific.Pair(None, None)]
    assert _handoff.training(labels, require_verified=False) == (1, "missing-energy")
    assert _handoff.training(labels, require_verified=True) == (0, "unverified")
    provenance = _scientific.Provenance("water", "frame", "singlet", "hf", "cycle-1", "attempt")
    value = _scientific.Label(provenance, ("H1", "H2"), (0, 1))
    different = value._replace(provenance=provenance._replace(evaluation="cycle-2"))
    assert _handoff.training([_scientific.Pair(value, value)], require_verified=True) is None
    assert _handoff.training([_scientific.Pair(value, different)], require_verified=False) == (
        0,
        "conflict",
    )


@pytest.mark.parametrize("ids", [["1", "0"], ["0"], ["0", None]])
def test_a_contradictory_parent_list_cannot_authorize_reuse_or_recomputation(tmp_path, ids):
    config = _config(tmp_path)
    cfg = config.steps[0]
    state = _seed_state(["0", "1"])
    step.run_step(config, cfg, state)
    path = config.step_dir(cfg) / "_cache" / "step.json"
    doc = json.loads(path.read_bytes())
    doc["parent_ids"] = ids
    path.write_text(json.dumps(doc), encoding="utf-8")
    before = {p: p.read_bytes() for p in config.output_dir.rglob("*") if p.is_file()}
    with pytest.raises(CacheError, match="cached parents"):
        step.run_step(config, cfg, state)
    assert before == {p: p.read_bytes() for p in config.output_dir.rglob("*") if p.is_file()}


def test_changed_forces_cannot_reuse_a_trained_product_with_the_same_step_key(
    tmp_path, monkeypatch
):
    config = _config(tmp_path)
    cfg = config.steps[0]
    seed = replace(_seed_state(["0"]).structures[0], forces_ev_per_a=np.zeros((1, 3)))
    changed = replace(seed, forces_ev_per_a=np.ones((1, 3)))
    assert cache.structure_digest(seed) == cache.structure_digest(changed)
    engine = _StubArtifactEngine()
    monkeypatch.setattr(step, "get_step_engine", lambda _: engine)
    step.run_step(config, cfg, PipelineState((seed,)), engine=engine)
    with pytest.raises(CacheError, match="selected labels"):
        step.run_step(config, cfg, PipelineState((changed,)), engine=engine)
    with pytest.raises(CacheError, match="selected labels"):
        step.rebuild_cache_step(config, cfg, PipelineState((changed,)))
    assert engine.submits == 1
    assert step.run_step(config, cfg, PipelineState((seed,)), engine=engine).cache_hit
