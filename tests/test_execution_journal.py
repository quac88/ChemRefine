"""A durable run history must survive a missing, interrupted or repeated submission."""

from __future__ import annotations

import hashlib
import json
import signal
import sqlite3
import stat
import subprocess
import sys
import textwrap
from pathlib import Path
from unittest.mock import Mock

import pytest
from fake_engine import FakeEngine, leave_runlog
from test_execution import _ctx, _FakeJobEngine

from chemrefine import execution, pipeline, slurm
from chemrefine.config import Config, StepConfig
from chemrefine.engines import _execution
from chemrefine.errors import CacheError, OutputTreeError, RunLockError
from chemrefine.execution_history import history, reconcile
from chemrefine.recovery import Action, execute


def _config(root: Path) -> Config:
    """An inline workflow for exercising orchestration without scientific software."""
    seed = root / "seed.xyz"
    seed.write_text("1\nstart\nH 0 0 0\n")
    return Config(
        input=seed,
        output_dir=root / "outputs",
        dispatch="local",
        steps=[StepConfig(step=1, name="test", engine="fake")],
    )


def _start(root: Path, *, tasks=1):
    ctx = _ctx(root, ids=tuple(str(i) for i in range(tasks)))
    inputs = _FakeJobEngine().prepare(ctx)
    script = root / "script.slurm"
    script.write_text("PRIVATE contents of job script")
    return execution.intent(
        ctx,
        inputs.files,
        script,
        local=False,
        batch="cr1234567890",
        array=tasks > 1,
        ntasks=4,
        cpus_per_task=2,
        gpus=1,
        memory_mb=1234,
    ), inputs


def test_inline_cache_hits_and_explicit_new_runs_have_separate_history(tmp_path):
    config = _config(tmp_path)
    with execution.selected("desk"):
        assert execute(config, Action.RUN) == 0
    assert execute(config, Action.RESUME) == 0
    assert execute(config, Action.RERUN, "test") == 0
    pipeline.run(config)
    ids = history(config)
    runs = ids["runs"]
    assert len({r["run_id"] for r in runs}) == 4
    assert [r["action"] for r in runs] == ["pipeline", "rerun", "resume", "run"]
    assert [r["profile"] for r in runs] == [None, None, None, "desk"]
    assert [r["step_target"] for r in runs] == [None, 1, None, None]
    assert all(r["status"] == "completed" and r["attempt_count"] == 0 for r in runs)
    assert [r["steps"][0]["cache_hit"] for r in runs] == [True, False, True, False]
    assert all(r["steps"][0]["survivors"] == 1 for r in runs)
    assert len({r["config_sha256"] for r in runs}) == 1
    ledger = config.output_dir / execution.DATABASE
    assert stat.S_IMODE(ledger.stat().st_mode) == 0o600
    snap = (ledger.read_bytes(), ledger.stat().st_mtime_ns)
    assert history(config) == ids
    assert (ledger.read_bytes(), ledger.stat().st_mtime_ns) == snap


def test_task_receipts_survive_input_reuse_and_distinguish_copy_failure(tmp_path):
    config = _config(tmp_path)
    with pipeline.run_lock(config.output_dir), execution.recording(config, "run"):
        key, inputs = _start(tmp_path, tasks=2)
        assert history(config)["pending"][0]["attempt_id"] == key
        execution.accepted(key, "30", pid=None)
        assert history(config)["pending"][0]["job_id"] == "30"
        leave_runlog(inputs.files[0], exit_code=74, scratch_kept=True)
        execution.drained(["30"])
        key2, _ = _start(tmp_path)
        execution.accepted(key2, "30", pid=None)
        execution.drained(["30"])
    result = history(config)
    assert not result["pending"]
    attempts = history(config, run_id=result["runs"][0]["run_id"])["runs"][0]["attempts"]
    assert [a["attempt_id"] for a in attempts] == [key, key2]
    assert key != key2
    first = attempts[0]
    assert first["state"] == "drained" and first["is_array"] and first["task_count"] == 2
    assert first["ntasks"] == 4 and first["cpus_per_task"] == 2
    assert first["memory_mb"] == 1234 and first["gpus"] == 1
    assert first["tasks"][0]["structure_id"] == "0"
    assert first["tasks"][0]["exit_code"] == 74 and first["tasks"][0]["scratch_kept"]
    assert first["tasks"][1]["exit_code"] is None
    assert first["tasks"][0]["input_sha256"] == hashlib.sha256(b"fake input\n").hexdigest()
    assert "PRIVATE" not in json.dumps(attempts)
    assert b"PRIVATE" not in (config.output_dir / execution.DATABASE).read_bytes()


def test_driver_killed_after_commit_before_receipt_blocks_every_mutating_path(tmp_path):
    """A hard death bypasses all finally blocks, leaving the real lock and database."""
    config = _config(tmp_path)
    execute(config, Action.RUN)
    cache = config.step_dir(config.steps[0]) / "_cache" / "step.json"
    before = cache.read_bytes()
    code = textwrap.dedent("""
        import os, signal, sys
        from pathlib import Path
        from types import SimpleNamespace
        from chemrefine import execution,pipeline
        from chemrefine.config import Config,StepConfig
        root=Path(sys.argv[1])
        step=StepConfig(step=1,name='test',engine='fake')
        cfg=Config(output_dir=root/'outputs',steps=[step])
        with pipeline.run_lock(cfg.output_dir), execution.recording(cfg,'resume'):
            inp=root/'seed.xyz'
            execution.intent(SimpleNamespace(step_cfg=step),[(inp,inp,'first')],inp,
                local=True,batch=None,array=False,ntasks=1,cpus_per_task=1,gpus=0,memory_mb=None)
            os.kill(os.getpid(),signal.SIGKILL)
        """)
    child = subprocess.run([sys.executable, "-c", code, str(tmp_path)], timeout=30, check=False)
    assert child.returncode == -signal.SIGKILL
    snapshot = history(config)
    assert snapshot["runs"][0]["status"] == "interrupted"
    [unknown] = snapshot["pending"]
    assert unknown["state"] == "submitting"
    for operation in (Action.RUN, Action.RERUN, Action.RESUME):
        with pytest.raises(RunLockError, match=unknown["attempt_id"]):
            execute(config, operation)
        assert cache.read_bytes() == before
    # A renamed step cannot evade a record held at the output root.
    moved = config.model_copy(
        update={"steps": [StepConfig(step=1, name="different", engine="fake")]}
    )
    with pytest.raises(RunLockError):
        pipeline.run(moved)
    assert reconcile(config)["pending"] == [unknown]
    assert not reconcile(config, confirm_inactive=unknown["attempt_id"])["pending"]
    assert execute(config, Action.RESUME) == 0
    result = history(config)
    assert result["runs"][0]["steps"][0]["cache_hit"]
    assert result["runs"][1]["status"] == "interrupted"
    details = history(config, run_id=unknown["run_id"])["runs"][0]
    assert details["attempts"][0]["state"] == "confirmed_inactive"


def test_interruption_after_output_reparses_without_duplicate_submission(tmp_path, monkeypatch):
    config = _config(tmp_path)
    original = FakeEngine.submit
    calls = []

    def interrupted(self, inputs, ctx):
        calls.append(inputs)
        original(self, inputs, ctx)
        raise KeyboardInterrupt

    monkeypatch.setattr(FakeEngine, "submit", interrupted)
    with pytest.raises(KeyboardInterrupt):
        execute(config, Action.RUN)
    assert history(config)["runs"][0]["status"] == "interrupted"
    execute(config, Action.RESUME)
    assert len(calls) == 1
    assert history(config)["runs"][0]["status"] == "completed"


def test_local_scheduler_and_array_hooks_persist_receipts(tmp_path, monkeypatch):
    """Run a harmless local echo command; the scheduler and all array jobs are fakes."""
    config = _config(tmp_path)
    engine = _FakeJobEngine()
    with pipeline.run_lock(config.output_dir), execution.recording(config, "run"):
        ctx = _ctx(tmp_path, dispatch="local")
        _execution.run_batch(engine, engine.prepare(ctx), ctx)
        monkeypatch.setattr(slurm, "submit_array", Mock(return_value="456"))
        monkeypatch.setattr(slurm, "wait_for_jobs", Mock())
        monkeypatch.setattr(slurm, "dispatch_locally", lambda dispatch: False)
        ctx = _ctx(tmp_path, ids=("1", "2"), dispatch="slurm", slurm_array=True)
        _execution.run_batch(engine, engine.prepare(ctx), ctx)
    [run] = history(config)["runs"]
    local, array = history(config, run_id=run["run_id"])["runs"][0]["attempts"]
    assert local["local"] and local["pid"] > 0 and local["job_id"].startswith("local-")
    assert local["tasks"][0]["exit_code"] == 0
    assert array["job_id"] == "456" and array["is_array"]
    assert [task["structure_id"] for task in array["tasks"]] == ["1", "2"]
    assert local["state"] == array["state"] == "drained"


def test_rejected_or_mismatched_receipts_cannot_hide_an_attempt(tmp_path):
    config = _config(tmp_path)
    with pipeline.run_lock(config.output_dir), execution.recording(config, "run"):
        first, _ = _start(tmp_path)
        execution.accepted(first, "1000", pid=None)
        with pytest.raises(RunLockError):
            execution.accepted(first, "1001", pid=None)
        with pytest.raises(RunLockError):
            execution.drained(["wrong"])
        second, _ = _start(tmp_path)
        with pytest.raises(OutputTreeError):
            execution.accepted(second, "1000", pid=None)
    assert [a["state"] for a in history(config)["pending"]] == ["accepted", "submitting"]


def test_unreadable_input_stops_before_submission(tmp_path, monkeypatch):
    config = _config(tmp_path)
    with (
        pytest.raises(CacheError, match="fingerprint"),
        pipeline.run_lock(config.output_dir),
        execution.recording(config, "run"),
    ):
        ctx = _ctx(tmp_path, dispatch="local")
        engine = _FakeJobEngine()
        inputs = engine.prepare(ctx)
        inputs.files[0][0].unlink()
        submit = Mock(side_effect=AssertionError)
        monkeypatch.setattr(slurm, "submit", submit)
        _execution.run_batch(engine, inputs, ctx)
    submit.assert_not_called()
    assert history(config)["runs"][0]["status"] == "failed"


@pytest.mark.parametrize("problem", ["unknown", "link", "corrupt", "permission"])
def test_unknown_journal_stops_before_invalidating_outputs(tmp_path, problem, monkeypatch):
    config = _config(tmp_path)
    execute(config, Action.RUN)
    cache = config.step_dir(config.steps[0]) / "_cache" / "step.json"
    before = cache.read_bytes()
    file = config.output_dir / execution.DATABASE
    if problem == "link":
        (tmp_path / "other").hardlink_to(file)
    elif problem == "unknown":
        db = sqlite3.connect(file)
        db.execute("PRAGMA user_version=45")
        db.close()
    elif problem == "permission":
        orig = Path.lstat

        def denied(path):
            if path == file:
                raise PermissionError
            return orig(path)

        monkeypatch.setattr(Path, "lstat", denied)
    else:
        file.write_bytes(b"corrupt")
    with pytest.raises(CacheError):
        execute(config, Action.RUN)
    assert cache.read_bytes() == before
