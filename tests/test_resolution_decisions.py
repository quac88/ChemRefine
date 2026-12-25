"""The Python fallback protects the same scientific evidence as the native planner."""

from dataclasses import replace

import numpy as np
import pytest
from test_nms import _ctx, _h2, _modes
from test_step_artifact import _StubArtifactEngine

from chemrefine import _resolution, job_log, nms, step
from chemrefine.engines.qchem.output.frequencies import parse_frequency_block
from chemrefine.errors import CacheError
from chemrefine.state import StepInputs


@pytest.mark.parametrize(
    "name", ["", ".", "..", "../sibling", "/tmp/child", "bad\0name", None, 1, True, {}]
)
def test_invalid_resolution_cannot_name_a_child_outside_its_attempt(tmp_path, name):
    structure = tmp_path / "parent"
    attempt = structure / "attempt1"
    attempt.mkdir(parents=True)
    nms._write_resolution(attempt, name, "new")
    assert nms._read_resolution(structure, "old") is None
    with pytest.raises(CacheError, match="invalid child ID"):
        nms._read_resolution(structure, "new")


def test_missing_displacement_rows_cannot_spawn_copies_of_the_parent():
    text = """VIBRATIONAL ANALYSIS
Mode: 1
Frequency: -1.23
X Y Z
H 0.0 0.0 1.0
H 0.0 0.0 -1.0
Mode: 2
Frequency: -4.56
X Y Z
H 1.0 0.0 0.0
"""
    imaginary, table, tensor = parse_frequency_block(text, n_atoms=2)
    assert set(imaginary) == {6, 7}
    row = replace(_h2("0"), imaginary_freqs=imaginary, frequencies=table, normal_modes=tensor)
    children = nms._children_for(row, nms.NmsOptions())
    assert [c.id for c in children] == ["0_m6_pos", "0_m6_neg"]


def test_bad_mode_indices_or_columns_cannot_produce_children():
    modes = _modes(4)
    modes[0, 0, 0] = np.inf
    modes[0, 0, 1] = np.nan
    modes[0, 0, 2] = np.finfo(float).max
    row = replace(_h2("0"), imaginary_freqs=dict.fromkeys(range(-1, 3), -1.0), normal_modes=modes)
    opts = nms.NmsOptions(displacement_value=2.0)
    assert nms._children_for(row, opts) == []
    assert nms._children_for(replace(row, normal_modes=modes[:, :, 0]), opts) == []


@pytest.mark.parametrize("source,parent", [("../outside", "0"), ("0_m1_pos", "..")])
def test_reject_unsafe_promotion_before_any_write(tmp_path, source, parent):
    ctx = _ctx(tmp_path, (_h2("0"),))
    with pytest.raises(CacheError, match="invalid NMS"):
        nms._install_winner(_h2("0"), source, parent, ctx, tmp_path / "attempt1", "criterion")
    assert not list(tmp_path.rglob("*"))


def test_only_successful_operations_are_acknowledged():
    order = _resolution.PromotionSequence()
    with order.effect("record"):
        pass
    with pytest.raises(SystemExit), order.effect("seal"):
        raise SystemExit(143)
    assert order.progress.completed == ("record",)


def test_unresolved_children_keep_the_first_lowest_ranking_occurrence(tmp_path):
    parent = _h2("0")
    ctx = _ctx(tmp_path, (parent,))
    first = _h2("same", energy=-2.0)
    other = replace(first, atoms=first.atoms.copy())
    survivors, failures = nms._select_survivors(
        [], [_h2("first", energy=None), first, other], parent, ctx.step_cfg, 0
    )
    assert not survivors
    assert failures[0].best is first


@pytest.mark.parametrize("failed", [False, True])
def test_a_definite_failure_takes_priority_but_the_first_unverified_reason_stays(
    tmp_path, monkeypatch, failed
):
    ctx = _ctx(tmp_path, (_h2("0"),))
    engine = _StubArtifactEngine()
    initial = engine.prepare(ctx)
    engine.submit(initial, ctx)
    inputs = StepInputs(files=initial.files * 5)
    reads = []
    sequence = iter(
        [job_log.Footer(0, True), None, None, job_log.Footer(7 if failed else 0, True), None]
    )

    def observe(_path):
        reads.append(_path)
        return next(sequence)

    monkeypatch.setattr(job_log, "read_footer", observe)
    problem = step._unfinished(engine, ctx, inputs)
    assert problem is not None and problem.adoptable is not failed
    assert ("exit_code=7" if failed else "scratch_kept=true") in problem.why
    assert len(reads) == (4 if failed else 5)
