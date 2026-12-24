"""Test actual job preparation, parser, filtering and persistence with reordered ORCA rows."""

from __future__ import annotations

import json
from dataclasses import replace
from pathlib import Path

import pytest
from pydantic import ValidationError
from replay import forbid_run_batch
from synthetic import synthetic_gradient_block

from chemrefine import ids, io, scientific
from chemrefine.config import Config, MinSample, load_config
from chemrefine.engines import api
from chemrefine.engines.orca.engine import OrcaEngine
from chemrefine.quantities import HARTREE_PER_BOHR_TO_EV_PER_A
from chemrefine.state import JobBatch, StepInputs

_BATCH = "chemrefine.engines._execution.run_batch"


def _case(root: Path, operations=("Opt", "EnGrad", "SP"), count=3) -> Config:
    templates = root / "templates"
    templates.mkdir(parents=True)
    (templates / "cpu.slurm.header").write_text("#!/bin/bash\n")
    (root / "waters.xyz").write_text(
        "".join(
            "3\nProperties=species:S:1:pos:R:3:atom_id:S:1:origin_group:S:1\n"
            f"O 0 0 0 O-{i} core\nH {0.95 + i * 0.01} 0 0 L-{i} left\nH -0.2 0.9 0 R-{i} right\n"
            for i in range(count)
        )
    )
    spec = (
        "input: ./waters.xyz\ntemplate_dir: ./templates\noutput_dir: ./outputs\n"
        "dispatch: local\nmax_cores: 1\nexecutables: {orca: orca}\nsteps:\n"
    )
    for number, kind in enumerate(operations, 1):
        spec += f"  - step: {number}\n    name: job{number}\n    engine: orca\n"
        if count > 1 and number <= 2:
            spec += f"    sample: {{method: min, count: {3 - number}}}\n"
        (templates / f"step{number}.inp").write_text(f"! HF STO-3G {kind}\n")
    (root / "input.yaml").write_text(spec)
    return load_config(root / "input.yaml")


def _evaluation(atoms, energy, *, gradient, charge, multiplicity):
    table = io.plain_xyz_text(atoms).splitlines()[2:]
    text = (
        "CARTESIAN COORDINATES (ANGSTROEM)\n---------\n" + "\n".join(table) + "\n---------\n"
        f"Total Charge Charge .... {charge}\nMultiplicity Mult .... {multiplicity}\n"
        "* SCF CONVERGED AFTER 2 CYCLES *\n"
        f"FINAL SINGLE POINT ENERGY {energy:.9f}\n"
    )
    if gradient:
        text += synthetic_gradient_block(
            [(i, atom.symbol, i, 0, 0) for i, atom in enumerate(atoms, 1)]
        )
    return text


def _native(ctx, rendered, sid, *, exhausted=False, jump=0.05):
    """Permute atoms at every stage, including the two indistinguishable H rows."""
    i = ctx.step_cfg.step
    atoms = io.read_xyz_frames(ids.input_geometry_path(ctx.step_dir, i, sid))[0]
    settings = {"charge": ctx.charge, "multiplicity": ctx.multiplicity}
    lines = [*rendered.splitlines(), "****END OF INPUT****"]
    text = "".join(f"| {n}> {line}\n" for n, line in enumerate(lines, 1))
    energy = -75.0 - int(sid) / 10 - i / 100
    if "Opt" in rendered:
        text += "* Geometry Optimization Run *\nMax. no of cycles MaxIter .... 2\n"
        text += "* GEOMETRY OPTIMIZATION CYCLE 1 *\n"
        text += _evaluation(atoms[[2, 0, 1]], energy + 1, gradient=True, **settings)
        text += "The optimization has not yet converged\n"
        moved = atoms.copy()
        moved.positions[1, 0] += jump
        text += "* GEOMETRY OPTIMIZATION CYCLE 2 *\n"
        text += _evaluation(moved[[1, 2, 0]], energy + 0.5, gradient=True, **settings)
        if exhausted:
            text += (
                "The optimization has not yet converged\n"
                "The optimization did not converge but reached the maximum number of "
                "optimization cycles.\n"
            )
        else:
            text += (
                "*** THE OPTIMIZATION HAS CONVERGED ***\n"
                "*** FINAL ENERGY EVALUATION AT THE STATIONARY POINT ***\n"
                "*** (AFTER 2 CYCLES) ***\n"
            )
            moved.positions[1, 0] += 0.01
            text += _evaluation(moved[[1, 2, 0]], energy, gradient=False, **settings)
            text += "*** OPTIMIZATION RUN DONE ***\n"
    else:
        gradient = "EnGrad" in rendered
        text += (
            "* Energy+Gradient Calculation *\n" if gradient else "* Single Point Calculation *\n"
        )
        text += _evaluation(atoms[[1, 2, 0]], energy, gradient=gradient, **settings)
    return text + "****ORCA TERMINATED NORMALLY****\n"


class Jobs:
    """Replace only native computations. Keep the real scheduler's result and retry sink."""

    def __init__(self):
        self.calls = []
        self.interrupt = None
        self.exhaust = False
        self.jump = 0.05

    def __call__(self, engine, inputs, ctx, *, sink=None):
        i = ctx.step_cfg.step
        while True:
            if self.interrupt == i:
                raise RuntimeError("interrupted before submission")
            for inp, out, sid in inputs.files:
                self.calls.append((i, sid))
                text = _native(ctx, inp.read_text(), sid, exhausted=self.exhaust, jump=self.jump)
                self.exhaust = False
                out.write_text(text)
            follow = api.sweep(inputs, sink) if sink is not None else ()
            if not follow:
                return JobBatch(jobs={})
            inputs = StepInputs(follow)


@pytest.fixture
def jobs(monkeypatch):
    submit = Jobs()
    monkeypatch.setattr(_BATCH, submit)
    return submit


def test_composed_ids_survive_optimization_selection_and_reordered_derivatives(
    tmp_path, jobs, monkeypatch
):
    cfg = _case(tmp_path)
    received = {}
    prepare = OrcaEngine.prepare

    def inspect(self, ctx):
        for seed in ctx.prev_state.structures:
            received[ctx.step_cfg.step, seed.id] = tuple(seed.atoms.arrays["atom_id"])
        return prepare(self, ctx)

    monkeypatch.setattr(OrcaEngine, "prepare", inspect)
    run = scientific.run(cfg)
    assert jobs.calls == [(1, "0"), (1, "1"), (1, "2"), (2, "2"), (2, "1"), (3, "2")]
    assert [s.kind for s in run.steps] == ["opt", "engrad", "sp"]
    opt, gradient, sp = run.steps
    a, b, c = opt.selected[0], gradient.selected[0], sp.selected[0]
    assert a.atom_ids == ("L-2", "R-2", "O-2") == received[2, "2"]
    assert a.source_rows == (1, 2, 0)
    assert a.positions_angstrom[0][0] == 1.03
    assert a.forces_ev_per_a is None
    assert b.atom_ids == ("R-2", "O-2", "L-2") == received[3, "2"]
    assert b.source_rows == (2, 0, 1)
    assert b.forces_ev_per_a is not None
    assert b.forces_ev_per_a[2][0] == pytest.approx(-3 * HARTREE_PER_BOHR_TO_EV_PER_A)
    assert c.source_rows == (0, 1, 2)
    assert c.atom_ids == run.frames[2].atom_ids
    assert c.forces_ev_per_a is None and c.positions_angstrom[1][0] == 1.03
    assert c.positions_angstrom != run.frames[2].positions_angstrom
    assert len({a.evaluation_id, b.evaluation_id, c.evaluation_id}) == 3
    assert run.evaluations == sp.evaluations and run.selected == (c,)
    assert run.as_state().structures[0].forces_ev_per_a is None
    manifest = json.loads((cfg.output_dir / "scientific.json").read_text())
    assert manifest["steps"][2]["parents"] == [b.evaluation_id]
    assert manifest["steps"][1]["parents"] == [r.evaluation_id for r in opt.selected]

    monkeypatch.setattr(_BATCH, forbid_run_batch)
    moved = tmp_path.parent / (tmp_path.name + "_moved")
    tmp_path.rename(moved)
    cfg = load_config(moved / "input.yaml")
    assert scientific.load(cfg).steps == run.steps
    assert scientific.run(cfg).cache_hit


def test_one_optimization_does_not_reuse_a_cycle_force(tmp_path, jobs):
    cfg = _case(tmp_path, ("Opt",), 1)
    value = scientific.run(cfg)
    (result,) = value.evaluations
    assert result.forces_ev_per_a is None
    (out,) = value.as_state().structures
    assert out.atoms.arrays["atom_id"].tolist() == ["L-0", "R-0", "O-0"]
    assert out.atoms.arrays["origin_group"].tolist() == ["left", "right", "core"]
    assert out.forces_ev_per_a is None
    assert scientific.load(cfg).selected == (result,)


def test_resume_rechecks_prefix_and_submits_only_missing_work(tmp_path, jobs):
    cfg = _case(tmp_path)
    jobs.interrupt = 2
    with pytest.raises(RuntimeError, match="interrupted"):
        scientific.run(cfg)
    with pytest.raises(ValueError, match="no verified"):
        scientific.load(cfg)
    journal = json.loads((cfg.output_dir / "scientific.json").read_text())
    assert journal["status"] == "prepared"
    assert journal["steps"][0]["evaluations"][2]["atom_ids"] == ["L-2", "R-2", "O-2"]
    assert journal["steps"][1]["evaluations"] is None
    jobs.interrupt = None
    completed = scientific.run(cfg)
    assert [s.cache_hit for s in completed.steps] == [True, False, False]
    assert jobs.calls == [(1, "0"), (1, "1"), (1, "2"), (2, "2"), (2, "1"), (3, "2")]
    assert scientific.load(cfg).steps == completed.steps


def test_ambiguous_motion_blocks_next_step(tmp_path, jobs):
    cfg = _case(tmp_path, ("Opt", "SP"), 1)
    jobs.jump = 0.475
    with pytest.raises(ValueError, match="motion"):
        scientific.run(cfg)
    assert jobs.calls == [(1, "0")]
    assert not cfg.step_dir(cfg.steps[1]).exists()


def test_regrouping_a_retried_optimization_tracks_each_segment(tmp_path, jobs):
    cfg = _case(tmp_path, ("Opt", "EnGrad"), 1)
    jobs.exhaust = True
    run = scientific.run(cfg)
    assert jobs.calls == [(1, "0"), (1, "0"), (2, "0")]
    assert run.steps[0].selected[0].atom_ids == ("R-0", "O-0", "L-0")
    assert run.selected[0].atom_ids == run.frames[0].atom_ids
    assert scientific.load(cfg).steps == run.steps
    attempt = cfg.step_dir(cfg.steps[0]) / "0/attempt1/step1_0_inp.xyz"
    attempt.write_text(attempt.read_text() + "\n")
    with pytest.raises(ValueError, match="restart input"):
        scientific.load(cfg)


def test_invalid_later_template_cannot_spend_earlier_work(tmp_path, jobs):
    cfg = _case(tmp_path, ("Opt", "EnGrad", "Freq"))
    with pytest.raises(ValueError, match="EnGrad"):
        scientific.run(cfg)
    assert jobs.calls == []
    assert not (cfg.output_dir / "scientific.json").exists()


def test_changed_selection_or_later_method_cannot_reuse_wrong_parent(tmp_path, jobs):
    cfg = _case(tmp_path)
    scientific.run(cfg)
    jobs.calls.clear()
    changed = cfg.steps[0].model_copy(update={"sample": MinSample(method="min", count=1)})
    with pytest.raises(ValueError, match="input selection changed"):
        scientific.run(cfg.model_copy(update={"steps": [changed, *cfg.steps[1:]]}))
    (cfg.template_dir / "step3.inp").write_text("! B3LYP def2-SVP SP\n")
    with pytest.raises(ValueError, match="settings changed"):
        scientific.load(cfg)
    assert jobs.calls == []


def test_modified_intermediate_evidence_is_never_silently_reassigned(tmp_path, jobs):
    cfg = _case(tmp_path)
    scientific.run(cfg)
    jobs.calls.clear()
    path = cfg.output_dir / "scientific.json"
    saved = json.loads(path.read_text())
    saved["steps"][1]["evaluations"][0]["atom_ids"].reverse()
    path.write_text(json.dumps(saved))
    with pytest.raises(ValueError, match="record changed"):
        scientific.run(cfg)
    saved["steps"][0]["evaluations"] = None
    path.write_text(json.dumps(saved))
    with pytest.raises(ValidationError, match="step sequence"):
        scientific.load(cfg)
    saved["steps"][0]["evaluations"] = []
    saved["steps"][2]["evaluations"] = None
    path.write_text(json.dumps(saved))
    with pytest.raises(ValidationError, match="step evidence"):
        scientific.load(cfg)
    assert jobs.calls == []


def test_repeated_optimizations_and_state_changes_keep_original_identity(tmp_path, jobs):
    cfg = _case(tmp_path, ("Opt", "Opt", "SP", "EnGrad"), 1)
    cfg.input.write_text(
        cfg.input.read_text().replace("Properties=", "charge=0 multiplicity=1 Properties=")
    )
    ion = cfg.steps[2].model_copy(update={"charge": 1, "multiplicity": 2})
    cfg = cfg.model_copy(update={"steps": [*cfg.steps[:2], ion, cfg.steps[3]]})
    result = scientific.run(cfg)
    assert [(s.charge, s.multiplicity) for s in result.steps] == [(0, 1), (0, 1), (1, 2), (0, 1)]
    assert [s.selected[0].source_rows for s in result.steps] == [
        (1, 2, 0),
        (2, 0, 1),
        (0, 1, 2),
        (1, 2, 0),
    ]
    assert result.frames[0].charge == 0
    assert result.steps[2].evaluations[0].forces_ev_per_a is None
    assert result.selected[0].forces_ev_per_a is not None
    assert scientific.load(cfg).steps == result.steps


def test_legacy_force_adapter_retains_its_own_contract(tmp_path, jobs, monkeypatch):
    from chemrefine.scientific import workflow
    from chemrefine.state import PipelineState
    from chemrefine.step import build_context

    cfg = _case(tmp_path, ("EnGrad",), 1)
    engine = OrcaEngine()
    ctx = build_context(cfg, cfg.steps[0], PipelineState(), engine)
    expected = engine.force_input_renderer(ctx)
    assert "* xyzfile" in expected(tmp_path / "x.xyz")

    # A force-only provider implements the original protocol without the new route.
    class ForceOnly:
        name = engine.name
        label = engine.label
        template_starter = engine.template_starter
        template_suffix = engine.template_suffix
        prepare = engine.prepare
        submit = engine.submit
        parse = engine.parse
        artifact_paths = engine.artifact_paths
        force_input_renderer = engine.force_input_renderer
        verify_force_rows = engine.verify_force_rows

    with monkeypatch.context() as patch:
        patch.setattr(workflow, "get_engine", lambda _: ForceOnly())
        explicit = cfg.steps[0].model_copy(update={"operation": "sp"})
        result = scientific.run(cfg.model_copy(update={"steps": [explicit]}))
        assert result.steps[0].kind == "engrad"
    (cfg.template_dir / "step1.inp").write_text("! HF STO-3G Opt\n")
    with pytest.raises(ValueError, match="EnGrad"):
        engine.force_input_renderer(replace(ctx, operation="opt_sp"))
    with pytest.raises(ValueError, match="settings changed"):
        scientific.load(cfg)


def test_pending_optimization_restarts_from_original_after_interruption(tmp_path, jobs):
    cfg = _case(tmp_path, ("Opt", "SP"), 1)
    jobs.interrupt = 1
    with pytest.raises(RuntimeError, match="interrupted"):
        scientific.run(cfg)
    jobs.interrupt = None
    run = scientific.run(cfg)
    assert len(run.steps) == 2
    assert run.selected[0].source_rows == (2, 0, 1)
    assert jobs.calls == [(1, "0"), (2, "0")]


def test_reject_invalid_restart_permutation(tmp_path, jobs, monkeypatch):
    from chemrefine.engines.orca.output import identity

    cfg = _case(tmp_path, ("Opt", "SP"), 1)
    jobs.exhaust = True
    monkeypatch.setattr(
        identity, "verify_restart", lambda rendered, text, atoms, **kw: (atoms, (1, 1, 0))
    )
    with pytest.raises(ValueError, match="correspondence at optimization restart"):
        scientific.run(cfg)
    assert jobs.calls == [(1, "0")]


def test_mid_run_template_edit_does_not_launch_changed_step(tmp_path, jobs, monkeypatch):
    cfg = _case(tmp_path, ("Opt", "SP"), 1)

    def edit(*args, **kwargs):
        batch = jobs(*args, **kwargs)
        (cfg.template_dir / "step2.inp").write_text("! HF def2-SVP SP\n")
        return batch

    monkeypatch.setattr(_BATCH, edit)
    with pytest.raises(ValueError, match="settings changed during execution"):
        scientific.run(cfg)
    assert jobs.calls == [(1, "0")]


def test_middle_output_tamper_blocks_resume_before_new_work(tmp_path, jobs):
    cfg = _case(tmp_path, ("Opt", "EnGrad", "SP"), 1)
    jobs.interrupt = 3
    with pytest.raises(RuntimeError, match="interrupted"):
        scientific.run(cfg)
    jobs.interrupt = None
    out = cfg.step_dir(cfg.steps[1]) / "0/step2_0.out"
    out.write_text(out.read_text() + "\n")
    jobs.calls.clear()
    with pytest.raises(ValueError, match="disagree"):
        scientific.run(cfg)
    assert jobs.calls == []


@pytest.mark.integration
@pytest.mark.parametrize("limit", [False, True])
def test_live_optimization_and_force_handoff(tmp_path, monkeypatch, limit):
    from test_e2e_live import _real_orca

    binary = _real_orca()
    if binary is None:
        pytest.skip("Requires the ORCA quantum chemistry package")
    cfg = _case(tmp_path, ("Opt", "EnGrad", "SP"), 1)
    cfg = cfg.model_copy(update={"executables": {"orca": str(Path(binary).resolve())}})
    if limit:
        (cfg.template_dir / "step1.inp").write_text("! HF STO-3G Opt\n%geom MaxIter 3 end\n")
    run = scientific.run(cfg)
    opt, forces, sp = [s.evaluations[0] for s in run.steps]
    assert opt.positions_angstrom != run.frames[0].positions_angstrom
    assert opt.positions_angstrom == forces.positions_angstrom == sp.positions_angstrom
    assert opt.atom_ids == forces.atom_ids == sp.atom_ids == run.frames[0].atom_ids
    assert forces.forces_ev_per_a is not None and sp.forces_ev_per_a is None
    assert forces.energy_hartree == pytest.approx(opt.energy_hartree, abs=1e-6)
    if limit:
        assert (cfg.step_dir(cfg.steps[0]) / "0/attempt1/step1_0.out").is_file()
    monkeypatch.setattr(_BATCH, forbid_run_batch)
    assert scientific.load(cfg).steps == scientific.run(cfg).steps == run.steps


def test_ambiguous_optimization_attempt_stops_before_retry(tmp_path, jobs):
    cfg = _case(tmp_path, ("Opt", "EnGrad"), 1)
    jobs.exhaust = True
    jobs.jump = 0.475
    with pytest.raises(ValueError, match="motion"):
        scientific.run(cfg)
    assert jobs.calls == [(1, "0")]


def test_retry_preparation_retains_metadata_on_resume(tmp_path, jobs, monkeypatch):
    cfg = _case(tmp_path, ("Opt", "EnGrad"), 1)
    jobs.interrupt = 1
    with pytest.raises(RuntimeError, match="interrupted"):
        scientific.run(cfg)
    jobs.interrupt = None
    jobs.exhaust = True
    prepare = OrcaEngine.prepare
    seen = []

    def inspect(self, ctx):
        for seed in ctx.prev_state.structures:
            seen.append(tuple(seed.atoms.arrays["atom_id"]))
        return prepare(self, ctx)

    monkeypatch.setattr(OrcaEngine, "prepare", inspect)
    result = scientific.run(cfg)
    assert ("L-0", "R-0", "O-0") in seen
    assert result.selected[0].source_rows == (0, 1, 2)
    assert scientific.load(cfg).steps == result.steps


def test_contradictory_last_geometry_cannot_seed_a_retry(tmp_path, jobs, monkeypatch):
    from chemrefine.engines.orca.output import identity

    cfg = _case(tmp_path, ("Opt",), 1)
    jobs.exhaust = True
    monkeypatch.setattr(
        identity, "verify_restart", lambda rendered, text, atoms, **kwargs: (atoms, (0, 1, 2))
    )
    with pytest.raises(ValueError, match="retry geometry"):
        scientific.run(cfg)
    assert jobs.calls == [(1, "0")]


def test_charge_change_keeps_smiles_annotations_as_source_only(tmp_path, jobs):
    cfg = _case(tmp_path, ("SP", "SP"), 1)
    path = tmp_path / "smiles.csv"
    path.write_text("smiles,charge,multiplicity\nO,0,1\n")
    ion = cfg.steps[1].model_copy(update={"charge": 1, "multiplicity": 2})
    cfg = cfg.model_copy(update={"input": path, "steps": [cfg.steps[0], ion]})
    run = scientific.run(cfg)
    assert run.charge == 1
    arrays = run.as_state().structures[0].atoms.arrays
    assert "formal_charge" not in arrays
    assert sum(arrays["source_formal_charge"]) == 0
    assert set(arrays["atom_id"]) == set(run.frames[0].atom_ids)


def test_first_failed_step_cannot_change_source_labels(tmp_path, jobs, monkeypatch):
    cfg = _case(tmp_path, ("Opt", "SP"), 1)

    def edit(*args, **kwargs):
        result = jobs(*args, **kwargs)
        cfg.input.write_text(cfg.input.read_text().replace("L-0", "reassigned"))
        return result

    monkeypatch.setattr(_BATCH, edit)
    with pytest.raises(ValueError, match="source changed"):
        scientific.run(cfg)
    assert jobs.calls == [(1, "0")]
