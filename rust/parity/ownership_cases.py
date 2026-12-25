"""Check competing drivers, pending receipts and queue failures without launching jobs."""

# ruff: noqa: S101 -- regression assertions
import multiprocessing
import os
import socket
import subprocess
from concurrent.futures import ThreadPoolExecutor
from itertools import product
from random import Random
from threading import Event, Thread
from unittest.mock import Mock

import _chemrefine_planner_test as native
import fake_engine  # noqa: F401 -- register the offline test engine
import pytest
from native_planner import NativePlanner, rust_planner
from test_pipeline import _config, _dead_pid, _plant_leases, _write_lock

from chemrefine import _decisions, _ownership, pipeline, recovery, slurm
from chemrefine.errors import ChemRefineError, RunLockError
from chemrefine.slurm import dispatch


@pytest.mark.parametrize(
    "here,attempted,alive", list(product((True, False), (True, False), (None, False, True)))
)
def test_local_probes_are_never_accepted_as_proof_for_a_foreign_owner(here, attempted, alive):
    assert native.lock_v8(here, attempted, alive) is (here and not attempted and alive is False)
    assert native.local_lease_v8(here, alive) == (
        "foreign" if not here else "drained" if alive is False else "hold"
    )


def test_real_threads_and_reclaim_use_the_same_owner_decision(tmp_path):
    lock = _write_lock(tmp_path, host=socket.gethostname(), pid=_dead_pid())
    planner = NativePlanner()

    def compete():
        with (
            _decisions.using(planner.recovery),
            pytest.raises(RunLockError),
            pipeline.run_lock(tmp_path),
        ):
            pytest.fail("concurrent driver entered")

    with _decisions.using(planner.recovery), pipeline.run_lock(tmp_path):
        with ThreadPoolExecutor(max_workers=1) as pool:
            pool.submit(compete).result(timeout=15)
        with pipeline.run_lock(tmp_path):
            assert pipeline.lock_status(tmp_path).pid == os.getpid()
    assert planner.decisions.count("ownership") == 4
    assert not lock.exists()


@pytest.mark.parametrize("answer", [True, 1, None])
def test_bad_reclaim_cannot_overwrite_a_foreign_driver(tmp_path, monkeypatch, answer):
    lock = _write_lock(tmp_path, host="remote", pid=os.getpid())
    before = lock.stat().st_ino, lock.read_bytes()
    planner = NativePlanner()
    monkeypatch.setattr(native, "lock_v8", lambda *_: answer)
    with (
        _decisions.using(planner.recovery),
        pytest.raises(ChemRefineError, match="planner disagrees on Lock"),
        pipeline.run_lock(tmp_path),
    ):
        pytest.fail("wrongful reclaim")
    assert before == (lock.stat().st_ino, lock.read_bytes())


@pytest.mark.parametrize("job,alive", [("foreign", None), ("same", True), ("unknown", None)])
def test_an_unresolved_local_lease_blocks_even_run_before_invalidation(
    tmp_path, monkeypatch, job, alive
):
    cfg = _config(tmp_path)
    folder = cfg.step_dir(cfg.steps[0])
    lease = _plant_leases(
        folder,
        {
            "id": "local-3",
            "host": "foreign" if job == "foreign" else socket.gethostname(),
            "pid": 42,
        },
    )
    before = lease.read_bytes()
    probe = Mock(return_value=alive)
    monkeypatch.setattr(pipeline, "_pid_alive", probe)
    monkeypatch.setattr(recovery, "invalidate_step", lambda *_: pytest.fail("discarded"))
    with rust_planner() as planner, pytest.raises(RunLockError):
        recovery.execute(cfg, recovery.Action.RUN)
    assert probe.call_count == int(job != "foreign")
    assert planner.decisions.count("ownership") == 2
    assert lease.read_bytes() == before
    assert not (cfg.output_dir / pipeline.RUN_LOCK_NAME).exists()


@pytest.mark.parametrize("scenario", ["unavailable", "failure", "active", "drained"])
def test_lost_submission_receipt_is_resolved_by_the_name_tag(tmp_path, monkeypatch, scenario):
    cfg = _config(tmp_path)
    folder = cfg.step_dir(cfg.steps[0])
    tag = slurm.lease_batch(folder)
    lease = slurm.lease_path(folder)
    before = lease.read_bytes()
    queue = f"404_[1-5%2] late submission.{tag}\n" if scenario == "active" else "405 unrelated\n"
    result = Mock(return_value=subprocess.CompletedProcess([], 0, queue))
    if scenario == "failure":
        result.side_effect = subprocess.CalledProcessError(1, "squeue")
    monkeypatch.setattr(dispatch.subprocess, "run", result)
    monkeypatch.setattr(slurm, "scheduler_reachable", lambda: scenario != "unavailable")
    planner = NativePlanner()
    with _decisions.using(planner.recovery):
        if scenario in {"active", "failure"}:
            with pytest.raises(
                RunLockError, match="404" if scenario == "active" else "could not say"
            ):
                pipeline.require_no_live_jobs(cfg)
        else:
            pipeline.require_no_live_jobs(cfg)
    if scenario == "drained":
        assert not lease.exists()
    else:
        assert lease.read_bytes() == before
    if scenario == "unavailable":
        result.assert_not_called()
    else:
        result.assert_called_once()
        assert result.call_args.args[0] == ["squeue", "--noheader", "-o", "%i %j"]
    assert planner.decisions.count("ownership") >= 2


@pytest.mark.parametrize("seed", range(8))
def test_reordered_duplicate_array_rows_and_batch_tag_suffixes(monkeypatch, seed):
    rng = Random(seed)  # noqa: S311 -- repeatable queue observations
    run = Mock()
    monkeypatch.setattr(dispatch.subprocess, "run", run)
    planner = NativePlanner()
    for _ in range(125):
        names = ("job.cr1", "my job.cr2", "job.cr20", "jobcr1", "x.cr1x", "x", "")
        ids = ("1", "12", "12_[1-4%1]", "120", "1_4", "190_1", "88")
        queue = "".join(
            f"{rng.choice(ids)} {rng.choice(names)}\n" for _ in range(rng.randint(0, 22))
        )
        requested = rng.sample(["1", "12", "120", "19", "cr1", "cr2", "cr20"], k=rng.randint(1, 7))
        run.return_value = subprocess.CompletedProcess([], 0, queue)
        expected = slurm.poll_jobs(requested)
        with _decisions.using(planner.recovery):
            assert slurm.poll_jobs(requested) == expected
    assert planner.decisions.count("ownership") == 125


@pytest.mark.parametrize(
    "method,answer",
    [
        ("lease_update_v8", [False]),
        ("queue_rows_v8", ([0], [])),
        ("queue_rows_v8", ([], [False])),
        ("queue_fence_v8", "drained"),
    ],
)
def test_disagreement_keeps_all_lease_files_and_driver_data(tmp_path, monkeypatch, method, answer):
    cfg = _config(tmp_path)
    path = _plant_leases(cfg.step_dir(cfg.steps[0]), {"id": "12", "host": "node"})
    monkeypatch.setattr(slurm, "scheduler_reachable", lambda: True)
    monkeypatch.setattr(
        dispatch.subprocess, "run", Mock(return_value=subprocess.CompletedProcess([], 0, "12_7\n"))
    )
    monkeypatch.setattr(native, method, lambda *_: answer)
    monkeypatch.setattr(recovery, "invalidate_step", lambda *_: pytest.fail("unexpected discard"))
    before = path.stat().st_ino, path.read_bytes()
    with rust_planner(), pytest.raises(ChemRefineError, match="workflow planner"):
        recovery.execute(cfg, recovery.Action.RUN)
    assert before == (path.stat().st_ino, path.read_bytes())
    assert not (cfg.output_dir / pipeline.RUN_LOCK_NAME).exists()


def test_queue_failures_cannot_fabricate_progress_between_identical_rows():
    def poll(*_):
        return next(states)

    states = iter(
        [
            slurm.QueueState(frozenset(), None if row is None else frozenset({row}))
            for row in ("1_2", None, "1_2", "1_3")
        ]
        + [slurm.QueueState(frozenset({"1"}), frozenset())]
    )
    planner = NativePlanner()
    routes = []

    def observe(fact):
        assert isinstance(fact, _ownership.WaitState)
        routes.append(planner.recovery(fact))
        return routes[-1]

    with _decisions.using(observe):
        slurm.wait_for_jobs(["1"], poll_interval=0, poll=poll)
    assert routes == ["progress", "waiting", "waiting", "progress", "finished"]


def _competing_threads(directory, interrupt_claim, use_rust):
    """Stop one driver in its critical section, then simulate a process crash."""
    assert multiprocessing.parent_process() is not None
    held = Event()
    resume = Event()
    original = pipeline.io.remove_tree_file
    lock = directory / pipeline.RUN_LOCK_NAME

    def pause():
        held.set()
        assert resume.wait(timeout=30)

    def before_release(path):
        if ".claim." in path.name and interrupt_claim and not held.is_set():
            pause()
        original(path)

    def drive():
        with (
            _decisions.using(NativePlanner().recovery if use_rust else None),
            pipeline.run_lock(directory),
        ):
            if not interrupt_claim:
                pause()

    with pytest.MonkeyPatch.context() as patch:
        patch.setattr(pipeline.io, "remove_tree_file", before_release)
        thread = Thread(target=drive)
        thread.start()
        try:
            assert held.wait(timeout=15)
            before = lock.stat().st_ino, lock.read_bytes()
            with (
                _decisions.using(NativePlanner().recovery if use_rust else None),
                pytest.raises(RunLockError),
                pipeline.run_lock(directory),
            ):
                pytest.fail("a driver entered while another held a live claim")
            assert (lock.stat().st_ino, lock.read_bytes()) == before
            os._exit(73)
        finally:
            resume.set()
            thread.join(timeout=5)


@pytest.mark.parametrize("interrupt_claim", [True, False])
@pytest.mark.parametrize("use_rust", [True, False])
def test_competing_threads_die_before_release_and_the_other_planner_recovers(
    tmp_path, interrupt_claim, use_rust
):
    proc = multiprocessing.get_context("spawn").Process(
        target=_competing_threads, args=(tmp_path, interrupt_claim, use_rust)
    )
    proc.start()
    proc.join(timeout=45)
    if proc.is_alive():
        proc.kill()
        proc.join()
        pytest.fail("worker did not reach the interruption point")
    assert proc.exitcode == 73
    assert pipeline.lock_status(tmp_path).pid == proc.pid
    assert pipeline.lock_status(tmp_path).alive is False
    with (
        _decisions.using(None if use_rust else NativePlanner().recovery),
        pipeline.run_lock(tmp_path),
    ):
        assert pipeline.lock_status(tmp_path).pid == os.getpid()
    assert not pipeline.lock_status(tmp_path).held
