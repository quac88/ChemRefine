"""Exercise whole-product recovery against independent temporary training trees."""

# ruff: noqa: S101 -- pytest assertions
import logging

import pytest
import replay
from native_planner import rust_planner
from replay_snapshot import snapshot
from test_step_artifact import _config, _product, _step_dir, _StubArtifactEngine

from chemrefine import cache, recovery
from chemrefine.engines.api import ENGINES
from chemrefine.errors import CacheError, JobFailureError
from chemrefine.recovery import Action


@pytest.mark.parametrize("action", [Action.RESUME, Action.REBUILD_CACHE])
@pytest.mark.parametrize(
    ("condition", "job"),
    [
        ("complete", {}),
        ("unverified", {"exit_code": None}),
        ("unverified", {"scratch_kept": True}),
        ("failed", {"exit_code": 3}),
        ("failed", {"produces": False}),
        ("mismatch", {}),
        ("unstamped", {}),
    ],
    ids=["complete", "no-log", "scratch", "bad-exit", "missing", "changed", "legacy"],
)
def test_artifact_recovery(tmp_path, monkeypatch, caplog, action, condition, job):
    """Only a resume may train again. An explicit rebuild may accept missing evidence."""
    rebuild = action is Action.REBUILD_CACHE

    def drive(root):
        root.mkdir()
        seed = root / "seed.xyz"
        seed.write_text("1\nseed\nH 0 0 0\n", encoding="utf-8")
        case = replay.ReplayCase(root, root / "captured_outputs")
        config = _config(root).model_copy(update={"input": seed})
        step = _step_dir(config)
        engine = _StubArtifactEngine(weights="original", **job)
        monkeypatch.setitem(ENGINES, engine.name, lambda: engine)
        if job:
            with pytest.raises(JobFailureError):
                recovery.execute(config, Action.RUN)
            assert not cache.has_results(step)
        else:
            assert recovery.execute(config, Action.RUN) == 0
            cache.invalidate(step)
        assert engine.submits == 1
        if condition == "unstamped":
            replay.forget_provenance(case)
        elif condition == "mismatch":
            config = _config(root, options={"epochs": 2}).model_copy(update={"input": seed})

        engine = _StubArtifactEngine(weights="replacement")
        caplog.clear()
        before = snapshot(case)
        error = None
        if (rebuild and condition == "mismatch") or (not rebuild and condition == "unstamped"):
            error = CacheError
        elif rebuild and condition == "failed":
            error = JobFailureError
        if error:
            with pytest.raises(error) as caught:
                recovery.execute(config, action)
            result = (caught.value.exit_code, str(caught.value).replace(str(root), "<case>"))
            assert snapshot(case) == before
        else:
            result = recovery.execute(config, action)
            assert result == 0 and cache.has_results(step)

        warnings = [
            r.getMessage().replace(str(root), "<case>")
            for r in caplog.records
            if r.name == "chemrefine.step" and r.levelno == logging.WARNING
        ]
        if condition == "unverified":
            reason = "on this command's word" if rebuild else "running the job again"
            assert any(reason in message for message in warnings)
        rerun = not rebuild and condition in {"unverified", "failed", "mismatch"}
        assert engine.submits == int(rerun)
        after = snapshot(case)

        # A legacy tree must be explicitly stamped before resume can trust the product.
        if condition == "unstamped":
            if error:
                assert recovery.execute(config, Action.REBUILD_CACHE) == 0
            assert cache.load_manifest_provenance(step).fingerprint
            cache.invalidate(step)
        assert recovery.execute(config, Action.RESUME) == 0
        replaced = condition in {"failed", "mismatch"} or rerun
        assert _product(config) == ("replacement" if replaced else "original")
        assert recovery.execute(config, Action.RESUME) == 0
        assert engine.submits == int(replaced)
        return result, warnings, after, snapshot(case)

    baseline = drive(tmp_path / "python")
    with rust_planner() as planner:
        assert drive(tmp_path / "rust") == baseline
    assert "artifact-stamp" in planner.decisions
    assert "product" in planner.decisions
