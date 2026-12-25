"""Trace all conformers, signed displacements and filtered descendants using native jobs."""

from __future__ import annotations

import json
import shutil
from dataclasses import replace
from pathlib import Path

import numpy as np
import pytest
from replay import ReplaySubmitter, extract_case, forbid_run_batch, recording
from test_scientific_assembly import _assembly_binary

from chemrefine import cache, nms, pipeline, scientific, step
from chemrefine.config import MinSample, load_config
from chemrefine.engines.orca.engine import OrcaEngine
from chemrefine.engines.orca.inspect import sampling_kind
from chemrefine.engines.orca.output import parse_output
from chemrefine.state import PipelineState, Structure

_BATCH = "chemrefine.engines._execution.run_batch"
_LABELS = ("001", "carbonyl", "hydroxyl", "H-c", "H-o")
_INPUT = (4, 3, 2, 1, 0)
_SELECTED = (0, 2, 1, 4, 3)
_REJECTED = (2, 3, 0, 1, 4)


def _label(path, order):
    atoms = path.read_text().splitlines()[2:]
    path.write_text(
        "5\nProperties=species:S:1:pos:R:3:atom_id:S:1:atom_map:I:1\n"
        + "".join(f"{atoms[i]} {_LABELS[i]} {i + 1}\n" for i in order)
    )


@pytest.fixture
def case(tmp_path, monkeypatch):
    archive = extract_case(recording("conformers"), tmp_path / "project")
    cfg = load_config(archive.config_path)
    _label(cfg.input, _INPUT)
    submit = ReplaySubmitter(archive)
    monkeypatch.setattr(_BATCH, submit)
    return cfg, submit


def _edit_ensemble(monkeypatch, submit, edit):
    """Preserve the archive hash checks, then simulate a different native row order."""
    satisfy = submit._satisfy

    def modified(batch):
        satisfy(batch)
        for _, out, _ in batch.files:
            if out.stem == "step1_0":
                edit(out.with_suffix(".finalensemble.xyz"))

    monkeypatch.setattr(submit, "_satisfy", modified)


def _ordered(order):
    return tuple(_LABELS[i] for i in order)


def test_independent_reorders_and_filtering_survive_both_rounds(case, tmp_path, monkeypatch):
    cfg, submit = case

    def edit(sidecar):
        lines = sidecar.read_text().splitlines(keepends=True)
        for offset, order in [(2, _SELECTED), (9, _REJECTED)]:
            lines[offset : offset + 5] = [lines[offset + i] for i in order]
        sidecar.write_text("".join(lines))

    _edit_ensemble(monkeypatch, submit, edit)
    prepared = {}
    prepare = OrcaEngine.prepare

    def observe(engine, ctx):
        for seed in ctx.prev_state.structures:
            prepared[ctx.step_cfg.step, seed.id] = tuple(seed.atoms.arrays["atom_id"])
        return prepare(engine, ctx)

    monkeypatch.setattr(OrcaEngine, "prepare", observe)
    run = scientific.run(cfg)
    submit.assert_replayed()
    assert not run.cache_hit
    assert prepared == {
        (1, "0"): _ordered(_INPUT),
        (2, "0-0"): _ordered(_SELECTED),
        (2, "0-0_m9_pos"): _LABELS,
        (2, "0-0_m9_neg"): _LABELS,
        (3, "0-0_m9_pos"): _LABELS,
        (3, "0-0_m9_neg"): _LABELS,
    }
    goat, kick, ionise = run.steps
    assert [s.kind for s in run.steps] == ["goat", "frequencies", "sp"]
    assert [r.atom_ids for r in goat.evaluations] == [_ordered(_SELECTED), _ordered(_REJECTED)]
    assert [r.sampling.conformer_index for r in goat.evaluations] == [0, 1]
    assert goat.selected == goat.evaluations[:1]
    assert len(ionise.evaluations) == len(kick.selected) == len(kick.evaluations) == 2
    assert len(run.selected) == 1
    assert len({r.evaluation_id for stage in run.steps for r in stage.evaluations}) == 6
    for stage in run.steps:
        for result in stage.evaluations:
            assert (
                tuple(run.frames[0].atom_ids[i] for i in result.source_rows if i is not None)
                == result.atom_ids
            )
            assert result.inventory.root_id == "0"
            assert result.inventory.additions == ()
            assert result.inventory.parent_id == ("0" if stage is goat else "0-0")
    (parent,) = parse_output(cfg.step_dir(cfg.steps[1]) / "0-0/step2_0-0.out", "opt_sp")
    assert parent.normal_modes is not None
    for value, sign, scale in zip(kick.selected, ["pos", "neg"], [0.3, -0.3], strict=True):
        assert value.atom_ids == _LABELS
        assert value.sampling.input_id == "0-0"
        assert value.sampling.imaginary_freqs == ()
        displacement = value.sampling.displacement
        assert displacement.atom_ids == _LABELS
        assert (displacement.mode_index, displacement.direction) == (9, sign)
        np.testing.assert_array_equal(
            displacement.positions_angstrom, parent.positions + scale * parent.normal_modes[:, :, 9]
        )
    (final,) = run.as_state().structures
    assert final.parent_id == "0-0" and final.id == run.selected[0].structure_id
    assert tuple(final.atoms.arrays["atom_id"]) == _LABELS
    assert final.atoms.arrays["atom_map"].tolist() == [1, 2, 3, 4, 5]
    assert final.frequencies is None and final.resolved_from is None
    manifest = json.loads((cfg.output_dir / "scientific.json").read_text())
    assert manifest["version"] == "chemrefine.scientific/4"
    assert manifest["steps"][1]["parents"] == [goat.selected[0].evaluation_id]
    monkeypatch.setattr(_BATCH, forbid_run_batch)
    moved = tmp_path / "moved"
    cfg.output_dir.parent.rename(moved)
    relocated = load_config(moved / "input.yaml")
    before = {p: p.stat().st_mtime_ns for p in moved.rglob("*")}
    assert scientific.load(relocated).steps == run.steps
    assert before == {p: p.stat().st_mtime_ns for p in moved.rglob("*")}
    assert scientific.run(relocated).steps == run.steps


def test_one_native_conformer_retains_id_and_status(case, monkeypatch):
    cfg, submit = case

    def edit(sidecar):
        sidecar.write_text("".join(sidecar.read_text().splitlines(keepends=True)[:7]))
        out = sidecar.with_name("step1_0.out")
        out.write_text(
            "".join(
                line
                for line in out.read_text().splitlines(keepends=True)
                if "1     7.091" not in line
            )
        )

    _edit_ensemble(monkeypatch, submit, edit)
    cfg = cfg.model_copy(update={"steps": cfg.steps[:1]})
    run = scientific.run(cfg)
    (single,) = run.as_state().structures
    assert single.id == "0" and single.parent_id is None and single.converged is None
    assert tuple(single.atoms.arrays["atom_id"]) == _LABELS
    assert single.terminated_normally is True
    assert scientific.load(cfg).steps == run.steps


def test_interrupt_before_displacements_and_resume_verified_prefix(case, monkeypatch):
    cfg, submit = case
    original = OrcaEngine.prepare

    def stop(engine, ctx):
        if ctx.step_cfg.nms:
            raise RuntimeError("stop before kick")
        return original(engine, ctx)

    with monkeypatch.context() as patch:
        patch.setattr(OrcaEngine, "prepare", stop)
        with pytest.raises(RuntimeError, match="before kick"):
            scientific.run(cfg)
    with pytest.raises(ValueError, match="no verified results"):
        scientific.load(cfg)
    run = scientific.run(cfg)
    submit.assert_replayed()
    assert [s.cache_hit for s in run.steps] == [True, False, False]
    assert scientific.load(cfg).steps == run.steps


def test_transient_mode_corruption_blocks_child_preparation(case, monkeypatch):
    cfg, submit = case
    original = OrcaEngine.parse_one

    def corrupt(engine, output_path, structure_id, ctx):
        values = original(engine, output_path, structure_id, ctx)
        if ctx.step_cfg.nms:
            (value,) = values
            modes = value.normal_modes.copy()
            modes[[1, 2]] = modes[[2, 1]]
            return [replace(value, normal_modes=modes)]
        return values

    monkeypatch.setattr(OrcaEngine, "parse_one", corrupt)
    with pytest.raises(ValueError, match="native evidence"):
        scientific.run(cfg)
    assert submit.submissions() == ["0", "0-0"]
    assert not (cfg.step_dir(cfg.steps[1]) / "0-0/attempt1").exists()
    assert not cfg.step_dir(cfg.steps[2]).exists()


@pytest.mark.parametrize(
    "where", ["ensemble", "attempt", "child-input", "child-xyz", "parent", "seed"]
)
def test_modified_sampling_evidence_never_dispatches_or_loads(case, monkeypatch, where):
    cfg, _ = case
    scientific.run(cfg)
    monkeypatch.setattr(_BATCH, forbid_run_batch)
    home = cfg.step_dir(cfg.steps[1]) / "0-0"
    path = home / "attempt1/0-0_m9_neg"
    if where == "attempt":
        (home / "attempt1").rename(home / "other")
    elif where == "seed":
        opts = cfg.steps[1].options | {"seed": 12}
        changed = cfg.steps[1].model_copy(update={"options": opts})
        cfg = cfg.model_copy(update={"steps": [cfg.steps[0], changed, cfg.steps[2]]})
    else:
        file = {
            "ensemble": cfg.step_dir(cfg.steps[0]) / "0/step1_0.finalensemble.xyz",
            "child-input": path / "step2_0-0_m9_neg.inp",
            "child-xyz": path / "step2_0-0_m9_neg_inp.xyz",
            "parent": home / "step2_0-0.out",
        }[where]
        file.write_bytes(file.read_bytes() + b"\n")
    for action in [scientific.load, scientific.run]:
        with pytest.raises(
            ValueError, match=r"changed|disagree|Missing displacement|extra sidecar"
        ):
            action(cfg)


@pytest.mark.parametrize(
    "index,key,data",
    [
        (0, "energy_hartree", -22.0),
        (0, "id", "0-2"),
        (0, "parent_id", None),
        (1, "resolved_from", "0-0_m9_pos"),
        (1, "frequencies", {"6": 0.01}),
        (1, "imaginary_freqs", {"9": -9.0}),
        (1, "gibbs_hartree", -1.0),
        (1, "enthalpy_hartree", -1.0),
        (1, "energy_zpe_hartree", -1.0),
        (1, "converged", False),
        (1, "terminated_normally", False),
    ],
)
def test_cache_tampering_including_filtered_sibling(case, monkeypatch, index, key, data):
    cfg, _ = case
    scientific.run(cfg)
    monkeypatch.setattr(_BATCH, forbid_run_batch)
    path = cfg.step_dir(cfg.steps[index]) / "_cache/step.json"
    payload = json.loads(path.read_bytes())
    payload["structures"][-1][key] = data
    path.write_text(json.dumps(payload))
    with pytest.raises(ValueError, match="native evidence"):
        scientific.load(cfg)


@pytest.mark.parametrize(
    "bad",
    [
        "! GOAT",
        "! GOAT-REACT XTB",
        "! GOAT XTB Opt",
        "! GOAT XTB PAL2\n%pal nprocs 2 end",
        "! GOAT XTB\n%goat readensemble yes end",
        "! GOAT XTB\n* xyzfile 0 1 other.xyz",
        "! HF STO-3G Freq\n%geom InHess read end",
        "! Freq XTB",
        "! Opt Freq XTB1",
        "! Opt NumFreq XTB2",
        "! HF Freq EnGrad",
        "! HF Freq IRC",
    ],
)
def test_sampling_profiles_preflight(bad):
    with pytest.raises(ValueError):
        sampling_kind(bad)


def test_nms_requires_verified_frequency_reader_before_goat(case, monkeypatch):
    cfg, submit = case
    original = OrcaEngine.scientific_route

    def wrong(engine, ctx):
        return replace(original(engine, ctx), vibrations=None)

    monkeypatch.setattr(OrcaEngine, "scientific_route", wrong)
    with pytest.raises(ValueError, match="verified normal-mode"):
        scientific.run(cfg)
    assert not submit.calls


def test_random_children_support_thermal_selection_and_refiltering(case, monkeypatch):
    cfg, _ = case
    selection = MinSample(method="min", count=1, energy_type="gibbs")
    kick = cfg.steps[1].model_copy(update={"sample": selection})
    cfg = cfg.model_copy(update={"steps": [cfg.steps[0], kick]})
    run = scientific.run(cfg)
    (selected,) = run.as_state().structures
    saved = cache.load(cfg.step_dir(kick)).results.structures
    best = min(saved, key=lambda s: s.gibbs_hartree)
    assert selected.id == best.id and selected.gibbs_hartree == best.gibbs_hartree
    assert selected.frequencies == best.frequencies and selected.imaginary_freqs == {}
    assert selected.energy_zpe_hartree == best.energy_zpe_hartree
    assert selected.enthalpy_hartree == best.enthalpy_hartree
    monkeypatch.setattr(_BATCH, forbid_run_batch)
    assert (
        scientific.load(
            cfg.model_copy(
                update={"steps": [cfg.steps[0], kick.model_copy(update={"sample": None})]}
            )
        ).selected
        == run.evaluations
    )


def test_unresolved_displacement_cannot_supply_a_result(case):
    cfg, _ = case
    parent = Structure(
        "0", scientific.read_frames(cfg.input)[0].as_atoms(), imaginary_freqs={7: -100.0}
    )
    ctx = step.build_context(cfg, cfg.steps[1], PipelineState((parent,)), OrcaEngine())
    with pytest.raises(ValueError, match="No verified displacement"):
        nms.verified_survivors(parent, [parent], ctx, nms.NmsOptions(target="minimum"))


def test_plain_pipeline_keeps_existing_jobs_and_cache(case):
    cfg, submit = case
    # Ordinary XYZ inputs and the unmodified default pipeline.
    shutil.copyfile(Path(__file__).parent / "data/e2e/cases/conformers/formic_acid.xyz", cfg.input)
    pipeline.run(cfg)
    submit.assert_replayed()
    assert not (cfg.output_dir / "scientific.json").exists()
    for spec in cfg.steps:
        directory = cfg.step_dir(spec)
        old = cache.load(submit.case.captured / directory.name)
        current = cache.load(directory)
        assert current.parent_ids == old.parent_ids
        assert current.fingerprint == old.fingerprint
        assert [cache.structure_digest(s) for s in current.results.structures] == [
            cache.structure_digest(s) for s in old.results.structures
        ]
        assert all("atom_id" not in s.atoms.arrays for s in current.results.structures)


@pytest.mark.integration
def test_live_goat_nms_sp_with_labels(tmp_path):
    binary = _assembly_binary()
    project = tmp_path / "project"
    shutil.copytree(Path(__file__).parent / "data/e2e/cases/conformers", project)
    cfg = load_config(project / "input.yaml").model_copy(
        update={"dispatch": "local", "executables": {"orca": binary}}
    )
    _label(cfg.input, range(5))
    run = scientific.run(cfg)
    goat, kick, ionise = run.steps
    assert len(goat.evaluations) >= 1 and len(goat.selected) == 1
    assert len(kick.selected) == len(ionise.evaluations) == 2
    assert {r.sampling.displacement.direction for r in kick.selected} == {"pos", "neg"}
    for stage in run.steps:
        for result in stage.evaluations:
            assert set(result.atom_ids) == set(_LABELS)
            assert tuple(_LABELS[i] for i in result.source_rows if i is not None) == result.atom_ids
    assert scientific.load(cfg).steps == run.steps


@pytest.mark.integration
def test_live_frequency_only_multiple_modes_to_fresh_gradients(tmp_path):
    """Every selected mode of a fixed-geometry calculation produces both signs."""
    from test_e2e_live import _real_orca
    from test_scientific_multistep import _case

    binary = _real_orca()
    if binary is None:
        pytest.skip("Requires the ORCA quantum chemistry package")
    cfg = _case(tmp_path, ("Freq", "EnGrad"), count=1)
    # Only the actual geometry directive changes when the children are rendered.
    (cfg.template_dir / "step1.inp").write_text(
        "! HF STO-3G Freq\n# Original input 0/step1_0_inp.xyz\n"
    )
    first = cfg.steps[0].model_copy(
        update={
            "nms": True,
            "options": {
                "target": "random",
                "seed": 7,
                "num_random_displacements": 2,
                "displacement_value": 0.05,
            },
            "sample": MinSample(method="min", count=1),
        }
    )
    cfg = cfg.model_copy(
        update={"steps": [first, cfg.steps[1]], "executables": {"orca": str(binary)}}
    )
    result = scientific.run(cfg)
    samples, gradient = result.steps
    assert len(samples.evaluations) == 4
    modes = [r.sampling.displacement for r in samples.evaluations]
    assert len({d.mode_index for d in modes}) == 2
    assert [d.direction for d in modes] == ["pos", "neg"] * 2
    assert all(d.atom_ids == result.frames[0].atom_ids for d in modes)
    (force,) = gradient.evaluations
    assert force.atom_ids == samples.selected[0].atom_ids == result.frames[0].atom_ids
    assert force.forces_ev_per_a is not None
    assert scientific.load(cfg).steps == result.steps


@pytest.mark.integration
def test_live_solvent_atom_ids_follow_both_displacements(tmp_path):
    """The new solvent atoms receive IDs once, at insertion, and keep them during NMS."""
    from chemrefine.config import StepConfig

    binary = _assembly_binary()
    project = tmp_path / "cluster"
    shutil.copytree(Path(__file__).parent / "data/e2e/cases/host_guest", project)
    cfg = load_config(project / "input.yaml")
    assert cfg.input is not None
    (cfg.template_dir / "water.xyz").write_text(cfg.input.read_text())
    cfg.input.write_text("1\nProperties=species:S:1:pos:R:3:atom_id:S:1\nCl 0 0 0 X\n")
    (cfg.template_dir / "step1.inp").write_text(
        '! XTB ALPB(WATER)\n%solvator nsolv 1 solventfile "water.xyz" end\n'
    )
    (cfg.template_dir / "step2.inp").write_text("! HF STO-3G Freq\n")
    steps = [
        StepConfig(step=1, engine="orca"),
        StepConfig(
            step=2,
            engine="orca",
            nms=True,
            options={
                "target": "random",
                "seed": 7,
                "num_random_displacements": 1,
                "displacement_value": 0.05,
            },
        ),
    ]
    cfg = cfg.model_copy(
        update={"steps": steps, "charge": -1, "dispatch": "local", "executables": {"orca": binary}}
    )
    run = scientific.run(cfg)
    (cluster,) = run.steps[0].selected
    assert len(set(cluster.atom_ids)) == 4 and cluster.atom_ids[0] == "X"
    assert len(run.selected) == 2
    for sampled in run.selected:
        assert sampled.atom_ids == sampled.sampling.displacement.atom_ids == cluster.atom_ids
        assert sampled.source_rows == (0, None, None, None)
        assert sampled.inventory.additions == cluster.inventory.additions
    assert scientific.load(cfg).steps == run.steps


@pytest.mark.parametrize("defect", ["duplicate", "element", "out-of-range"])
def test_faulty_frequency_reader_cannot_transfer_atom_ids(case, monkeypatch, defect):
    """Even a repeated source row of the same element must stop before displacement."""
    from chemrefine.engines.orca.output import vibrations

    cfg, submit = case
    read = vibrations.verify_vibrations

    def incorrect(**kwargs):
        value, rows = read(**kwargs)
        assert value.symbols == ("C", "O", "O", "H", "H")
        broken = list(rows)
        if defect == "duplicate":
            broken[1] = broken[2]
        elif defect == "element":
            broken[0], broken[1] = broken[1], broken[0]
        else:
            broken[0] = len(rows)
        return value, tuple(broken)

    monkeypatch.setattr(vibrations, "verify_vibrations", incorrect)
    with pytest.raises(ValueError, match="atom correspondence for sample"):
        scientific.run(cfg)
    assert submit.submissions() == ["0", "0-0"]
