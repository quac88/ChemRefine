"""Drive the real queue with a deterministic stand-in for the host and scheduler."""

# ruff: noqa: S101 -- pytest assertions
from dataclasses import replace
from types import SimpleNamespace
from unittest.mock import Mock

import pytest
from native_planner import NativePlanner
from test_execution import _ctx, _FakeJobEngine, _Sink

from chemrefine import _decisions, slurm, throttle
from chemrefine.engines._execution import check_batch, run_batch
from chemrefine.errors import ChemRefineError, ConfigError, JobSubmissionError, ThrottleTimeoutError
from chemrefine.slurm import dispatch

_GRANTED = ("2", "GPU-549b-77", "MIG-GPU-a0/2/0")


def _compare(tmp_path, scenario):
    """Capture run_batch before the offline fixture redirects ordinary engine calls."""

    def drive(name, planner):
        with (
            pytest.MonkeyPatch.context() as patch,
            _decisions.using(planner.recovery if planner else None),
        ):
            patch.setenv("CUDA_VISIBLE_DEVICES", ", ".join(_GRANTED))
            patch.setattr(dispatch, "sbatch_available", lambda **kw: True)
            patch.setattr(dispatch, "_detected_devices", lambda: pytest.fail("GPU probe"))
            return scenario(tmp_path / name, patch)

    expected = drive("python", None)
    planner = NativePlanner()
    assert drive("native", planner) == expected
    return planner.decisions


@pytest.mark.parametrize("reap", ["oldest", "newest", "together"])
@pytest.mark.parametrize(
    ("mode", "layout", "gpu", "cores", "cap", "slots"),
    [
        ("local", (1, 1), 0, 1, 0, 1),
        ("local", (2, 3), 0, 17, 0, 2),
        ("local", (2, 3), 1, 17, None, 2),
        ("local", (1, 2), 1, 12, 1, 1),
        ("local", (1, 2), 1, 12, 2, 2),
        ("local", (1, 2), 1, 12, 8, 3),
        ("slurm", (2, 3), 0, 19, 0, 3),
        ("slurm", (2, 3), 2, 19, 5, 2),
        ("slurm", (2, 3), 2, 19, None, 3),
    ],
)
def test_queue_never_spends_an_occupied_slot(tmp_path, mode, layout, gpu, cores, cap, slots, reap):
    """Count actual outstanding submissions independently of the throttler."""

    def scenario(root, patch):
        engine = _FakeJobEngine()
        engine.gpu_count = gpu
        patch.setattr(engine, "slurm_layout", lambda ctx: layout)
        ctx = replace(
            _ctx(root, ids=tuple("0123456"), dispatch=mode, max_gpus=cap), max_cores=cores
        )
        if gpu > 1:
            (ctx.template_dir / "cuda.slurm.header").write_text(
                f"#!/bin/bash\n#SBATCH --gres=gpu:{gpu}\n", encoding="utf-8"
            )
        inputs = engine.prepare(ctx)
        # A retry reuses the input path; the returned batch must name its latest job.
        sink = _Sink({"0": (inputs.files[0],)})
        active, issued, polls = {}, [], []
        pin = mode == "local" and gpu > 0

        def submit(script, *, env, batch, dispatch):
            assert dispatch == mode
            assert (batch is None) == (mode == "local")
            if batch:
                assert slurm.load_leases(ctx.step_dir)[0].id == batch
            text = script.read_text()
            assert f"#SBATCH --ntasks={layout[0]}\n" in text
            assert f"#SBATCH --cpus-per-task={layout[1]}\n" in text
            if gpu:
                assert f"#SBATCH --gres=gpu:{gpu}\n" in text
            assert (len(active) + 1) * layout[0] * layout[1] <= cores
            if cap is not None:
                assert (len(active) + 1) * gpu <= cap
            device = None
            if pin:
                device = next(token for token in _GRANTED[:cap] if token not in active.values())
                assert env == {"CUDA_VISIBLE_DEVICES": device}
            else:
                assert env is None
            jid = f"local-{len(issued)}" if mode == "local" else str(100 + len(issued))
            active[jid] = device
            issued.append((script.stem, device, jid))
            return jid

        def poll(ids):
            assert tuple(ids) == tuple(active)
            assert set(ids) <= {lease.id for lease in slurm.load_leases(ctx.step_dir)}
            if len(issued) < len(inputs.files):
                assert len(ids) == slots
            done = set(ids) if reap == "together" else {ids[0 if reap == "oldest" else -1]}
            polls.append((tuple(ids), sorted(done)))
            for jid in done:
                del active[jid]
            return done

        patch.setattr(slurm, "submit", submit)
        patch.setattr(slurm, "finished_jobs", poll)
        patch.setattr(slurm, "terminate_local_jobs", Mock())
        batch = run_batch(engine, inputs, ctx, sink=sink)
        assert not active and not slurm.lease_path(ctx.step_dir).exists()
        assert max(len(ids) for ids, _ in polls) == slots
        assert [name for name, _, _ in issued] == [f"step1_{sid}" for sid in "01234560"]
        assert sorted(sink.seen) == sorted("01234560")
        assert {path.stem: jid for path, jid in batch.jobs.items()} == {
            name: jid for name, _, jid in issued
        }
        if pin:
            assert tuple(device for _, device, _ in issued[:slots]) == _GRANTED[:slots]
        return issued, polls, sink.seen

    trace = _compare(tmp_path, scenario)
    assert {"admission", "release"} <= set(trace)
    assert ("device" in trace) == (mode == "local" and gpu > 0)


@pytest.mark.parametrize("mode", ["local", "slurm"])
@pytest.mark.parametrize("fault", ["timeout", "interrupt", "submit", "lease", "sink"])
def test_queue_unwind_guards_running_work(tmp_path, mode, fault):
    """Local jobs are terminated on unwind. A scheduler batch remains discoverable."""

    def scenario(root, patch):
        engine = _FakeJobEngine()
        engine.gpu_count = 1
        ctx = replace(
            _ctx(root, ids=tuple("012"), dispatch=mode, max_gpus=2), job_timeout_seconds=1.0
        )
        inputs = engine.prepare(ctx)
        prefix = "local-" if mode == "local" else ""
        first, second = f"{prefix}11", f"{prefix}12"
        submit = Mock(
            side_effect=[first, JobSubmissionError("refused") if fault == "submit" else second]
        )
        terminate = Mock()
        sink = _Sink()
        clock = SimpleNamespace(
            monotonic=lambda: 0.0, sleep=lambda _: pytest.fail("unexpected sleep")
        )

        def poll(ids):
            assert tuple(ids) == (first, second)
            if fault == "interrupt":
                raise KeyboardInterrupt
            if fault == "timeout":
                clock.monotonic = lambda: 2.0
                return set()
            assert fault == "sink"
            return {second}

        if fault == "sink":
            patch.setattr(sink, "on_complete", Mock(side_effect=RuntimeError("parser failed")))
        if fault == "lease":
            # Failure after the scheduler accepted the job, before its ID was made durable.
            patch.setattr(slurm, "record_leases", Mock(side_effect=OSError("no space")))
        patch.setattr(throttle, "time", clock)
        patch.setattr(slurm, "submit", submit)
        patch.setattr(slurm, "finished_jobs", poll)
        patch.setattr(slurm, "terminate_local_jobs", terminate)
        error = {
            "timeout": ThrottleTimeoutError,
            "interrupt": KeyboardInterrupt,
            "submit": JobSubmissionError,
            "lease": OSError,
            "sink": RuntimeError,
        }[fault]
        with pytest.raises(error) as caught:
            run_batch(engine, inputs, ctx, sink=sink)
        counted = (first, second) if fault in {"interrupt", "timeout"} else (first,)
        terminate.assert_called_once_with(counted)
        leases = tuple(j.id for j in slurm.load_leases(ctx.step_dir))
        if mode == "local":
            assert not leases and not slurm.lease_path(ctx.step_dir).exists()
        else:
            assert leases[0] == submit.call_args_list[0].kwargs["batch"]
            leases = leases[1:]
            if fault == "lease":
                assert leases == ()
            else:
                assert set(counted) <= set(leases)
        exc = caught.value
        return type(exc), str(exc), getattr(exc, "exit_code", None), submit.call_count, leases

    assert "admission" in _compare(tmp_path, scenario)


@pytest.mark.parametrize(
    ("mode", "layout", "gpus", "max_gpus", "message"),
    [
        ("local", (3, 2), 0, None, "more than max_cores=4"),
        ("local", (1, 1), 1, 0, "budget is 0"),
        ("local", (1, 1), 2, 2, "pins one device"),
        ("slurm", (1, 1), 2, 1, "budget is 1"),
    ],
)
def test_invalid_demand_fails_before_any_submission(
    tmp_path, mode, layout, gpus, max_gpus, message
):
    def scenario(root, patch):
        engine = _FakeJobEngine()
        engine.gpu_count = gpus
        patch.setattr(engine, "slurm_layout", lambda ctx: layout)
        ctx = _ctx(root, max_gpus=max_gpus, dispatch=mode)
        with pytest.raises(ConfigError, match=message) as caught:
            run_batch(engine, engine.prepare(ctx), ctx)
        assert not slurm.lease_path(ctx.step_dir).exists()
        return str(caught.value), caught.value.exit_code

    _compare(tmp_path, scenario)


@pytest.mark.parametrize("mode", ["local", "slurm"])
def test_poll_without_progress_retains_the_slot_then_success_restarts_the_clock(tmp_path, mode):
    """Every job finishes inside its stall budget. Together they take much longer."""

    def scenario(root, patch):
        engine = _FakeJobEngine()
        engine.gpu_count = 1
        interval = 0.25 if mode == "local" else 10.0
        ctx = replace(
            _ctx(root, ids=tuple("0123"), dispatch=mode, max_gpus=1),
            job_timeout_seconds=interval * 1.5,
        )
        jobs = [f"local-{i}" if mode == "local" else str(100 + i) for i in range(4)]
        submit = Mock(side_effect=jobs)
        ticks = []
        polls = []

        def poll(ids):
            current = len(polls) // 2
            assert tuple(ids) == (jobs[current],)
            assert submit.call_count == current + 1
            polls.append(tuple(ids))
            return set() if len(polls) % 2 else set(ids)

        patch.setattr(
            throttle, "time", SimpleNamespace(monotonic=lambda: sum(ticks), sleep=ticks.append)
        )
        patch.setattr(slurm, "submit", submit)
        patch.setattr(slurm, "finished_jobs", poll)
        patch.setattr(slurm, "terminate_local_jobs", Mock())
        batch = run_batch(engine, engine.prepare(ctx), ctx)
        assert list(batch.jobs.values()) == jobs
        assert ticks == [interval] * len(jobs)
        assert len(polls) == 2 * len(jobs)
        assert not slurm.lease_path(ctx.step_dir).exists()
        return ticks, polls

    assert "release" in _compare(tmp_path, scenario)


@pytest.mark.parametrize("layout", [(0, 4), (2, 0), (-1, 4), (3, -2)])
def test_bad_layout_refuses_before_asking_for_gpus(tmp_path, layout):
    def scenario(root, patch):
        engine = _FakeJobEngine()
        patch.setattr(engine, "slurm_layout", lambda ctx: layout)
        patch.setattr(engine, "gpus", Mock(side_effect=AssertionError("asked for GPUs")))
        with pytest.raises(ChemRefineError, match="both must be at least 1") as caught:
            check_batch(engine, _ctx(root), local=True, gpu_budget=None)
        assert caught.value.exit_code == 1
        return str(caught.value)

    _compare(tmp_path, scenario)


@pytest.mark.parametrize("local, demand", [(True, 1), (True, 2), (False, 2)])
def test_unknown_gpu_bound_does_not_override_local_placement(tmp_path, local, demand):
    def scenario(root, _patch):
        engine = _FakeJobEngine()
        engine.gpu_count = demand
        ctx = _ctx(root)
        if local and demand > 1:
            with pytest.raises(ConfigError, match="pins one device") as caught:
                check_batch(engine, ctx, local=True, gpu_budget=None)
            return caught.value.exit_code, str(caught.value)
        shape = check_batch(engine, ctx, local=local, gpu_budget=None)
        assert shape.gpus == demand
        return shape

    _compare(tmp_path, scenario)


@pytest.mark.parametrize(
    ("cores", "ntasks", "threads", "max_gpus"),
    [
        (2**64 - 1, 2**32, 2**32, 1),  # each factor fits; the product exceeds the budget
        (2**64, 2**32, 2**32, 2),
        (2**80, 2**80, 1, 2),
        (1, 1, 1, 2**80),
    ],
)
def test_wide_python_counts_never_wrap_or_saturate(tmp_path, cores, ntasks, threads, max_gpus):
    """Exercise both admission and release, without allocating a job per budget unit."""

    def scenario(root, patch):
        engine = _FakeJobEngine()
        engine.gpu_count = 1
        patch.setattr(engine, "slurm_layout", lambda ctx: (ntasks, threads))
        ctx = replace(
            _ctx(root, ids=("0", "1"), dispatch="slurm", max_gpus=max_gpus), max_cores=cores
        )
        inputs = engine.prepare(ctx)
        submit = Mock(side_effect=["101", "102"])
        polls = []

        def finish(ids):
            polls.append(tuple(ids))
            return set(ids)

        patch.setattr(slurm, "submit", submit)
        patch.setattr(slurm, "finished_jobs", finish)
        patch.setattr(slurm, "terminate_local_jobs", Mock())
        if ntasks * threads > cores:
            with pytest.raises(ConfigError, match="more than max_cores") as caught:
                run_batch(engine, inputs, ctx)
            submit.assert_not_called()
            return caught.value.exit_code, str(caught.value)
        run_batch(engine, inputs, ctx)
        assert polls == [("101",), ("102",)]
        return polls

    _compare(tmp_path, scenario)
