"""Read and reconcile real journals without probing a live process group or queue."""

from __future__ import annotations

import json
import os
from types import SimpleNamespace
from unittest.mock import Mock, call

import pytest
from test_execution import _ctx

from chemrefine import execution, execution_history, job_log, pipeline, slurm
from chemrefine.config import Config
from chemrefine.errors import CacheError, ConfigError, RunLockError
from chemrefine.execution_history import guard, history, reconcile
from chemrefine.step import StepMode, StepOutcome

_HOST = "PRIVATE-host"
_NS = "PRIVATE-namespace"
_BATCH = "cr0123456789"
_UNKNOWN = "f" * 32


@pytest.fixture
def case(tmp_path, monkeypatch):
    """Use one real config and isolated tree. Only the external witnesses are doubles."""
    ctx = _ctx(tmp_path, ids=("parent-B", "parent-A"))
    ctx.step_dir.mkdir(parents=True)
    cfg = Config(output_dir=ctx.step_dir.parent, steps=[ctx.step_cfg], max_cores=8, max_gpus=1)
    script = ctx.step_dir / "prepared.sh"
    script.write_text("PRIVATE-script")
    jobs = []
    for seed in ctx.prev_state.structures:
        path = ctx.step_dir / f"{seed.id}.inp"
        path.write_text(f"PRIVATE-{seed.id}")
        jobs.append((path, path.with_suffix(".out"), seed.id))
    probes = Mock()
    probes.host.return_value = _HOST
    probes.namespace.return_value = _NS
    probes.reachable.return_value = True
    probes.query.side_effect = AssertionError("unexpected scheduler poll")
    probes.killpg.side_effect = AssertionError("unexpected group probe")
    monkeypatch.setattr(execution_history.socket, "gethostname", probes.host)
    monkeypatch.setattr(slurm, "pid_namespace", probes.namespace)
    monkeypatch.setattr(slurm, "scheduler_reachable", probes.reachable)
    monkeypatch.setattr(slurm, "poll_jobs", probes.query)
    monkeypatch.setattr(execution_history.os, "killpg", probes.killpg)
    return SimpleNamespace(config=cfg, ctx=ctx, script=script, jobs=jobs, probes=probes)


def _attempt(case, *, local=True, receipt=True, pid=3401, job=None, batch=_BATCH):
    """Write an ordered intent and optionally its receipt inside the caller's recording."""
    key = execution.intent(
        case.ctx,
        case.jobs[:1] if local else case.jobs,
        case.script,
        local=local,
        batch=None if local else batch,
        array=not local,
        ntasks=2,
        cpus_per_task=3,
        gpus=1,
        memory_mb=512,
    )
    assert key is not None
    if receipt:
        execution.accepted(key, job or ("local-1" if local else "800"), pid=pid if local else None)
    return key


def _one(case, **kwargs):
    with execution.recording(case.config, "resume"):
        return _attempt(case, **kwargs)


def _details(case):
    run_id = history(case.config)["runs"][0]["run_id"]
    return history(case.config, run_id=run_id)["runs"][0]["attempts"]


def _queue(case, *, finished, rows):
    case.probes.query.side_effect = None
    case.probes.query.return_value = slurm.QueueState(
        frozenset(finished), None if rows is None else frozenset(rows)
    )


def test_legacy_tree_and_bad_ids_do_not_create_a_journal(case):
    config = case.config
    expected = {"schema": "chemrefine.executions/1", "runs": [], "pending": [], "truncated": False}
    assert history(config) == expected
    assert reconcile(config) == expected
    with pytest.raises(ConfigError, match="Unknown execution ID"):
        history(config, run_id=_UNKNOWN)
    with pytest.raises(ConfigError, match="No pending"):
        reconcile(config, confirm_inactive=_UNKNOWN)
    invalid_ids: tuple[object, ...] = ("not-an-id", "a" * 31, "x" * 32, False, 1, [])
    for invalid in invalid_ids:
        with pytest.raises(ConfigError, match="32-character"):
            reconcile(config, confirm_inactive=invalid)
    assert not (config.output_dir / execution.DATABASE).exists()


@pytest.mark.parametrize("bad", [0, 101, True, 2.5, "1"])
def test_limit_is_a_bounded_integer(case, bad):
    with pytest.raises(ConfigError, match="between 1 and 100"):
        history(case.config, limit=bad)


def test_listing_is_newest_first_pending_is_global_and_details_are_ordered(case, monkeypatch):
    cfg = case.config
    with execution.selected("desk"), execution.recording(cfg, "rerun", target=1):
        unfinished = _attempt(case, receipt=False)
        array = _attempt(case, local=False)
        monkeypatch.setattr(
            job_log, "read_footer", Mock(side_effect=[job_log.Footer(7, True), None])
        )
        execution.drained(["800"])
        outcome = StepOutcome(state=case.ctx.prev_state, cache_hit=True)
        execution.step_finished(case.ctx.step_cfg, StepMode.RESUME, outcome)
    with execution.recording(cfg, "resume"):
        pass

    short = history(cfg, limit=1)
    assert short["truncated"] and len(short["runs"]) == 1
    latest = short["runs"][0]
    assert latest["action"] == "resume" and latest["attempt_count"] == 0
    assert "attempts" not in latest and latest["profile"] is None
    older = short["pending"][0]
    assert older["attempt_id"] == unfinished and older["state"] == "submitting"
    assert older["local"] is True and older["is_array"] is False
    assert older["job_id"] is None and older["accepted_at"] is None
    assert history(cfg, run_id=latest["run_id"])["pending"] == [older]

    full = history(cfg, limit=100)
    assert not full["truncated"] and full["runs"][1]["run_id"] == older["run_id"]
    report = history(cfg, run_id=older["run_id"])
    assert "PRIVATE" not in json.dumps(report) and str(cfg.output_dir) not in json.dumps(report)
    (run,) = report["runs"]
    assert run["status"] == "completed" and run["profile"] == "desk"
    assert run["step_target"] == 1 and run["attempt_count"] == 2
    assert (run["max_cores"], run["max_gpus"]) == (8, 1)
    (step,) = run["steps"]
    assert step["step"] == 1 and step["mode"] == "resume" and step["cache_hit"] is True
    assert step["survivors"] == 2
    first, second = run["attempts"]
    assert [first["attempt_id"], second["attempt_id"]] == [unfinished, array]
    assert second["state"] == "drained" and second["is_array"] is True
    assert second["job_id"] == "800" and second["batch"] == _BATCH
    assert [second[k] for k in ("task_count", "ntasks", "cpus_per_task", "gpus", "memory_mb")] == [
        2,
        2,
        3,
        1,
        512,
    ]
    assert [
        (t["task_index"], t["structure_id"], t["exit_code"], t["scratch_kept"])
        for t in second["tasks"]
    ] == [(0, "parent-B", 7, 1), (1, "parent-A", None, None)]
    assert len({t["input_sha256"] for t in second["tasks"]}) == 2
    case.probes.killpg.assert_not_called()
    case.probes.query.assert_not_called()


def test_running_status_is_derived_from_matching_live_lock_without_editing_db(case, monkeypatch):
    lock = Mock()
    monkeypatch.setattr(pipeline, "lock_status", lock)
    with execution.recording(case.config, "run"):
        for held, pid, host, alive, status in (
            (False, None, None, None, "interrupted"),
            (True, os.getpid() + 1, _HOST, True, "unknown"),
            (True, os.getpid(), "other", None, "unknown"),
            (True, os.getpid(), _HOST, None, "unknown"),
            (True, os.getpid(), _HOST, True, "running"),
        ):
            lock.return_value = pipeline.LockStatus(held, host, pid, None, alive)
            row = history(case.config)["runs"][0]
            assert row["status"] == status and row["ended_at"] is None
            assert "driver_pid" not in row and "host" not in row
    assert history(case.config)["runs"][0]["status"] == "completed"


@pytest.mark.parametrize("exit_type", [KeyboardInterrupt, RuntimeError])
def test_recorded_interruption_and_failure_remain_visible_after_driver_exits(case, exit_type):
    with pytest.raises(exit_type), execution.recording(case.config, "resume"):
        _attempt(case, receipt=False)
        raise exit_type
    run = history(case.config)["runs"][0]
    assert run["status"] == ("interrupted" if exit_type is KeyboardInterrupt else "failed")
    assert run["ended_at"] is not None


@pytest.mark.parametrize(
    "conflict", ["host", "namespace", "unknown_ns", "no-pid", "zero-pid", "intent"]
)
def test_local_probe_needs_a_receipt_and_matching_host_and_namespace(case, conflict):
    pid = {"no-pid": None, "zero-pid": 0}.get(conflict, 3401)
    key = _one(case, pid=pid, receipt=conflict != "intent")
    if conflict == "host":
        case.probes.host.return_value = "another"
    elif conflict in {"namespace", "unknown_ns"}:
        case.probes.namespace.return_value = None if conflict == "unknown_ns" else "pid:[other]"
    assert reconcile(case.config)["pending"][0]["attempt_id"] == key
    with pytest.raises(RunLockError, match=key):
        guard(case.config)
    with pytest.raises(ConfigError, match="No pending"):
        reconcile(case.config, confirm_inactive=_UNKNOWN)
    assert reconcile(case.config, confirm_inactive=key)["pending"] == []
    assert _details(case)[0]["state"] == "confirmed_inactive"
    case.probes.killpg.assert_not_called()
    case.probes.reachable.assert_not_called()


@pytest.mark.parametrize("failure", [OSError, OverflowError])
def test_failed_local_probe_leaves_work_unresolved(case, failure):
    key = _one(case)
    case.probes.killpg.side_effect = failure
    assert reconcile(case.config)["pending"][0]["attempt_id"] == key
    case.probes.killpg.assert_called_once_with(3401, 0)


@pytest.mark.parametrize("alive", [None, PermissionError])
def test_active_local_group_blocks_confirmation_and_rolls_back_all_transitions(case, alive):
    with execution.recording(case.config, "run"):
        first = _attempt(case)
        second = _attempt(case, pid=3402, job="local-2")
    case.probes.killpg.side_effect = [ProcessLookupError, alive]
    with pytest.raises(RunLockError, match="still active"):
        reconcile(case.config, confirm_inactive=second)
    assert [a["attempt_id"] for a in history(case.config)["pending"]] == [first, second]
    assert case.probes.killpg.call_args_list == [call(3401, 0), call(3402, 0)]
    case.probes.killpg.side_effect = ProcessLookupError
    guard(case.config)
    details = _details(case)
    assert all(a["state"] == "inactive" and a["ended_at"] is not None for a in details)


@pytest.mark.parametrize("active", ["tag", "id"])
def test_queue_needs_both_tag_and_job_id_to_clear_one_attempt(case, active):
    key = _one(case, local=False)
    _queue(case, finished=["800" if active == "tag" else _BATCH], rows=["800_2"])
    with pytest.raises(RunLockError, match="still active"):
        reconcile(case.config, confirm_inactive=key)
    case.probes.query.assert_called_once_with(("800", _BATCH), every_account=True)
    _queue(case, finished=["800", _BATCH], rows=[])
    assert not reconcile(case.config)["pending"]
    assert _details(case)[0]["state"] == "inactive"


def test_missing_receipt_stays_pending_even_after_tag_disappears(case):
    key = _one(case, local=False, receipt=False)
    _queue(case, finished=[], rows=["800"])
    with pytest.raises(RunLockError, match="still active"):
        reconcile(case.config, confirm_inactive=key)
    _queue(case, finished=[_BATCH], rows=[])
    assert reconcile(case.config)["pending"][0]["attempt_id"] == key
    assert not reconcile(case.config, confirm_inactive=key)["pending"]
    assert _details(case)[0]["state"] == "confirmed_inactive"


@pytest.mark.parametrize("condition", ["unreachable", "failed", "foreign"])
def test_queue_unknown_keeps_the_scheduler_receipt_until_explicit_confirmation(case, condition):
    key = _one(case, local=False)
    if condition == "unreachable":
        case.probes.reachable.return_value = False
    elif condition == "failed":
        _queue(case, finished=["800", _BATCH], rows=None)
    else:
        case.probes.host.return_value = "foreign"
    assert reconcile(case.config)["pending"][0]["attempt_id"] == key
    assert reconcile(case.config, confirm_inactive=key)["pending"] == []
    assert case.probes.query.call_count == (2 if condition == "failed" else 0)


def test_single_account_wide_poll_never_reconciles_another_hosts_attempt(case):
    foreign = _one(case, local=False)
    case.probes.host.return_value = "second-host"
    with execution.recording(case.config, "run"):
        _attempt(case, local=False, job="801")
        _attempt(case, local=False, job="802")
    _queue(case, finished=["801", "802", _BATCH], rows=[])
    assert [a["attempt_id"] for a in reconcile(case.config)["pending"]] == [foreign]
    case.probes.query.assert_called_once_with(("801", "802", _BATCH), every_account=True)


@pytest.mark.parametrize(
    ("receipt", "mutation"),
    [
        (False, "UPDATE attempts SET attempt_id='bad-id'"),
        (False, "UPDATE attempts SET pid=1234"),
        (False, "UPDATE attempts SET job_id='1234'"),
        (False, "UPDATE attempts SET accepted_at=1"),
        (True, "UPDATE attempts SET accepted_at=NULL"),
        (True, "UPDATE attempts SET job_id='  '"),
        (True, "UPDATE attempts SET job_id=x'00'"),
        (True, "UPDATE attempts SET batch=NULL"),
        (True, "UPDATE attempts SET batch=x'00'"),
        (True, "UPDATE attempts SET state='inactive'"),
        (True, "UPDATE attempts SET ended_at=1"),
        (True, "UPDATE runs SET host=''"),
    ],
)
def test_malformed_pending_attempt_cannot_be_cleared_even_with_confirmation(
    case, receipt, mutation
):
    key = _one(case, local=not receipt, receipt=receipt)
    with execution.database(case.config.output_dir) as db:
        assert db is not None
        db.execute("PRAGMA foreign_keys=OFF")
        with execution.transaction(db):
            db.execute(mutation)
    for check in (history, guard, lambda cfg: reconcile(cfg, confirm_inactive=key)):
        with pytest.raises(CacheError, match="Invalid pending"):
            check(case.config)
    case.probes.query.assert_not_called()
    case.probes.killpg.assert_not_called()


def test_query_errors_cannot_be_misinterpreted_as_empty_history(case):
    _one(case)
    with execution.database(case.config.output_dir) as db:
        assert db is not None
        with execution.transaction(db):
            db.execute("ALTER TABLE attempts RENAME COLUMN memory_mb TO missing_column")
    with pytest.raises(CacheError, match="Cannot read execution history"):
        history(case.config)
    with pytest.raises(CacheError, match="Cannot verify pending submissions"):
        reconcile(case.config)
