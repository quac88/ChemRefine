"""No competing driver or uncertain queue response may release a live owner."""

import os
from concurrent.futures import ThreadPoolExecutor
from datetime import UTC, datetime
from subprocess import CompletedProcess
from threading import Barrier, Event
from unittest.mock import Mock

import pytest
from test_pipeline import _config, _plant_leases, _write_lock

from chemrefine import _decisions, _ownership, pipeline, slurm
from chemrefine.errors import ChemRefineError, RunLockError
from chemrefine.slurm import dispatch


def test_another_thread_cannot_reenter_a_live_run(tmp_path):
    """A host application can drive two workflows in one process."""
    lock = tmp_path / pipeline.RUN_LOCK_NAME

    def contend():
        with pytest.raises(RunLockError), pipeline.run_lock(tmp_path):
            pytest.fail("a competing driver entered")

    with pipeline.run_lock(tmp_path), ThreadPoolExecutor(max_workers=4) as pool:
        before = lock.stat().st_ino, lock.read_bytes()
        for future in [pool.submit(contend) for _ in range(8)]:
            future.result(timeout=15)
        assert before == (lock.stat().st_ino, lock.read_bytes())
        with pipeline.run_lock(tmp_path):
            assert pipeline.lock_status(tmp_path).held
    assert list(tmp_path.iterdir()) == []
    assert lock not in pipeline._HELD and lock not in pipeline._THREADS


def test_simultaneous_threads_claim_once(tmp_path):
    """All contenders start before a driver reaches the link. The winner waits for all."""
    start, finish = Barrier(6, timeout=15), Barrier(6, timeout=15)

    def contend():
        start.wait()
        try:
            with pipeline.run_lock(tmp_path):
                finish.wait()
                return True
        except RunLockError:
            finish.wait()
            return False

    with ThreadPoolExecutor(max_workers=6) as pool:
        attempts = [pool.submit(contend) for _ in range(6)]
        assert sum(f.result(timeout=30) for f in attempts) == 1
    assert list(tmp_path.iterdir()) == []


def test_another_host_with_the_same_pid_keeps_its_linked_claim(tmp_path):
    """A driver paused after linking still has two names for its lock record."""
    lock = _write_lock(tmp_path, host="other-node", pid=os.getpid())
    original = lock.read_bytes()
    claim = pipeline._claim_path(lock, "claim")
    claim.hardlink_to(lock)
    with pytest.raises(RunLockError, match="other-node"), pipeline.run_lock(tmp_path):
        pytest.fail("a competing driver entered")
    assert claim.read_bytes() == lock.read_bytes() == original


def test_child_unwinding_an_inherited_context_cannot_release_parent_lock(tmp_path, monkeypatch):
    """Simulate a fork inside a run, followed by the child's exit from the with block."""
    lock = tmp_path / pipeline.RUN_LOCK_NAME
    parent = os.getpid()
    with pipeline.run_lock(tmp_path):
        original = lock.read_bytes()
        monkeypatch.setattr(os, "getpid", lambda: parent + 1)
    assert lock.read_bytes() == original


def test_queue_evidence_uses_exact_incoming_ordinals(monkeypatch):
    def observe(fact):
        assert isinstance(fact, _ownership.QueueRows)
        assert fact.requested == ("10", "12", "cr007")
        assert fact.rows == (("10_1", "a"), ("109", "b"), ("88", "late job.cr007"))
        return [1], [0, 2]

    run = Mock(return_value=CompletedProcess([], 0, "10_1 a\n109 b\n88 late job.cr007\n"))
    monkeypatch.setattr(dispatch.subprocess, "run", run)
    with _decisions.using(observe):
        poll = slurm.poll_jobs(["12", "10", "cr007"])
    assert poll.finished == frozenset({"12"}) and poll.rows == frozenset({"88", "10_1"})
    run.assert_called_once()


def test_refused_scheduler_lease_check_keeps_the_ledger(tmp_path, monkeypatch):
    config = _config(tmp_path)
    path = _plant_leases(config.step_dir(config.steps[0]), {"id": "cr007", "host": "node"})
    before = path.stat().st_ino, path.read_bytes()
    monkeypatch.setattr(slurm, "scheduler_reachable", lambda: True)
    monkeypatch.setattr(slurm, "poll_jobs", lambda *a, **k: slurm.QueueState(frozenset(), None))

    def disagree(fact):
        if isinstance(fact, _ownership.LeaseUpdate):
            return []
        assert fact == _ownership.QueueFence(True, False, False)
        return "drained"

    with _decisions.using(disagree), pytest.raises(ChemRefineError, match="QueueFence"):
        pipeline.require_no_live_jobs(config)
    assert before == (path.stat().st_ino, path.read_bytes())


def test_lease_receipt_and_cleanup_do_not_depend_on_a_planner(tmp_path):
    def broken(_fact):
        pytest.fail("lease receipts must survive a planner failure")

    with _decisions.using(broken):
        batch = slurm.lease_batch(tmp_path)
        slurm.record_leases(tmp_path, ("201", "local-1"), batch=batch)
        assert [lease.id for lease in slurm.load_leases(tmp_path)] == [batch, "201", "local-1"]
        slurm.release_leases(tmp_path, keep_slurm=True)
        assert [lease.id for lease in slurm.load_leases(tmp_path)] == [batch, "201"]
        slurm.release_leases(tmp_path)
        assert not slurm.lease_path(tmp_path).exists()


def test_old_driver_cannot_release_a_replacement_with_the_same_record(tmp_path, monkeypatch):
    """A manually removed lock can be taken anew before the original driver unwinds."""
    lock = tmp_path / pipeline.RUN_LOCK_NAME
    instant = datetime.now(UTC)
    monkeypatch.setattr(pipeline, "datetime", Mock(now=Mock(return_value=instant)))
    ready, done = Event(), Event()

    def replacement():
        with pipeline.run_lock(tmp_path):
            ready.set()
            assert done.wait(timeout=15)

    with ThreadPoolExecutor(max_workers=1) as pool:
        try:
            with pipeline.run_lock(tmp_path):
                first = lock.read_bytes()
                lock.unlink()
                worker = pool.submit(replacement)
                assert ready.wait(timeout=10)
                assert lock.read_bytes() == first
            assert lock.read_bytes() == first
        finally:
            done.set()
        worker.result(timeout=10)
    assert not lock.exists()
