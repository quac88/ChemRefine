"""Compare the decision, submitted rows and persisted evidence of actual recovery runs."""

# ruff: noqa: S101 -- pytest assertions
import json
import logging
from contextlib import nullcontext
from itertools import product

import pytest
import replay
from fake_engine import FakeEngine
from native_planner import rust_planner
from replay_snapshot import snapshot

from chemrefine import cache, nms, recovery
from chemrefine.config import Config, StepConfig, load_config
from chemrefine.errors import CacheError, ChemRefineError, NoUsableCacheError
from chemrefine.recovery import Action


@pytest.fixture
def compare(tmp_path, caplog):
    """Run independently, including the same deliberate faults on both trees."""

    def run(scenario, *decisions):
        def observe(root, native):
            caplog.clear()
            with (
                pytest.MonkeyPatch.context() as patch,
                caplog.at_level(logging.INFO, logger="chemrefine"),
                rust_planner() if native else nullcontext() as planner,
            ):
                result = scenario(root, patch)
            if planner is not None:
                assert set(decisions) <= set(planner.decisions)
            messages = [
                (record.name, record.levelno, record.getMessage().replace(str(root), "<root>"))
                for record in caplog.records
                if record.name.startswith("chemrefine.")
            ]
            return result, messages

        reference = observe(tmp_path / "reference", False)
        assert observe(tmp_path / "candidate", True) == reference

    return run


def _seeds(path, coords):
    path.write_text("".join(f"1\nframe\nH {x} 0 0\n" for x in coords), encoding="utf-8")


def _start(root, patch, *, policy="stop", missing=()):
    """Seed three rows and log every actual submission during recovery."""
    root.mkdir()
    case = replay.ReplayCase(root, root / "unused")
    seed = root / "seeds.xyz"
    _seeds(seed, [1, 2, 3])
    step = StepConfig(step=1, engine="fake", operation="opt_sp", on_failure=policy)
    config = Config(input=seed, output_dir=case.output_dir, steps=[step])
    submitted = []
    submit = FakeEngine.submit

    def record(engine, inputs, ctx):
        batch = submit(engine, inputs, ctx)
        for _, out, sid in inputs.files:
            submitted.append(sid)
            if sid in missing:
                out.unlink()
        return batch

    patch.setattr(FakeEngine, "submit", record)
    if missing and policy == "stop":
        with pytest.raises(ChemRefineError, match="step 1 halted"):
            recovery.execute(config, Action.RUN)
    else:
        assert recovery.execute(config, Action.RUN) == 0
    assert submitted == ["0", "1", "2"]
    submitted.clear()
    return case, config, config.step_dir(step), submitted


def _refusal(config, action, error, target=None):
    with pytest.raises(error) as caught:
        recovery.execute(config, action, target)
    exc = caught.value
    return type(exc), exc.exit_code, str(exc).replace(str(config.output_dir.parent), "<root>")


@pytest.mark.parametrize(
    "damage", ["sidecar", "corrupt-sidecar", "bad-key", "ledger", "legacy", "no-manifest"]
)
def test_cache_damage(compare, damage):
    """Cache misses can use the manifest. Bad ledger data cannot be treated as a miss."""

    def scenario(root, patch):
        case, config, step, jobs = _start(root, patch)
        expected = snapshot(case)
        if damage in ("legacy", "no-manifest"):
            cache.invalidate(step)
        error = None
        if damage == "sidecar":
            # Leave a step document with no coordinate sidecar.
            (step / "_cache" / "arrays.npz").unlink()
        elif damage == "corrupt-sidecar":
            (step / "_cache" / "arrays.npz").write_bytes(b"truncated")
        elif damage == "bad-key":
            document = step / "_cache" / "step.json"
            data = json.loads(document.read_bytes())
            data["fingerprint"] = 42
            cache.write_json(document, data)
        elif damage == "ledger":
            cache.failed_jobs_path(step).write_text("[{}]", encoding="utf-8")
            before = snapshot(case)
            error = _refusal(config, Action.RESUME, CacheError)
            assert error[1] == 7 and snapshot(case) == before
            cache.clear_failed_jobs(step)
        elif damage == "legacy":
            replay.forget_provenance(case)
            before = snapshot(case)
            error = _refusal(config, Action.RESUME, CacheError)
            assert "no provenance" in error[2] and snapshot(case) == before
            assert recovery.execute(config, Action.REBUILD_CACHE) == 0
            assert cache.load_manifest_provenance(step).rows
        else:
            cache.manifest_path(step).unlink()
        assert recovery.execute(config, Action.RESUME) == 0
        assert jobs == (["0", "1", "2"] if damage == "no-manifest" else [])
        if damage != "no-manifest":
            assert snapshot(case) == expected
        return jobs, error, snapshot(case)

    compare(scenario, "fingerprint" if damage == "ledger" else "manifest")


@pytest.mark.parametrize("fail", [False, True])
def test_unknown_stored_policy(compare, fail):
    """Only a ledger makes an unknown storage policy relevant to cache reuse."""

    def scenario(root, patch):
        case, config, step, jobs = _start(root, patch, policy="skip", missing={"1"} if fail else ())
        document = step / "_cache" / "step.json"
        data = json.loads(document.read_bytes())
        data["on_failure"] = ["future-policy"]
        cache.write_json(document, data)
        assert recovery.execute(config, Action.RESUME) == 0
        assert jobs == (["1"] if fail else [])
        assert cache.load(step).on_failure == ("skip" if fail else ["future-policy"])
        return jobs, snapshot(case)

    compare(scenario, "cache")


@pytest.mark.parametrize(
    ("coords", "changed"),
    [([1, 9, 3], ["1"]), ([1, 2, 3, 4], ["3"]), ([1, 2], []), ([8, 2, 6, 4], ["0", "2", "3"])],
)
def test_changed_parent_set(compare, coords, changed):
    """Rebuild refuses a stamped mismatch, resume computes only changed or new rows."""

    def scenario(root, patch):
        case, config, step, jobs = _start(root, patch)
        _seeds(config.input, coords)
        before = snapshot(case)
        error = _refusal(config, Action.REBUILD_CACHE, CacheError)
        assert "different configuration" in error[2] and snapshot(case) == before
        assert recovery.execute(config, Action.RESUME) == 0
        assert jobs == changed
        rows = cache.load(step).results.structures
        assert [s.id for s in rows] == [str(i) for i in range(len(coords))]
        assert [s.atoms.positions[0, 0] for s in rows] == coords
        return jobs, error, snapshot(case)

    compare(scenario, "fingerprint", "rows")


def test_manifest_with_unpaired_surrogate_id(compare):
    """A damaged JSON ID makes only its row stale and keeps the cache error on rebuild."""

    def scenario(root, patch):
        case, config, step, jobs = _start(root, patch)
        cache.invalidate(step)
        manifest = cache.manifest_path(step)
        data = json.loads(manifest.read_bytes())
        data["files"][1]["id"] = chr(0xD800)
        manifest.write_text(json.dumps(data, ensure_ascii=True), encoding="utf-8")
        before = snapshot(case)
        error = _refusal(config, Action.REBUILD_CACHE, CacheError)
        assert error[1] == 7 and snapshot(case) == before and not jobs
        assert recovery.execute(config, Action.RESUME) == 0
        assert jobs == ["1"]
        return jobs, error, snapshot(case)

    compare(scenario, "rows")


@pytest.mark.parametrize("interrupt", ["before-stamp", "after-stamp", "after-sidecar"])
def test_interrupted_resume(compare, interrupt):
    """Interrupt one changed parent at a write boundary. Never adopt its old result."""

    def scenario(root, patch):
        case, config, step, jobs = _start(root, patch)
        _seeds(config.input, [1, 9, 3])
        manifest, write = cache.save_manifest, cache.write_tree_file

        def stamp(*args, **kwargs):
            assert (step / "1" / "attempt1" / "step1_1.out").is_file()
            if interrupt == "before-stamp":
                raise InterruptedError
            manifest(*args, **kwargs)
            if interrupt == "after-stamp":
                raise InterruptedError

        def commit(path, *args, **kwargs):
            if path.name == "step.json":
                raise InterruptedError
            write(path, *args, **kwargs)

        with patch.context() as fault, pytest.raises(InterruptedError):
            fault.setattr(cache, "save_manifest", stamp)
            fault.setattr(cache, "write_tree_file", commit)
            recovery.execute(config, Action.RESUME)
        if interrupt == "after-sidecar":
            with pytest.raises(CacheError):
                cache.load(step)
        partial = snapshot(case)
        for _ in range(2):
            assert recovery.execute(config, Action.RESUME) == 0
            assert jobs == ["1"]
            assert cache.load(step).results.structures[1].atoms.positions[0, 0] == 9
        return jobs, partial, snapshot(case)

    compare(scenario, "rows", "cache")


@pytest.mark.parametrize(("stored", "current"), list(product(["skip", "best", "stop"], repeat=2)))
def test_failure_policy_change(compare, stored, current):
    """Only pending failures or a change to persisted backfills justify a retry."""

    def scenario(root, patch):
        case, config, step, jobs = _start(root, patch, policy=stored, missing={"1"})
        edited = config.steps[0].model_copy(update={"on_failure": current})
        config = config.model_copy(update={"steps": [edited]})
        conflict = (stored == "best") != (current == "best")
        if conflict:
            before = snapshot(case)
            second = edited.model_copy(update={"step": 2})
            prefix = config.model_copy(update={"steps": [edited, second]})
            _refusal(prefix, Action.RERUN_ERRORS, NoUsableCacheError, target=2)
            assert snapshot(case) == before and not jobs
        if current == "stop":
            result = _refusal(config, Action.RESUME, ChemRefineError)
            assert "step 1 halted" in result[2]
        else:
            result = recovery.execute(config, Action.RESUME)
            assert result == 0
        assert jobs == (["1"] if current == "stop" or conflict else [])
        rows = cache.load(step).results.structures
        assert [s.id for s in rows] == (["0", "1", "2"] if current == "best" else ["0", "2"])
        if current == "best":
            assert rows[1].energy_hartree is None
        return jobs, result, snapshot(case)

    compare(scenario, "cache", "policy")


@pytest.mark.parametrize("change", [{"seed": 31}, {"target": "minimum"}])
def test_nms_search_and_criterion(compare, change):
    """A new search changes the displacements. A new criterion may reuse them."""

    def scenario(root, patch):
        case = replay.extract_case(replay.recording("conformers"), root)
        replay.relocate(case)
        config = load_config(case.config_path)
        goat, kick, _ = config.steps
        step = config.step_dir(kick)
        edited = kick.model_copy(update={"options": {**kick.options, **change}})
        config = config.model_copy(update={"steps": [goat, edited]})
        prior = cache.load_manifest_provenance(step)
        if "seed" in change:
            # A resume restamps the parent rows before resolving. At that point
            # old displacements must still carry the previous search identity.
            def interrupt(*args, **kwargs):
                raise InterruptedError

            with patch.context() as fault, pytest.raises(InterruptedError):
                fault.setattr(nms, "run_nms", interrupt)
                recovery.execute(config, Action.RESUME)
            partial = cache.load_manifest_provenance(step)
            assert partial.fingerprint != prior.fingerprint
            assert partial.search_key == prior.search_key
            result = _refusal(config, Action.REBUILD_NMS, CacheError)
            assert "different search settings" in result[2]
            assert cache.load_manifest_provenance(step) == partial
        else:
            result = recovery.execute(config, Action.REBUILD_NMS)
            assert result == 0
            updated = cache.load_manifest_provenance(step)
            assert updated.search_key == prior.search_key
            assert updated.fingerprint != prior.fingerprint
        return result, snapshot(case)

    compare(scenario, "search")


@pytest.mark.parametrize("after_save", [False, True])
def test_interrupted_repair_keeps_ledger(compare, after_save):
    """A repaired job is not forgotten until its cache write commits."""

    def scenario(root, patch):
        missing = {"1"}
        case, config, step, jobs = _start(root, patch, missing=missing)
        missing.clear()
        save = cache.save

        def interrupt(**kwargs):
            if after_save:
                save(**kwargs)
            raise InterruptedError

        with patch.context() as fault, pytest.raises(InterruptedError):
            fault.setattr(cache, "save", interrupt)
            recovery.execute(config, Action.RESUME)
        assert [r.structure_id for r in cache.load_failure_records(step)] == ["1"]
        assert len(cache.load(step).results.structures) == (3 if after_save else 2)
        assert jobs == ["1"]
        partial = snapshot(case)
        for _ in range(2):
            assert recovery.execute(config, Action.RESUME) == 0
            assert not cache.load_failure_records(step)
            assert [s.id for s in cache.load(step).results.structures] == ["0", "1", "2"]
            assert jobs == ["1"]
        return partial, snapshot(case)

    compare(scenario, "cache", "retry")


def test_unreadable_output_survives_recovery(compare):
    """An access failure cannot spend a second job or displace a finished output."""

    def scenario(root, patch):
        case, config, step, jobs = _start(root, patch)
        cache.invalidate(step)
        parse = FakeEngine.parse

        def denied(engine, inputs, ctx):
            _, path, sid = inputs.files[0]
            if sid == "1":
                raise PermissionError(13, "access denied", str(path))
            return parse(engine, inputs, ctx)

        with patch.context() as fault:
            fault.setattr(FakeEngine, "parse", denied)
            result = _refusal(config, Action.RESUME, ChemRefineError)
        assert "step 1 halted" in result[2]
        assert [r.kind.value for r in cache.load_failure_records(step)] == ["unreadable"]
        partial = snapshot(case)
        assert recovery.execute(config, Action.RESUME) == 0
        assert not jobs and not (step / "1" / "attempt1").exists()
        assert not cache.load_failure_records(step)
        return result, partial, snapshot(case)

    compare(scenario, "retry")
