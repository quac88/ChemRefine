"""Exercise the opt-in evidence path through the real pipeline with captured ORCA jobs."""

from __future__ import annotations

import json
import shutil
from dataclasses import replace
from pathlib import Path

import numpy as np
import pytest
from ase import Atoms
from pydantic import ValidationError
from replay import ReplaySubmitter, extract_case, forbid_run_batch, recording

from chemrefine import cache, execution, io, pipeline, scientific
from chemrefine.config import Config, MinSample, load_config
from chemrefine.engines.orca.engine import OrcaEngine
from chemrefine.errors import ConfigError
from chemrefine.execution_history import history
from chemrefine.state import StepResults

_BATCH = "chemrefine.engines._execution.run_batch"
_HEADER = "Properties=species:S:1:pos:R:3:atom_id:S:1:origin_group:S:1"
_WATERS = f"""3
{_HEADER}
H -0.240000 0.927000 0.0 003 guest
O 0 0 0 O-a core
H 0.95800001 0 0 H-a core
3
{_HEADER}
O 0 0 0 O-b core
H 0.975 0 0 H-b core
H -0.244 0.943 0 H-c guest
"""


def _config(root: Path) -> Config:
    """The label step alone, without the subsequent trainer jobs."""
    cfg = load_config(root / "input.yaml")
    return cfg.model_copy(update={"steps": cfg.steps[:1]})


@pytest.fixture
def case(tmp_path: Path, monkeypatch):
    archive = extract_case(recording("mlip_train"), tmp_path / "case")
    cfg = _config(archive.root)
    submit = ReplaySubmitter(archive)
    monkeypatch.setattr(_BATCH, submit)
    return cfg, submit


def _files(path: Path) -> dict[Path, bytes]:
    return {p.relative_to(path): p.read_bytes() for p in path.rglob("*") if p.is_file()}


def _manifest(cfg: Config) -> Path:
    return cfg.output_dir / "scientific.json"


def test_identity_round_trip_reordered_hydrogens_and_filter(case, monkeypatch):
    config, submit = case
    # Reproduce a non-self-inverse row permutation. The archive's evaluation
    # has O,H,H rows while the supplied seed has H,O,H rows.
    config.input.write_text(_WATERS)
    original = io.write_single_xyz

    def inspect_first_write(*args, **kwargs):
        pending = json.loads(_manifest(config).read_text())
        assert pending["evaluations"] is None
        assert pending["request"]["frames"][0]["atom_ids"] == ["003", "O-a", "H-a"]
        assert tuple(args[0].arrays["atom_id"]) in (("003", "O-a", "H-a"), ("O-b", "H-b", "H-c"))
        return original(*args, **kwargs)

    monkeypatch.setattr("chemrefine.engines._job.write_single_xyz", inspect_first_write)
    result = scientific.run(config)
    assert submit.submissions() == ["0", "1"]
    assert not result.cache_hit
    assert (result.charge, result.multiplicity) == (0, 1)
    first, second = result.evaluations
    assert first.source_rows == (1, 2, 0)
    assert first.atom_ids == ("O-a", "H-a", "003")
    assert second.atom_ids == ("O-b", "H-b", "H-c")
    assert second.source_rows == (0, 1, 2)
    assert first.evaluation_id != second.evaluation_id
    assert first.energy_hartree == pytest.approx(-74.963012925724)
    assert first.forces_ev_per_a is not None and second.forces_ev_per_a is not None
    assert first.forces_ev_per_a[0][0] == pytest.approx(-1.9150974)
    assert second.forces_ev_per_a[0][0] == pytest.approx(-1.0957127)
    assert result.frames[0].positions_angstrom[2][0] == 0.95800001
    assert first.positions_angstrom[1][0] == 0.958
    assert result.frames[0].atom_ids == ("003", "O-a", "H-a")
    assert result.selected == result.evaluations
    working = result.as_state().structures[0]
    assert working.atoms.arrays["atom_id"].tolist() == ["O-a", "H-a", "003"]
    assert working.atoms.arrays["origin_group"].tolist() == ["core", "core", "guest"]
    np.testing.assert_array_equal(working.forces_ev_per_a, first.forces_ev_per_a)
    assert not working.forces_ev_per_a.flags.writeable
    working.atoms.positions[:] = 42
    assert result.as_state().structures[0].atoms.positions[0, 0] == 0
    with pytest.raises(ValidationError):
        first.energy_hartree = 0.0  # type: ignore[misc]

    monkeypatch.setattr(_BATCH, forbid_run_batch)
    assert scientific.run(config) == replace(result, cache_hit=True)
    step = config.steps[0].model_copy(update={"sample": MinSample(method="min", count=1)})
    filtered = config.model_copy(update={"steps": [step]})
    reloaded = scientific.load(filtered)
    assert reloaded.evaluations == result.evaluations
    assert reloaded.selected == (second,)
    assert reloaded.as_state().structures[0].atoms.arrays["atom_id"].tolist() == list(
        second.atom_ids
    )


def test_relocation_read_only_without_embedding_or_rewriting(case, tmp_path, monkeypatch):
    config, _ = case
    result = scientific.run(config)
    assert len({a for f in result.frames for a in f.atom_ids}) == 6
    moved = tmp_path / "moved"
    config.output_dir.parent.rename(moved)
    new_config = _config(moved)
    before = _files(moved)
    mtimes = {path: path.stat().st_mtime_ns for path in moved.rglob("*")}

    def unexpected(*args, **kwargs):
        pytest.fail("loading must not seed, submit, write or acquire a run lock")

    monkeypatch.setattr(_BATCH, unexpected)
    monkeypatch.setattr("chemrefine.scientific.workflow.read_frames", unexpected)
    monkeypatch.setattr(pipeline, "run_lock", unexpected)
    monkeypatch.setattr(io, "tree_write", unexpected)
    assert scientific.load(new_config) == replace(result, cache_hit=True)
    assert _files(moved) == before
    assert {path: path.stat().st_mtime_ns for path in moved.rglob("*")} == mtimes


def _journal_summary(config):
    """Compare independent replays apart from run IDs, timestamps and SQLite layout."""
    report = history(config)
    assert not report["pending"] and not report["truncated"]
    (run,) = report["runs"]
    assert run["status"] == "completed"
    for key in ("run_id", "started_at", "ended_at"):
        del run[key]
    for step in run["steps"]:
        del step["ended_at"]
    return run


def test_default_run_unchanged_and_legacy_cache_remains_readable(case, monkeypatch):
    config, submit = case
    (legacy,) = pipeline.run(config)
    originals = _files(config.output_dir)
    journal = _journal_summary(config)
    assert not _manifest(config).exists()
    monkeypatch.setattr(_BATCH, forbid_run_batch)
    with pytest.raises(FileNotFoundError):
        scientific.load(config)
    with pytest.raises(ValueError, match="Existing jobs"):
        scientific.run(config)
    assert _files(config.output_dir) == originals
    (resumed,) = pipeline.run(config)
    assert resumed.cache_hit and not legacy.cache_hit
    assert "atom_id" not in resumed.state.structures[0].atoms.arrays
    shutil.rmtree(config.output_dir)
    submit.served.clear()
    monkeypatch.setattr(_BATCH, submit)
    scientific.run(config)
    files = _files(config.output_dir)
    del files[Path("scientific.json")]
    assert _journal_summary(config) == journal
    del originals[Path(execution.DATABASE)], files[Path(execution.DATABASE)]
    assert files == originals
    monkeypatch.setattr(_BATCH, forbid_run_batch)
    assert pipeline.run(config)[0].cache_hit


def test_interruption_between_export_and_submit_keeps_unverified_input(case, monkeypatch):
    config, submit = case

    def interrupt(*args, **kwargs):
        raise RuntimeError("power outage")

    monkeypatch.setattr(_BATCH, interrupt)
    with pytest.raises(RuntimeError, match="power outage"):
        scientific.run(config)
    pending = _manifest(config).read_bytes()
    with pytest.raises(ValueError, match="no verified"):
        scientific.load(config)
    assert _manifest(config).read_bytes() == pending
    monkeypatch.setattr(_BATCH, submit)
    resumed = scientific.run(config)
    assert submit.submissions() == ["0", "1"]
    assert scientific.load(config).evaluations == resumed.evaluations


@pytest.mark.parametrize("where", ["source", "template", "geometry", "input", "output", "record"])
def test_changed_evidence_is_not_adopted_or_recomputed(case, monkeypatch, where):
    cfg, _ = case
    cfg.input.write_text(_WATERS)
    scientific.run(cfg)
    monkeypatch.setattr(_BATCH, forbid_run_batch)
    job = cfg.step_dir(cfg.steps[0]) / "0"
    if where == "record":
        path = _manifest(cfg)
        path.write_text(path.read_text().replace("H-a", "relabelled"))
    elif where == "source":
        cfg.input.write_text(_WATERS.replace("H-a", "relabelled"))
    else:
        path = {
            "template": cfg.template_dir / "step1.inp",
            "geometry": job / "step1_0_inp.xyz",
            "input": job / "step1_0.inp",
            "output": job / "step1_0.out",
        }[where]
        path.write_bytes(path.read_bytes() + b"\n")
    before = _files(cfg.output_dir)
    for action in (scientific.load, scientific.run):
        with pytest.raises(ValueError, match=r"changed|disagree"):
            action(cfg)
    assert _files(cfg.output_dir) == before


def test_unknown_version_corrupt_records_and_missing_files(case, monkeypatch):
    cfg, _ = case
    scientific.run(cfg)
    monkeypatch.setattr(_BATCH, forbid_run_batch)
    manifest = _manifest(cfg)
    original = json.loads(manifest.read_text())
    missing_version = original.copy()
    del missing_version["version"]
    missing_results = original.copy()
    del missing_results["evaluations"]
    for invalid in [
        dict(original, version="future"),
        dict(original, unknown=True),
        dict(original, evaluations=None),
        dict(original, request={**original["request"], "rendered_sha256": []}),
        missing_version,
        missing_results,
        {},
    ]:
        manifest.write_text(json.dumps(invalid))
        for operation in (scientific.load, scientific.run):
            with pytest.raises(ValidationError):
                operation(cfg)
    original["evaluations"][0]["atom_ids"].reverse()
    manifest.write_text(json.dumps(original))
    with pytest.raises(ValueError, match="disagree"):
        scientific.load(cfg)
    (cfg.step_dir(cfg.steps[0]) / "0" / "step1_0.out").unlink()
    with pytest.raises(FileNotFoundError):
        scientific.load(cfg)


def test_changed_state_and_bad_seed_index_are_rejected(case, monkeypatch):
    cfg, _ = case
    scientific.run(cfg)
    monkeypatch.setattr(_BATCH, forbid_run_batch)
    with pytest.raises(ValueError, match="settings changed"):
        scientific.load(cfg.model_copy(update={"multiplicity": 3}))
    # Even an internally consistent manifest must never supply arbitrary path components.
    from chemrefine.scientific import workflow

    path = _manifest(cfg)
    manifest = workflow._Manifest.model_validate_json(path.read_bytes())
    source = manifest.request.frames[0].model_copy(update={"structure_id": "../bad"})
    request = manifest.request.model_copy(update={"frames": (source, manifest.request.frames[1])})
    updated = manifest.model_copy(
        update={
            "request": request,
            "request_id": workflow._digest(request.model_dump_json().encode()),
        }
    )
    path.write_text(updated.model_dump_json())
    with pytest.raises(ValueError, match="original input order"):
        scientific.load(cfg)


@pytest.mark.parametrize("kind", ["missing", "order", "energy", "force", "metadata", "lineage"])
def test_cached_results_must_agree_with_every_native_label(case, monkeypatch, kind):
    cfg, _ = case
    scientific.run(cfg)
    stored = cache.load(cfg.step_dir(cfg.steps[0]))
    assert stored is not None
    a, b = stored.results.structures
    if kind == "missing":
        stored = None
    elif kind == "metadata":
        stored = replace(stored, fingerprint="wrong")
    else:
        changed = {
            "lineage": (replace(a, parent_id="unrelated"), b),
            "order": (b, a),
            "energy": (replace(a, energy_hartree=b.energy_hartree), b),
            "force": (replace(a, forces_ev_per_a=b.forces_ev_per_a), b),
        }[kind]
        stored = replace(stored, results=StepResults(changed))
    monkeypatch.setattr(cache, "load", lambda _: stored)
    with pytest.raises(ValueError, match=r"successful cached evaluation|disagrees|mismatched"):
        scientific.load(cfg)


def test_incomplete_engine_proof_cannot_create_verified_results(case, monkeypatch):
    cfg, _ = case
    monkeypatch.setattr(OrcaEngine, "verify_force_rows", lambda *args: (0, 1, 1))
    with pytest.raises(ValueError, match="Incomplete atom"):
        scientific.run(cfg)
    assert cache.load(cfg.step_dir(cfg.steps[0])) is not None
    monkeypatch.setattr(_BATCH, forbid_run_batch)
    monkeypatch.setattr(OrcaEngine, "verify_force_rows", lambda *args: (0, 1, 2))
    stored = cache.load(cfg.step_dir(cfg.steps[0]))
    assert stored is not None
    first, second = stored.results.structures
    missing = replace(first, forces_ev_per_a=None)
    broken = replace(stored, results=StepResults((missing, second)))
    monkeypatch.setattr(cache, "load", lambda _: broken)
    with pytest.raises(ValueError, match="Missing energy or forces"):
        scientific.run(cfg)


@pytest.mark.parametrize(
    "overrides, template",
    [
        ({"engine": "qchem"}, None),
        ({"engine": "mlip-extopt"}, None),
        ({"on_failure": "best"}, None),
        ({"nms": True}, None),
        ({"operation": "opt_sp"}, None),
        ({}, "! HF STO-3G Freq # EnGrad"),
        ({}, "! HF STO-3G EnGrad Opt"),
        ({}, "! HF STO-3G EnGrad Freq"),
        ({}, "! HF STO-3G EnGrad\n$new_job\n! HF STO-3G EnGrad"),
    ],
)
def test_unsupported_routes_do_not_submit(case, monkeypatch, overrides, template):
    cfg, _ = case
    monkeypatch.setattr(_BATCH, forbid_run_batch)
    step = cfg.steps[0].model_copy(update=overrides)
    if template is not None:
        (cfg.template_dir / "step1.inp").write_text(template)
    with pytest.raises(ValueError, match=r"EnGrad|fixed-geometry"):
        scientific.run(cfg.model_copy(update={"steps": [step]}))
    assert not _manifest(cfg).exists()


def test_multiple_steps_and_unsupported_source_boundaries(case, monkeypatch):
    cfg, _ = case
    monkeypatch.setattr(_BATCH, forbid_run_batch)
    with pytest.raises(ValueError, match="no verified fixed-geometry"):
        scientific.run(load_config(cfg.output_dir.parent / "input.yaml"))
    cfg.input.write_text(_WATERS.replace(_HEADER, _HEADER + ' Lattice="5 0 0 0 5 0 0 0 5"'))
    with pytest.raises(ValueError, match="periodic"):
        scientific.run(cfg)
    assert not _manifest(cfg).exists()
    with pytest.raises(ConfigError, match="no seed frames"):
        pipeline.run_from_frames(cfg, [])
    with pytest.raises(ConfigError, match="non-finite"):
        pipeline.run_from_frames(cfg, [Atoms("H", positions=[[np.nan, 0, 0]])])


def test_incompatible_selection_is_refused_before_work(case, monkeypatch):
    cfg, _ = case
    monkeypatch.setattr(_BATCH, forbid_run_batch)
    sample = MinSample(method="min", count=1, energy_type="gibbs")
    step = cfg.steps[0].model_copy(update={"sample": sample})
    with pytest.raises(ValueError, match="electronic energy"):
        scientific.run(cfg.model_copy(update={"steps": [step]}))
    assert not _manifest(cfg).exists()


def test_changed_pending_render_is_refused_before_resubmission(case, monkeypatch, tmp_path):
    cfg, _ = case

    def interrupt(*args, **kwargs):
        raise RuntimeError("power outage")

    monkeypatch.setattr(_BATCH, interrupt)
    with pytest.raises(RuntimeError, match="power outage"):
        scientific.run(cfg)
    moved = tmp_path / "moved"
    cfg.output_dir.parent.rename(moved)
    monkeypatch.setattr(_BATCH, forbid_run_batch)
    with pytest.raises(ValueError, match="Pending job rendering changed"):
        scientific.run(_config(moved))


@pytest.mark.integration
@pytest.mark.parametrize(
    ("filename", "content", "charge"),
    [
        ("waters.xyz", _WATERS, 0),
        ("single.xyz", "3\nwater\nO 0 0 0\nH 0.958 0 0\nH -0.240 0.927 0\n", 0),
        ("ion.csv", "smiles,charge,multiplicity\n[NH4+],1,1\n", 1),
    ],
)
def test_live_identity_round_trip(tmp_path, monkeypatch, filename, content, charge):
    """Use the same small analytic gradient as the recorded water label step."""
    from test_e2e_live import _real_orca

    binary = _real_orca()
    if binary is None:
        pytest.skip("Requires the ORCA quantum chemistry package")
    root = tmp_path / "live"
    source = Path(__file__).parent / "data/e2e/cases/mlip_train"
    shutil.copytree(source, root)
    path = root / filename
    path.write_text(content)
    cfg = _config(root).model_copy(
        update={
            "executables": {"orca": str(Path(binary).resolve())},
            "input": path,
            "dispatch": "local",
            "charge": charge,
        }
    )
    frames = scientific.read_frames(path)
    result = scientific.run(cfg)
    assert not result.cache_hit and result.frames == frames
    assert len(result.evaluations) == len(frames)
    for frame, reading in zip(frames, result.evaluations, strict=True):
        assert reading.atom_ids == frame.atom_ids
        assert np.isfinite(reading.energy_hartree)
        assert np.asarray(reading.forces_ev_per_a).shape == (len(frame.atom_ids), 3)
        assert np.isfinite(reading.forces_ev_per_a).all()
    monkeypatch.setattr(_BATCH, forbid_run_batch)
    assert scientific.load(cfg) == scientific.run(cfg) == replace(result, cache_hit=True)
