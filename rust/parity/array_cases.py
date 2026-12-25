"""Exercise both planners through real array scripts, manifests, leases and queue polling."""

# ruff: noqa: S101 -- pytest assertions
import re
import subprocess
from dataclasses import replace
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import Mock

import _chemrefine_planner_test as native
import pytest
from native_planner import NativePlanner
from test_execution import _ctx, _FakeJobEngine, _ledger_full_from, _Sink

from chemrefine import _decisions, slurm, throttle
from chemrefine.engines import _execution
from chemrefine.engines._execution import run_batch
from chemrefine.errors import (
    ChemRefineError,
    JobSubmissionError,
    OutputTreeError,
    ThrottleTimeoutError,
)
from chemrefine.slurm import dispatch, script
from chemrefine.state import StepInputs


class _Scheduler:
    """Accept array commands and show one busy poll before each wave drains."""

    def __init__(self, ctx, shape, fault):
        self.ctx = ctx
        self.shape = shape
        self.fault = fault
        self.now = 0
        self.polls = 0
        self.calls = []
        self.active = {}
        self.waves = []
        self.mapping = {}
        self.tags = []

    def sleep(self, seconds):
        self.now += seconds
        assert self.now < 1000, "stuck polling the fake scheduler"

    def leases(self):
        return [lease.id for lease in slurm.load_leases(self.ctx.step_dir)]

    def run(self, argv, **_):
        tag, *ids = self.leases()
        if argv[0] == "sbatch":
            assert self.polls == 0, "a new array started while the preceding wave was draining"
            if self.active:
                assert ids == list(self.active), "lease each receipt before the next submission"
            assert f"--job-name={Path(argv[-2]).stem}.{tag}" in argv
            self.tags.append(tag)
            match = re.fullmatch(r"--array=0-(\d+)%(\d+)", argv[-3])
            assert match
            tasks, limit = int(match[1]) + 1, int(match[2])
            ranks, threads, gpus = self.shape
            body = Path(argv[-2]).read_text(encoding="utf-8")
            assert f"#SBATCH --ntasks={ranks}\n" in body
            assert f"#SBATCH --cpus-per-task={threads}\n" in body
            if gpus:
                assert f"#SBATCH --gres=gpu:{gpus}\n" in body
            manifest = Path(argv[-1]).read_text(encoding="utf-8").splitlines()
            assert len(manifest) == tasks
            job_id = str(1001 + len(self.calls))
            self.calls.append((tasks, limit))
            for line in manifest:
                inp, out, sid = line.split("\t")
                assert Path(inp).stem == Path(out).stem == sid
                self.mapping[Path(inp)] = job_id
            self.active[job_id] = limit
            assert limit >= 1
            assert sum(self.active.values()) * ranks * threads <= self.ctx.max_cores
            if self.ctx.max_gpus is not None:
                assert sum(self.active.values()) * gpus <= self.ctx.max_gpus
            if self.fault == "submission" and job_id == "1004":
                # The job may have been accepted despite the missing receipt.
                return subprocess.CompletedProcess(argv, 0, "missing receipt")
            return subprocess.CompletedProcess(argv, 0, f"{job_id};test-cluster")

        assert argv[0] == "squeue"
        assert ids == list(self.active), "the lease must cover exactly this wave and its tag"
        self.polls += 1
        if len(self.waves) == 1 and self.fault == "interrupt":
            raise KeyboardInterrupt
        if self.fault == "transient" and self.polls == 1:
            raise subprocess.CalledProcessError(1, argv)
        if self.polls <= (2 if self.fault == "transient" else 1) or (
            len(self.waves) == 1 and self.fault == "stall"
        ):
            # An earlier parent has gone, but the last still has a pending task.
            return subprocess.CompletedProcess(argv, 0, f"{ids[-1]}_[0]\n")
        self.waves.append(tuple(self.active.values()))
        self.active.clear()
        self.polls = 0
        return subprocess.CompletedProcess(argv, 0, "")


def _drive(root, count, *, shape=(2, 4, 0), cores=16, gpus=None, fault=None, retries=0):
    ranks, threads, gpu_demand = shape
    engine = _FakeJobEngine()
    engine.slurm_layout = lambda ctx: (ranks, threads)
    engine.gpu_count = gpu_demand
    ctx = replace(
        _ctx(root, dispatch="slurm", slurm_array=True, max_gpus=gpus),
        max_cores=cores,
        job_timeout_seconds=25,
    )
    ctx.step_dir.mkdir(parents=True)
    if gpu_demand:
        (ctx.template_dir / "cuda.slurm.header").write_text(
            f"#!/bin/bash\n#SBATCH --gres=gpu:{gpu_demand}\n", encoding="utf-8"
        )
    files = tuple(
        (ctx.step_dir / f"{i}.inp", ctx.step_dir / f"{i}.out", str(i)) for i in range(count)
    )
    scheduler = _Scheduler(ctx, shape, fault)

    class Sink(_Sink):
        def on_complete(self, job):
            if len(self.seen) in (0, count):
                assert not scheduler.active and len(scheduler.mapping) == count
                assert not scheduler.leases(), "callbacks must run after the batch drains"
            return super().on_complete(job)

    sink = Sink({job[2]: (job,) for job in files[:retries]})
    clock = SimpleNamespace(monotonic=lambda: scheduler.now, sleep=scheduler.sleep)
    commands = SimpleNamespace(run=scheduler.run, CalledProcessError=subprocess.CalledProcessError)
    with pytest.MonkeyPatch.context() as patch:
        # The offline fixture blocks submission. Restore the real Python wrappers
        # only inside this context, with every OS command replaced by the fake.
        patch.setattr(dispatch, "subprocess", commands)
        patch.setattr(dispatch, "time", clock)
        patch.setattr(throttle, "time", clock)
        patch.setattr(dispatch, "sbatch_available", lambda **kw: True)
        patch.setattr(slurm, "submit_array", dispatch.submit_array)
        patch.setattr(_execution, "run_batch", run_batch)
        if retries or fault:
            patch.setattr(script, "_MAX_ARRAY_SIZE", 2)
        if fault == "lease":
            patch.setattr(Path, "replace", _ledger_full_from("1004"))
        error = {
            "submission": JobSubmissionError,
            "lease": OutputTreeError,
            "stall": ThrottleTimeoutError,
            "interrupt": KeyboardInterrupt,
            "planner": ChemRefineError,
        }.get(fault)
        if error:
            with pytest.raises(error) as exc:
                run_batch(engine, StepInputs(files), ctx, sink=sink)
            assert not sink.seen
            assert scheduler.waves == [(1, 1)]
            assert len(set(scheduler.tags)) == 1
            if fault == "planner":
                assert len(scheduler.calls) == 2, "an unauthorized wave reached sbatch"
                assert not scheduler.active
                assert scheduler.leases()[0] == scheduler.tags[0]
                return exc.value.exit_code
            assert len(scheduler.calls) == 4
            ids = ["1003"] if fault in {"submission", "lease"} else ["1003", "1004"]
            assert scheduler.leases() == [scheduler.tags[-1], *ids]
            return (
                type(exc.value),
                getattr(exc.value, "exit_code", None),
                str(exc.value).replace(str(root), "<root>"),
            )
        batch = run_batch(engine, StepInputs(files), ctx, sink=sink)

    assert not scheduler.active
    assert not slurm.lease_path(ctx.step_dir).exists()
    assert sink.seen == [job[2] for job in files + files[:retries]]
    assert batch.jobs == scheduler.mapping
    assert set(batch.jobs) == {job[0] for job in files}
    assert len(set(scheduler.tags)) == bool(count) + bool(retries)
    return scheduler.waves, scheduler.calls, [batch.jobs[job[0]] for job in files]


def _compare(root, count, *, planned=None, **kwargs):
    with _decisions.using(None):
        expected = _drive(root / "python", count, **kwargs)
    planner = NativePlanner()
    with _decisions.using(planner.recovery):
        assert _drive(root / "rust", count, **kwargs) == expected
    # A failed wave was planned but never drained.
    assert planner.decisions.count("array-plan") == (
        len(expected[0]) if planned is None else planned
    )
    return expected


@pytest.mark.parametrize(
    ("count", "cores", "waves"),
    [
        (0, 16, []),
        (1, 8, [(1,)]),
        (999, 16, [(2,)]),
        (1000, 16, [(2,)]),
        (1001, 16, [(1, 1)]),
        (2000, 16, [(1, 1)]),
        (2001, 16, [(1, 1), (2,)]),
        (2500, 512, [(21, 21, 21)]),
        (3001, 15, [(1,)] * 4),
        (4001, 23, [(1, 1), (1, 1), (2,)]),
        (5001, 32, [(1, 1, 1, 1), (2, 2)]),
    ],
)
def test_array_boundaries(tmp_path, count, cores, waves):
    actual, calls, mapping = _compare(tmp_path, count, cores=cores)
    assert actual == waves
    assert [tasks for tasks, _ in calls] == [
        min(1000, count - start) for start in range(0, count, 1000)
    ]
    assert mapping == [str(1001 + i // 1000) for i in range(count)]


@pytest.mark.parametrize(
    ("shape", "gpus", "expected"),
    [
        ((1, 2, 0), 0, [(10, 10, 10)]),
        ((1, 2, 1), None, [(10, 10, 10)]),
        ((1, 2, 1), 1, [(1,), (1,), (1,)]),
        ((1, 2, 1), 5, [(1, 1, 1)]),
        ((2, 2, 2), 5, [(1, 1), (2,)]),
        ((2, 2, 2), 16, [(2, 2, 2)]),
        ((4, 8, 1), 12, [(1, 1), (2,)]),
    ],
)
def test_explicit_gpu_budget_also_constrains_arrays(tmp_path, shape, gpus, expected):
    waves, _, _ = _compare(tmp_path, 2001, cores=64, shape=shape, gpus=gpus)
    assert waves == expected


def test_followups_drain_and_keep_the_latest_job_ids(tmp_path):
    waves, _, mapping = _compare(tmp_path, 9, retries=5, fault="transient")
    assert waves == [(1, 1), (1, 1), (2,), (1, 1), (2,)]
    assert mapping == ["1006", "1006", "1007", "1007", "1008", "1003", "1004", "1004", "1005"]


@pytest.mark.parametrize("fault", ["submission", "lease", "stall", "interrupt"])
def test_interruption_after_a_drained_wave_preserves_the_live_leases(tmp_path, fault):
    _compare(tmp_path, 11, fault=fault, planned=2)


@pytest.mark.parametrize("answer", [(2, True), (0, 1), (2, 2), (3, 1), None])
def test_invalid_next_wave_cannot_submit_again(tmp_path, monkeypatch, answer):
    """A malformed decision after the first wait must not replay work through Python."""
    planner = NativePlanner()
    decide = Mock(side_effect=[(2, 1), answer])
    monkeypatch.setattr(native, "array_wave_v5", decide)
    with _decisions.using(planner.recovery):
        assert _drive(tmp_path, 11, fault="planner") == 1
    assert decide.call_count == 2
