"""Portable results from real caches, parsers and journals, without external jobs."""

from __future__ import annotations

import json
from dataclasses import replace
from pathlib import Path
from unittest.mock import Mock

import pytest
from fake_engine import leave_runlog
from replay import ReplaySubmitter, extract_case, recording
from test_engines_qiskit_experiment import _options
from test_scientific_assembly import host as host
from test_scientific_paths import _labels, _run
from test_scientific_workflow import _WATERS
from test_scientific_workflow import case as case

from chemrefine import (
    cache,
    execution,
    execution_history,
    ids,
    inspection,
    io,
    pipeline,
    scientific,
    slurm,
)
from chemrefine.catalog import Catalog
from chemrefine.catalog_capture import capture
from chemrefine.catalog_models import ResultManifest
from chemrefine.config import Config, StepConfig, load_config
from chemrefine.engines import api
from chemrefine.errors import ConfigError
from chemrefine.state import JobBatch

_BATCH = "chemrefine.engines._execution.run_batch"


def _tree(folder):
    return {
        f.relative_to(folder): (f.stat().st_mtime_ns, f.read_bytes())
        for f in folder.rglob("*")
        if f.is_file()
    }


def _offline(monkeypatch):
    guard = Mock(
        side_effect=AssertionError("Capture must never acquire a lock, write, submit or provision")
    )
    for module, attr in (
        (io, "tree_write"),
        (pipeline, "run_lock"),
        (pipeline, "bootstrap"),
        (pipeline, "preflight_backends"),
        (slurm, "submit"),
        (slurm, "poll_jobs"),
        (scientific, "run"),
    ):
        monkeypatch.setattr(module, attr, guard)
    monkeypatch.setattr(_BATCH, guard)


def _capture(config):
    return capture(config, "lab", "A reproducible calculation")


def _roundtrip(tmp_path, snapshot):
    source = Catalog(tmp_path / "source-catalog")
    remote = Catalog(tmp_path / "imported-catalog")
    source.initialize()
    source.ingest(snapshot)
    revision = snapshot.revision
    assert source.get(revision) == snapshot
    remote.initialize()
    remote.ingest_bundle(source.bundle(revision), expected_revision=revision)
    assert remote.verify()["runs"] == 1
    assert Catalog(remote.root).get(revision) == snapshot


def _computed(engine, tmp_path, monkeypatch):
    seed = tmp_path / "hydrogen.xyz"
    seed.write_text("2\nprivate original comment\nH 0 0 0\nH 0 0 0.74\n")
    options: dict[str, object] = {"basis": "sto-3g"}
    if engine == "pyscf":
        options.update(method="dft", xc="pbe")
    else:
        options["algorithm"] = {"name": "vqe"}
    step = StepConfig(step=1, engine=engine, operation="sp", name="ground", options=options)
    cfg = Config(
        input=seed,
        output_dir=tmp_path / "outputs",
        template_dir=tmp_path,
        max_cores=4,
        steps=[step],
    )
    (tmp_path / "step1.py").write_text("energy_hartree = -1.23\n")
    (tmp_path / "cpu.slurm.header").write_text("#!/bin/bash\n")

    def replay(engine, inputs, ctx, *, sink):
        (job,) = inputs.files
        inp, out, _ = job
        receipt = execution.intent(
            ctx,
            inputs.files,
            inp,
            local=True,
            batch=None,
            array=False,
            ntasks=1,
            cpus_per_task=2,
            gpus=0,
            memory_mb=512,
        )
        execution.accepted(receipt, "private-job", pid=123)
        out.write_text(
            json.dumps(
                {
                    "energy_hartree": -1.23,
                    "converged": True,
                    "engine_metadata": {"private-token": "secret"},
                }
            )
        )
        leave_runlog(job)
        execution.drained(["private-job"])
        assert not api.sweep(inputs, sink)
        return JobBatch(jobs={})

    monkeypatch.setattr(_BATCH, replay)
    monkeypatch.setattr(pipeline, "preflight_backends", lambda steps: None)
    with execution.selected("private-profile"):
        pipeline.run(cfg.model_copy(update={"dispatch": "local", "max_cores": 2}))
    return cfg


@pytest.mark.parametrize("engine", ["pyscf", "qiskit"])
def test_native_job_and_task_identity_without_secrets(tmp_path, monkeypatch, engine):
    cfg = _computed(engine, tmp_path, monkeypatch)
    before = _tree(tmp_path)
    _offline(monkeypatch)
    result = _capture(cfg)
    assert result.evidence == "cache" and not result.frames
    (step,) = result.steps
    (obs,) = step.observations
    assert step.selected == (0,) and not step.cache_hit
    assert step.algorithm == ("dft" if engine == "pyscf" else "vqe")
    assert step.xc == ("pbe" if engine == "pyscf" else None)
    assert step.basis == "sto-3g" and step.name == "ground"
    assert obs.energy_hartree == -1.23 and obs.positions_angstrom[-1] == (0.0, 0.0, 0.74)
    assert obs.atom_ids is obs.output_sha256 is obs.source_rows is None
    (attempt,) = result.attempts
    (task,) = attempt.tasks
    assert attempt.local and attempt.memory_mb == 512 and attempt.state == "drained"
    assert task.structure_id == "0" and task.exit_code == 0 and task.scratch_kept is False
    raw = result.model_dump_json()
    for item in ("private", "secret", "pid", "job_id", str(tmp_path), "profile"):
        assert item not in raw
    assert ResultManifest.model_validate_json(raw) == result == _capture(cfg)
    assert before == _tree(tmp_path)


def test_scientific_reorders_rows_and_never_writes(case, monkeypatch):
    cfg, _ = case
    cfg.input.write_text(
        _WATERS.replace(":origin_group:S:1", ":origin_group:S:1:isotope:I:1")
        .replace(" guest", " guest 0")
        .replace(" core", " core 0")
    )
    run = scientific.run(cfg)
    before = _tree(cfg.output_dir)
    _offline(monkeypatch)
    snapshot = _capture(cfg)
    assert snapshot.evidence == "scientific" and not snapshot.steps[0].cache_hit
    assert snapshot.frames[0].source_format == "extxyz" and snapshot.frames[0].authored_atom_ids
    assert snapshot.frames[0].atom_ids == ("003", "O-a", "H-a")
    first = snapshot.steps[0].observations[0]
    assert first.isotopes == (0, 0, 0)
    assert first.source_rows == (1, 2, 0) and first.atom_ids == ("O-a", "H-a", "003")
    assert first.forces_ev_per_a == run.evaluations[0].forces_ev_per_a
    assert first.output_sha256 == run.evaluations[0].output_sha256
    assert str(cfg.input) not in snapshot.model_dump_json()
    assert before == _tree(cfg.output_dir)


def test_scientific_assembly_conserves_atoms_and_hides_sources(host, tmp_path):
    cfg, _ = host
    scientific.run(cfg)
    snapshot = _capture(cfg)
    _roundtrip(tmp_path, snapshot)
    dock, water = snapshot.steps
    assert dock.charge == water.charge == -1
    for row in water.observations:
        assert None in row.source_rows
        assert all(a.source == a.role for a in row.inventory.additions)


@pytest.mark.parametrize("kind", ["optts", "scants"])
def test_saddle_and_auxiliary_points_keep_distinct_occurrences(tmp_path, monkeypatch, kind):
    cfg, run, _ = _run(tmp_path, monkeypatch, kind)
    snapshot = _capture(cfg)
    _roundtrip(tmp_path, snapshot)
    (step,) = snapshot.steps
    (path,) = step.paths
    assert not step.cache_hit and step.selected == (path.saddle,) == (0,)
    assert [step.observations[i].evaluation_id for i in path.points] == [
        v.evaluation_id for v in run.steps[0].paths[0].points
    ]
    assert step.evaluated == ((0,) if path.points else None)


def test_scan_points_include_excluded_observations(tmp_path, monkeypatch):
    archive = extract_case(recording("ts_path"), tmp_path / "case")
    cfg = load_config(archive.config_path)
    cfg.input.write_text(_labels(cfg.input.read_text(), range(3)))
    monkeypatch.setattr(_BATCH, ReplaySubmitter(archive))
    scientific.run(cfg)
    snapshot = _capture(cfg)
    _roundtrip(tmp_path, snapshot)
    scan, saddle, settled = snapshot.steps
    assert scan.paths[0].points == tuple(range(8)) and scan.paths[0].saddle is None
    assert scan.selected == (5,) and scan.evaluated is None
    assert saddle.observations[0].imaginary_freqs == ((6, -1426.16),)
    assert settled.observations[0].sampling.resolved_from == "0-5_m6_pos"


@pytest.fixture
def ordinary(tmp_path):
    folder = tmp_path / "seeds"
    folder.mkdir()
    (folder / "12.xyz").write_text("1\ncomment\nH 0 0 1\n")
    (folder / "2.xyz").write_text("1\ncomment\nH 0 0 0\n")
    cfg = Config(
        input=folder,
        output_dir=tmp_path / "out",
        dispatch="local",
        steps=[StepConfig(step=1, engine="fake")],
    )
    pipeline.run(cfg)
    return cfg


def test_cached_directory_is_numbered_once_and_latest_execution_wins(ordinary):
    first = _capture(ordinary)
    pipeline.run(ordinary)
    second = _capture(ordinary)
    assert first.run_id != second.run_id and second.steps[0].cache_hit
    assert second.run_id == execution_history.history(ordinary)["runs"][0]["run_id"]
    assert [o.positions_angstrom[0][-1] for o in first.steps[0].observations] == [0.0, 1.0]


def test_latest_failed_run_invalidates_older_evidence(ordinary):
    with pytest.raises(ValueError), execution.recording(ordinary, "run"):
        raise ValueError("interrupted")
    with pytest.raises(ConfigError, match="completed"):
        _capture(ordinary)


def test_no_lock_acquisition_or_stale_fallback(ordinary):
    with pipeline.run_lock(ordinary.output_dir), pytest.raises(ConfigError, match="idle"):
        _capture(ordinary)
    with pytest.raises(ConfigError, match="matching"):
        _capture(ordinary.model_copy(update={"charge": 1}))
    (ordinary.output_dir / "scientific.json").write_text("{}")
    with pytest.raises(ConfigError, match="stale"):
        _capture(ordinary)


@pytest.mark.parametrize(
    "damage",
    [
        "input",
        "cache",
        "manifest",
        "output",
        "task",
        "pending",
        "symlink",
        "lease",
        "seed",
        "target",
    ],
)
def test_refuse_changed_or_unsettled_data(tmp_path, monkeypatch, damage):
    cfg = _computed("pyscf", tmp_path, monkeypatch)
    folder = cfg.step_dir(cfg.steps[0])
    ((inp, out, _),) = cache.load_manifest(folder).files
    if damage == "input":
        inp.write_text("private data")
    elif damage == "cache":
        monkeypatch.setattr(cache, "load", lambda *_: None)
    elif damage == "manifest":
        monkeypatch.setattr(cache, "load_manifest", lambda *_: None)
    elif damage == "output":
        out.write_text(json.dumps({"energy_hartree": -4.0}))
    elif damage == "lease":
        monkeypatch.setattr(slurm, "load_leases", lambda *_: ["lease"])
    elif damage == "seed":
        cfg.input.write_text("2\ncomment\nH 0 0 0\nH 0 0 2\n")
    elif damage in ("task", "pending"):
        with execution.database(cfg.output_dir) as db, execution.transaction(db):
            if damage == "task":
                db.execute("UPDATE attempts SET task_count=2")
            else:
                db.execute("UPDATE attempts SET ended_at=NULL,state='accepted'")
    elif damage == "symlink":
        dst = tmp_path / "private"
        out.rename(dst)
        out.symlink_to(dst)
    elif damage == "target":
        cfg = cfg.model_copy(update={"dispatch": "slurm"})
    with pytest.raises(ConfigError) as error:
        _capture(cfg)
    assert str(tmp_path) not in str(error.value)


def test_report_validates_real_bundle_without_claiming_inherited_energy(tmp_path, monkeypatch):
    """A measurement/report is evidence of a report, never a second energy."""
    seed = tmp_path / "seed.xyz"
    seed.write_text("1\nH\nH 0 0 0\n")
    (tmp_path / "cpu.slurm.header").write_text("#!/bin/bash\n")
    steps = [
        StepConfig(step=1, engine="fake"),
        StepConfig(step=2, engine="qiskit", operation="dynamics", options=_options()),
    ]
    cfg = Config(
        input=seed,
        template_dir=tmp_path,
        output_dir=tmp_path / "out",
        steps=steps,
        dispatch="local",
    )

    def replay(engine, inputs, ctx):
        (job,) = inputs.files
        for file in (Path(__file__).parent / "data/engines/qiskit/reports/lattice").iterdir():
            (job[1].parent / file.name).write_bytes(file.read_bytes())
        leave_runlog(job)
        return JobBatch(jobs={})

    monkeypatch.setattr(_BATCH, replay)
    monkeypatch.setattr(pipeline, "preflight_backends", lambda *_: None)
    pipeline.run(cfg)
    _offline(monkeypatch)
    manifest = _capture(cfg)
    labels, report = manifest.steps
    assert labels.observations[0].energy_hartree is not None
    assert report.passthrough and report.observations[0].energy_hartree is None
    assert report.observations[0].forces_ev_per_a is None
    assert manifest.summary()["minimum_energy_hartree"] is None
    next(cfg.step_dir(steps[1]).rglob("*.npz")).unlink()
    with pytest.raises(ConfigError):
        _capture(cfg)


def test_claimed_auxiliary_path_evidence_is_required(tmp_path, monkeypatch):
    cfg, run, _ = _run(tmp_path, monkeypatch, "scants")
    (stage,) = run.steps
    (path,) = stage.paths
    point = path.points[0].model_copy(update={"path_point": None})
    changed = replace(stage, paths=(replace(path, points=(point,)),))
    monkeypatch.setattr(scientific, "load", lambda *_: replace(run, steps=(changed,)))
    with pytest.raises(ConfigError):
        _capture(cfg)


def test_reject_replaced_outputs_and_incomplete_inspection(ordinary, monkeypatch):
    inspect_step = inspection.inspect_step

    def changing(config, step, parents):
        ctx, state = inspect_step(config, step, parents)
        _, out, _ = cache.load_manifest(ctx.step_dir).files[0]
        target = out.with_suffix(".replacement")
        target.write_bytes(out.read_bytes())
        target.replace(out)
        return ctx, state

    monkeypatch.setattr(inspection, "inspect_step", changing)
    with pytest.raises(ConfigError, match="changed during"):
        _capture(ordinary)
    monkeypatch.setattr(inspection, "inspect_step", lambda *_: (None, None))
    with pytest.raises(ConfigError, match="stale"):
        _capture(ordinary)


def test_different_submitted_geometry_rejected(tmp_path, monkeypatch):
    cfg = _computed("qiskit", tmp_path, monkeypatch)
    folder = cfg.step_dir(cfg.steps[0])
    xyz = ids.input_geometry_path(folder, 1, "0")
    xyz.write_text("2\nwrong\nH 0 0 0\nH 0 0 5\n")
    with pytest.raises(ConfigError, match="stale"):
        _capture(cfg)


def test_unprofiled_budget_overrides_are_execution_only(ordinary):
    cfg = ordinary.with_budgets(max_cores=3, max_gpus=0)
    pipeline.run(cfg)
    assert _capture(cfg) == _capture(ordinary)
    with pytest.raises(ConfigError, match="matching"):
        _capture(ordinary.model_copy(update={"dispatch": "auto"}))


def test_reject_orphaned_submission(tmp_path, monkeypatch):
    cfg = _computed("pyscf", tmp_path, monkeypatch)
    with execution.database(cfg.output_dir) as db, execution.transaction(db):
        db.execute("UPDATE tasks SET structure_id='9'")
    with pytest.raises(ConfigError, match="stale"):
        _capture(cfg)
