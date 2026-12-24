"""Exercise edited scientific handoffs and resumed consumers with archived calculations."""

# ruff: noqa: S101 -- pytest assertions
import csv
from contextlib import nullcontext
from dataclasses import replace
from pathlib import Path

import pytest
import replay
from native_planner import rust_planner
from recorded_workflows import _batches
from replay_snapshot import snapshot
from test_e2e_replay import RUN_BATCH

from chemrefine import cache, pipeline, recovery, step
from chemrefine.config import MaxSample, MinSample, load_config
from chemrefine.engines.api import get_engine
from chemrefine.errors import CacheError, ConfigError, NoUsableCacheError
from chemrefine.recovery import Action
from chemrefine.state import StepResults


def _stamps(directory):
    return {
        p: (p.stat().st_ino, p.stat().st_mtime_ns)
        for p in directory.glob("_cache/*")
        if p.is_file()
    }


def _store_labels(config, saved, rows):
    """Rewrite the real ORCA cache, including its sidecar digest, under its existing input key."""
    labels = config.steps[0]
    engine = get_engine(labels.engine)
    ctx = step.build_context(config, labels, pipeline.bootstrap(config), engine)
    key = step.derive_step_key(ctx, labels, engine)
    assert key.fingerprint == saved.fingerprint
    cache.save(
        step_cfg=labels,
        key=key,
        results=StepResults(rows),
        step_dir=config.step_dir(labels),
        chemrefine_version=saved.chemrefine_version,
    )


def _compare(tmp_path, name, prefix, exercise, *required):
    """Complete a prefix, then compare the real handoff on independent copies."""

    def drive(root, native):
        case = replay.extract_case(replay.recording(name), root)
        config = replay.with_backend_python(load_config(case.config_path))
        submitter = replay.ReplaySubmitter(case)
        with pytest.MonkeyPatch.context() as patch:
            patch.setattr(RUN_BATCH, submitter)
            initial = config.model_copy(update={"steps": config.steps[:prefix]})
            assert recovery.execute(initial, Action.RUN) == 0
            prefix_calls = len(submitter.calls)
            patch.setattr(RUN_BATCH, replay.forbid_run_batch)
            with rust_planner() if native else nullcontext() as planner:
                result = exercise(config, case, patch, submitter)
        if planner:
            assert planner.actions
            assert {"parents", "selection", *required} <= set(planner.decisions)
        return result, _batches(submitter)[prefix_calls:], snapshot(case)

    assert drive(tmp_path / "python", False) == drive(tmp_path / "rust", True)


@pytest.mark.parametrize(
    ("name", "prefix"),
    [("conformers", 2), ("ts_path", 1), ("pyscf_extopt", 1), ("mlip_train", 1)],
)
def test_resume_at_a_scientific_boundary(tmp_path, name, prefix):
    """A cached prefix feeds the same ordered selected rows into fresh consumers."""

    def exercise(config, _case, patch, submitter):
        first = [config.step_dir(cfg) for cfg in config.steps[:prefix]]
        stamps = [_stamps(path) for path in first]
        trace = []
        driver = pipeline.run_step

        def observe(cfg, current, parents, **kw):
            received = tuple(cache.structure_record(s) for s in parents.structures)
            if trace:
                assert received == trace[-1][2]
            outcome = driver(cfg, current, parents, **kw)
            directory = cfg.step_dir(current)
            saved = cache.load(directory)
            assert saved.parent_ids == tuple(row["id"] for row in received)
            assert saved.fingerprint == cache.load_manifest_provenance(directory).fingerprint
            selected = tuple(cache.structure_record(s) for s in outcome.state.structures)
            trace.append((current.step, outcome.cache_hit, selected, saved.fingerprint))
            return outcome

        patch.setattr(pipeline, "run_step", observe)
        patch.setattr(RUN_BATCH, submitter)
        assert recovery.execute(config, Action.RESUME) == 0
        submitter.assert_replayed()
        assert [hit for _, hit, _, _ in trace] == [s.step <= prefix for s in config.steps]
        assert [_stamps(path) for path in first] == stamps
        final = trace[-1][2]
        if name == "ts_path":
            assert final[0]["resolved_from"].startswith("0-5_m")
        if name == "pyscf_extopt":
            assert final[0]["energy_hartree"] is None and final[0]["forces_ev_per_a"] is None
        if name == "mlip_train":
            assert all(s["forces_ev_per_a"] is not None for s in trace[0][2])
            assert all(trace[i][2] == trace[0][2] for i in (1, 2, 3))
            assert [s["id"] for s in trace[4][2]] == ["1"]
        return trace

    extra = {"mlip_train": ("training", "partition"), "ts_path": ("modes",)}
    _compare(tmp_path, name, prefix, exercise, *extra.get(name, ()))


@pytest.mark.parametrize("keep", ["min", "max"])
def test_changed_parent_selection_adopts_only_its_own_solvation_rows(tmp_path, keep):
    """A changed docking filter narrows the solvation manifest without recomputing."""

    def exercise(config, _case, _patch, _submitter):
        dock, solvate = config.steps
        source, target = config.step_dir(dock), config.step_dir(solvate)
        before = _stamps(source)
        original = cache.load(target)
        assert original.parent_ids == ("0-0", "0-1")
        if keep == "min":
            sample, expected = MinSample(method="min", count=1), "0-0"
        else:
            sample, expected = MaxSample(method="max", count=1), "0-1"
        edited = dock.model_copy(update={"sample": sample})
        changed = config.model_copy(update={"steps": [edited, solvate]})
        assert recovery.execute(changed, Action.RESUME) == 0
        assert _stamps(source) == before
        saved = cache.load(target)
        assert saved.fingerprint != original.fingerprint
        assert saved.parent_ids == (expected,)
        assert tuple(cache.load_manifest_provenance(target).rows) == (expected,)
        assert [cache.structure_record(s) for s in saved.results.structures] == [
            cache.structure_record(s)
            for s in original.results.structures
            if s.parent_id == expected
        ]
        assert len(saved.results.structures) == 2
        stamps = _stamps(target)
        assert recovery.execute(changed, Action.RESUME) == 0
        assert _stamps(target) == stamps
        return saved.fingerprint

    _compare(tmp_path, "host_guest", 2, exercise)


def test_an_energyless_backfill_reaches_geometry_work_but_not_ranking(tmp_path):
    """Changing the final ranking switches survivors without changing either calculation."""

    def exercise(config, case, _patch, _submitter):
        budget, rank = config.steps
        source, target = config.step_dir(budget), config.step_dir(rank)
        inputs = cache.load(source).results.structures
        assert inputs[-1].energy_hartree is None
        assert cache.load(target).parent_ids == tuple(s.id for s in inputs)
        stamps = _stamps(source), _stamps(target)
        before = snapshot(case)
        winners = []
        for kind in ("electronic", "gibbs"):
            sample = MinSample(method="min", count=1, energy_type=kind)
            changed = rank.model_copy(update={"sample": sample})
            edited = config.model_copy(update={"steps": [budget, changed]})
            assert recovery.execute(edited, Action.RESUME) == 0
            assert (_stamps(source), _stamps(target)) == stamps
            with (case.output_dir / "steps.csv").open(encoding="utf-8", newline="") as stream:
                rows = [row for row in csv.DictReader(stream) if row["Step"] == "2"]
            (selected,) = rows
            winners.append((selected["Conformer"], selected["Energy type"]))
        assert winners == [("0", "electronic"), ("1", "gibbs")]
        assert snapshot(case) == before
        return winners

    _compare(tmp_path, "triage", 2, exercise, "ranking")


@pytest.mark.parametrize("change", ["state", "selection", "thermochemistry"])
def test_incompatible_rebuild_cannot_relabel_old_work(tmp_path, change):
    """A changed charge, selection, or absent thermochemistry cannot launch a calculation."""

    def exercise(config, case, _patch, _submitter):
        steps = list(config.steps)
        if change == "state":
            steps[2] = steps[2].model_copy(update={"charge": 0, "multiplicity": 1})
            error, reason = CacheError, "different configuration"
        else:
            energy = "gibbs" if change == "thermochemistry" else "electronic"
            sample = MinSample(method="min", count=1, energy_type=energy)
            steps[0] = steps[0].model_copy(update={"sample": sample})
            if change == "selection":
                error, reason = NoUsableCacheError, "step 2 has no cache"
            else:
                error, reason = ConfigError, "needs thermochemistry"
        changed = config.model_copy(update={"steps": steps})
        dirs = [config.step_dir(cfg) for cfg in config.steps]
        stamps = [_stamps(path) for path in dirs]
        before = snapshot(case)
        with pytest.raises(error, match=reason) as refused:
            recovery.execute(changed, Action.REBUILD_CACHE, 3)
        assert [_stamps(path) for path in dirs] == stamps
        assert recovery.execute(config, Action.RESUME) == 0
        assert snapshot(case) == before
        return refused.value.exit_code, str(refused.value)

    _compare(tmp_path, "conformers" if change == "state" else "ts_path", 3, exercise)


@pytest.mark.parametrize("missing", ["energy_hartree", "forces_ev_per_a", "validation"])
def test_unusable_water_labels_never_reach_training(tmp_path, missing):
    """Reject incomplete label sets before writing datasets or submitting a trainer."""

    def exercise(config, _case, _patch, _submitter):
        labels, trainer = config.steps[:2]
        source, target = config.step_dir(labels), config.step_dir(trainer)
        if missing == "validation":
            sample = MinSample(method="min", count=1)
            labels = labels.model_copy(update={"sample": sample})
            reason = "leaves 0 to train on"
        else:
            # A valid cache with a missing optional value on the second water.
            original = cache.load(source)
            a, b = original.results.structures
            _store_labels(config, original, (a, replace(b, **{missing: None})))
            reason = "structure 1 has no " + missing.split("_")[0]
        stamps = _stamps(source)
        subset = config.model_copy(update={"steps": [labels, trainer]})
        with pytest.raises(ConfigError, match=reason) as refused:
            recovery.execute(subset, Action.RESUME)
        assert _stamps(source) == stamps
        assert not any(p.is_file() for p in target.rglob("*"))
        return refused.value.exit_code, str(refused.value)

    _compare(tmp_path, "mlip_train", 1, exercise, "training")


@pytest.mark.parametrize("action", [Action.RESUME, Action.REBUILD_CACHE])
@pytest.mark.parametrize("change", ["one-value", "swapped-waters", "missing"])
def test_an_existing_fit_cannot_be_adopted_for_different_force_labels(tmp_path, action, change):
    """A changed force can leave every ID, coordinate, energy and step key unchanged."""

    def exercise(config, case, _patch, _submitter):
        labels, trainer = config.steps[:2]
        subset = config.model_copy(update={"steps": [labels, trainer]})
        source, target = config.step_dir(labels), config.step_dir(trainer)
        before = snapshot(case)
        original = cache.load(source)
        a, b = original.results.structures
        fitted = cache.load(target)
        assert [cache.structure_record(s) for s in fitted.results.structures] == [
            cache.structure_record(a),
            cache.structure_record(b),
        ]
        if change == "swapped-waters":
            rows = (
                replace(a, forces_ev_per_a=b.forces_ev_per_a),
                replace(b, forces_ev_per_a=a.forces_ev_per_a),
            )
        else:
            forces = None
            if change == "one-value":
                forces = b.forces_ev_per_a.copy()
                forces[0, 0] += 1e-9
            rows = (a, replace(b, forces_ev_per_a=forces))
        _store_labels(config, original, rows)
        changed = cache.load(source).results.structures
        assert [cache.structure_digest(s) for s in changed] == [
            cache.structure_digest(a),
            cache.structure_digest(b),
        ]
        assert cache.structure_record(changed[1]) != cache.structure_record(b)

        def products():
            return {
                p: (p.stat().st_ino, p.stat().st_mtime_ns, p.read_bytes())
                for p in target.rglob("*")
                if p.is_file()
            }

        stamps, trained = _stamps(source), products()
        assert (target / "train" / "train.model") in trained
        with pytest.raises(CacheError, match="labels") as refused:
            recovery.execute(subset, action, 2 if action is Action.REBUILD_CACHE else None)
        assert _stamps(source) == stamps
        assert products() == trained
        _store_labels(config, original, original.results.structures)
        assert recovery.execute(subset, Action.RESUME) == 0
        assert snapshot(case) == before
        return refused.value.exit_code, str(refused.value).replace(str(case.root), "<case>")

    _compare(tmp_path, "mlip_train", 2, exercise)


@pytest.mark.parametrize("change", ["parent-order", "checkpoint"])
def test_a_training_product_must_match_both_sides_of_the_handoff(tmp_path, change):
    """A new label order changes split membership. New weights change predictions."""

    def exercise(config, case, _patch, _submitter):
        initial = config.model_copy(update={"steps": config.steps[:target]})
        before = snapshot(case)
        stamps = [_stamps(config.step_dir(cfg)) for cfg in initial.steps]
        if change == "parent-order":
            labels, fit = initial.steps
            original = cache.load(config.step_dir(labels)).results.structures
            assert tuple(s.id for s in original) == ("0", "1")
            assert original[0].energy_hartree > original[1].energy_hartree
            ranked = labels.model_copy(update={"sample": MinSample(method="min", count=0)})
            edited = initial.model_copy(update={"steps": [ranked, fit]})
        else:
            edited = initial
            model = Path(initial.steps[-1].options["model_path"])
            assert model.read_bytes() == replay.ARTIFACT_STUB
            model.write_bytes(b"different checkpoint")
        with pytest.raises(CacheError, match="different configuration") as refused:
            recovery.execute(edited, Action.REBUILD_CACHE, target)
        assert [_stamps(config.step_dir(cfg)) for cfg in initial.steps] == stamps
        if change == "checkpoint":
            model.write_bytes(replay.ARTIFACT_STUB)
        assert recovery.execute(initial, Action.RESUME) == 0
        assert snapshot(case) == before
        return refused.value.exit_code, str(refused.value)

    target = 2 if change == "parent-order" else 6
    _compare(tmp_path, "mlip_train", target, exercise)
