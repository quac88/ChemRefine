"""Replay a saddle, displacement, child retry and promotion with persistent atom labels."""

from __future__ import annotations

import json
import shutil
from collections import Counter
from dataclasses import replace
from pathlib import Path
from typing import Any

import numpy as np
import pytest
from replay import ReplaySubmitter, extract_case, forbid_run_batch, recording

from chemrefine import io, scientific
from chemrefine.config import Config, load_config
from chemrefine.engines.api import ParsedResult
from chemrefine.engines.orca.engine import OrcaEngine
from chemrefine.engines.orca.output import parse_output, vibrations
from chemrefine.state import StepContext, StepInputs

_BATCH = "chemrefine.engines._execution.run_batch"
_LABELS = ("proton", "carbon", "nitrogen")
_WINNER = "0_m6_pos"
_RETRIED = "0_m6_neg"


class _SaddleReplay(ReplaySubmitter):
    """The selected scan point 0-5 becomes seed 0, so step 2 becomes 1 and 3 becomes 2."""

    def _satisfy(self, inputs: StepInputs) -> None:
        for inp, out, sid in inputs.files:
            number = 2 if inp.stem == "step1_0" else 3
            home = "step2_ts/0-5" if number == 2 else "step3_settle/0-5"
            original = f"0-5{sid[1:]}"
            if sid != "0":
                home += f"/attempt1/{original}"
            stem = f"step{number}_{original}"
            path = self.case.submitted_file(home, self.served[home], f"{stem}.out")
            self.served[home] += 1
            # Adapt only filenames. The native coordinates, spectra and verdicts stay intact.
            out.write_text(path.read_text().replace(stem, inp.stem))


def _saddle(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Config:
    """Start at the archived barrier, with a nontrivial input-to-evaluation permutation."""
    case = extract_case(recording("ts_path"), tmp_path / "case")
    cfg = load_config(case.config_path)
    points = parse_output(case.submitted_file("step1_scan/0", 0, "step1_0.out"), "pes")
    top = max(points, key=lambda point: point.energy_hartree)
    assert top is points[5] and top.symbols == ("H", "C", "N")
    assert cfg.input is not None
    cfg.input.write_text(
        "3\nProperties=species:S:1:pos:R:3:atom_id:S:1\n"
        + "".join(
            f"{top.symbols[i]} {' '.join(map(str, top.positions[i]))} {_LABELS[i]}\n"
            for i in (2, 0, 1)
        )
    )
    steps = [
        step.model_copy(update={"step": i, "template": f"step{i + 1}.inp"})
        for i, step in enumerate(cfg.steps[1:], 1)
    ]
    monkeypatch.setattr(_BATCH, _SaddleReplay(case))
    return cfg.model_copy(update={"steps": steps})


def test_promotion_preserves_ids_including_displacements_and_retry(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    saddle = _saddle(tmp_path, monkeypatch)
    original = OrcaEngine.prepare
    prepared: Counter[tuple[int, str]] = Counter()

    def capture(engine: OrcaEngine, ctx: StepContext) -> StepInputs:
        for seed in ctx.prev_state.structures:
            prepared[ctx.step_cfg.step, seed.id] += 1
            labels = tuple(seed.atoms.arrays["atom_id"])
            assert labels == (_LABELS[2:] + _LABELS[:2] if ctx.step_cfg.step == 1 else _LABELS)
        return original(engine, ctx)

    monkeypatch.setattr(OrcaEngine, "prepare", capture)
    run = scientific.run(saddle)
    assert prepared == {(1, "0"): 1, (2, "0"): 1, (2, _WINNER): 1, (2, _RETRIED): 2}
    ts, settle = run.steps
    (start,) = ts.selected
    (end,) = settle.selected
    assert start.source_rows == end.source_rows == (1, 2, 0)
    assert start.atom_ids == end.atom_ids == _LABELS
    assert start.structure_id == end.structure_id == "0"
    assert start.sampling is not None and start.sampling.resolved_from is None
    assert start.sampling.displacement is None
    assert start.sampling.imaginary_freqs == ((6, -1426.16),)
    assert end.sampling is not None and end.sampling.resolved_from == _WINNER
    assert end.sampling.imaginary_freqs == ()
    assert end.energy_hartree == pytest.approx(-5.504066223610, abs=1e-11)
    home = saddle.step_dir(saddle.steps[1]) / "0"
    shift = end.sampling.displacement
    assert shift is not None
    assert (shift.mode_index, shift.direction, shift.atom_ids) == (6, "pos", _LABELS)
    (parent,) = parse_output(home / "attempt1/step2_0.out", "opt_sp")
    assert parent.normal_modes is not None
    expected = parent.positions + 0.5 * parent.normal_modes[:, :, 6]
    np.testing.assert_allclose(shift.positions_angstrom, expected, atol=1e-12, rtol=0)
    retry = home / "attempt1" / _RETRIED
    (stopped,) = parse_output(retry / "attempt1" / f"step2_{_RETRIED}.out", "opt_sp")
    (seed,) = io.read_xyz_frames(retry / f"step2_{_RETRIED}_inp.xyz")
    assert stopped.converged is False
    np.testing.assert_array_equal(seed.positions, stopped.positions)
    monkeypatch.setattr(_BATCH, forbid_run_batch)
    saved = scientific.load(saddle)
    assert saved.steps == run.steps == scientific.run(saddle).steps
    (result,) = saved.as_state().structures
    assert result.id == "0" and result.parent_id is None
    assert result.resolved_from == _WINNER
    assert result.imaginary_freqs == {} and result.gibbs_hartree == -5.50715465
    assert result.frequencies == {5: 777.04, 6: 777.05, 7: 2294.66, 8: 3285.99}
    assert tuple(result.atoms.arrays["atom_id"]) == _LABELS
    np.testing.assert_array_equal(result.atoms.positions, end.positions_angstrom)


@pytest.fixture(scope="module")
def promoted(tmp_path_factory: pytest.TempPathFactory) -> Config:
    """Replay once. Each negative case receives an isolated copy of the result tree."""
    with pytest.MonkeyPatch.context() as patch:
        config = _saddle(tmp_path_factory.mktemp("promoted"), patch)
        scientific.run(config)
    return config


@pytest.mark.parametrize(
    ("damage", "reason"),
    [
        ("step2_0.out", "Changed promoted job file"),
        ("step2_0.inp", "Changed promoted job file"),
        ("step2_0_inp.xyz", "Changed promoted job file"),
        ("step2_0.xyz", "Changed promoted geometry"),
        ("attempt1/step2_0.out", "verified evaluations disagree"),
        (f"attempt1/{_RETRIED}/attempt1/step2_{_RETRIED}.out", "verified evaluations disagree"),
        ("resolved_from", "Unproven normal-mode promotion"),
        ("criterion_key", "restart prefix"),
        ("missing_children", "Missing displacement attempt"),
        ("cached_winner", "disagrees with native evidence"),
        ("no_minimum", "No verified displacement resolved"),
    ],
)
def test_changed_promotion_evidence_blocks_load_and_resume(
    promoted: Config, tmp_path: Path, monkeypatch: pytest.MonkeyPatch, damage: str, reason: str
) -> None:
    monkeypatch.setattr(_BATCH, forbid_run_batch)
    saddle = promoted.model_copy(update={"output_dir": tmp_path / "outputs"})
    shutil.copytree(promoted.output_dir, saddle.output_dir)
    home = saddle.step_dir(saddle.steps[1]) / "0"
    if damage == "cached_winner":
        path = home.parent / "_cache/step.json"
        data = json.loads(path.read_text())
        data["structures"][0]["resolved_from"] = _RETRIED
        path.write_text(json.dumps(data))
    elif damage == "no_minimum":
        # Retain the old resolution but give both children an unstable vibration.
        for child, freq in ((_WINNER, "777.05"), (_RETRIED, "594.95")):
            path = home / "attempt1" / child / f"step2_{child}.out"
            row = f"{freq} cm**-1"
            path.write_text(path.read_text().replace(row, f"-{row}  ***imaginary mode***"))
    elif damage == "missing_children":
        # Leave a valid round one but remove both sides of the displacement.
        for path in (home / "attempt1").glob("step2_0*"):
            shutil.copyfile(path, home / path.name)
        shutil.rmtree(home / "attempt1")
    elif damage in {"resolved_from", "criterion_key"}:
        path = home / "attempt1/resolution.json"
        data = json.loads(path.read_text())
        assert data["resolved_from"] == _WINNER
        data[damage] = _RETRIED if damage == "resolved_from" else "wrong"
        path.write_text(json.dumps(data))
    else:
        path = home / damage
        path.write_bytes(path.read_bytes() + b"\n")
    for action in (scientific.load, scientific.run):
        with pytest.raises(ValueError, match=reason):
            action(saddle)


def test_provider_must_retain_the_spectrum_even_at_target(
    promoted: Config, monkeypatch: pytest.MonkeyPatch
) -> None:
    verify = vibrations.verify_vibrations

    def omit_table(**kwargs: Any) -> tuple[ParsedResult, tuple[int, ...]]:
        value, rows = verify(**kwargs)
        return replace(value, frequencies=None), rows

    monkeypatch.setattr(vibrations, "verify_vibrations", omit_table)
    with pytest.raises(ValueError, match="Missing verified vibration table"):
        scientific.load(promoted)
