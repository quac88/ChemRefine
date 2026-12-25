"""Check scheduler arithmetic and fail closed on contradictory planner answers."""

# ruff: noqa: S101 -- pytest assertions
from itertools import product
from random import Random
from unittest.mock import Mock

import _chemrefine_planner_test as native
import pytest
from native_planner import NativePlanner
from test_execution import _ctx, _FakeJobEngine

from chemrefine import _decisions, slurm, throttle
from chemrefine.engines._execution import run_batch
from chemrefine.errors import ChemRefineError
from chemrefine.slurm import dispatch

MAX = 2**64 - 1


def test_array_concurrency_matches_unbounded_arithmetic():
    for cores, per_job, limit, gpus, count in product(
        (0, 1, 7, 8, 15, 16, 64, MAX),
        (0, 1, 2, 8, MAX),
        (None, 0, 1, 3, 16, MAX),
        (0, 1, 2, MAX),
        (0, 1, 2, 3, 1000, MAX),
    ):
        slots = cores // per_job if per_job else 0
        if limit is not None and gpus:
            slots = min(slots, limit // gpus)
        if not count or not slots:
            with pytest.raises(ValueError):
                native.array_wave_v5((per_job, gpus), cores, limit, count)
            continue
        width, share = native.array_wave_v5((per_job, gpus), cores, limit, count)
        assert width == min(slots, count) and share == slots // width
        assert 1 <= width * share * per_job <= cores
        assert limit is None or width * share * gpus <= limit


@pytest.mark.parametrize("seed", range(8))
def test_randomized_charges_polling_and_device_reuse(seed):
    """Exercise replacements, reordered completions and simultaneous CPU and GPU demand."""
    rng = Random(seed)  # noqa: S311 -- reproducible scheduler histories
    devices = ("GPU-z", "MIG-b/3/2", "7", "legacy-" + chr(0xDC80))
    t = throttle.Throttler(max_cores=16, gpus=throttle.GpuBudget(4, devices))
    active = {}
    planner = NativePlanner()
    with _decisions.using(planner.recovery):
        for _ in range(250):
            cpu, gpu = rng.randint(1, 9), rng.randint(0, 1)
            used = {v[1] for v in active.values() if v[1] is not None}
            free = [token for token in devices if token not in used]
            can_start = sum(v[0] for v in active.values()) + cpu <= 16 and gpu <= len(free)
            assert t.has_room(cpu, gpus_needed=gpu) is can_start
            if can_start:
                jid = str(rng.randrange(10))
                pin = t.assign_device() if gpu else None
                if gpu:
                    assert pin == free[0]
                t.register(jid, cpu, gpus=gpu, device=pin)
                active[jid] = (cpu, pin)
            else:
                done = set(rng.sample(list(active), rng.randint(1, len(active))))
                assert t.wait_for_completion(finished=lambda _, done=done: done) == tuple(done)
                for jid in done:
                    del active[jid]
            assert t.active_jobs == tuple(active)
            assert t.cores_in_use == sum(v[0] for v in active.values()) <= 16
            assert t.gpus_in_use == sum(v[1] is not None for v in active.values()) <= 4
    assert {"admission", "device", "release"} <= set(planner.decisions)


@pytest.mark.parametrize("finished", [[b"a", b"a"], [b"b"], [b"a", b"b"]])
def test_invalid_receipt_does_not_release_a_slot(finished):
    with pytest.raises(ValueError):
        native.release_v5([(b"a", (1, 0))], finished)


@pytest.mark.parametrize("answer", [[], [(True, 1)], [(1, True)], [(2, 0)], [(1, 1), (1, 1)]])
def test_release_disagreement_does_not_partially_reap(monkeypatch, answer):
    t = throttle.Throttler(max_cores=2, gpus=throttle.GpuBudget(1, ("MIG-3",)))
    t.register("a", 1, gpus=1, device="MIG-3")
    t.register("b", 1)
    monkeypatch.setattr(native, "release_v5", lambda *_: answer)
    with (
        _decisions.using(NativePlanner().recovery),
        pytest.raises(ChemRefineError, match="Release"),
    ):
        t.wait_for_completion(finished=lambda _: {"a"})
    assert t.active_jobs == ("a", "b")
    assert (t.cores_in_use, t.gpus_in_use) == (2, 1)
    with pytest.raises(RuntimeError, match="no free GPU"):
        t.assign_device()


@pytest.mark.parametrize(
    ("method", "answer"),
    [
        ("layout_v5", "gpus"),
        ("admission_v5", 1),
        ("admission_v5", False),
        ("device_v5", False),
        ("device_v5", 1),
        ("array_wave_v5", (True, 1)),
        ("array_wave_v5", (1, 0)),
        ("array_wave_v5", (2, 1)),
    ],
)
def test_disagreement_before_submission_spends_no_jobs(tmp_path, monkeypatch, method, answer):
    engine = _FakeJobEngine()
    engine.gpu_count = 1
    array = method == "array_wave_v5"
    ctx = _ctx(tmp_path, slurm_array=array, dispatch="slurm" if array else "local", max_gpus=1)
    monkeypatch.setenv("CUDA_VISIBLE_DEVICES", "GPU-3")
    monkeypatch.setattr(dispatch, "sbatch_available", lambda **kw: True)
    launch = Mock(side_effect=AssertionError("unauthorized submission"))
    monkeypatch.setattr(slurm, "submit", launch)
    monkeypatch.setattr(slurm, "submit_array", launch)
    monkeypatch.setattr(native, method, lambda *_: answer)
    with (
        _decisions.using(NativePlanner().recovery),
        pytest.raises(ChemRefineError, match="planner"),
    ):
        run_batch(engine, engine.prepare(ctx), ctx)
    launch.assert_not_called()
    assert not slurm.lease_path(ctx.step_dir).exists()


@pytest.mark.parametrize("local", [True, False])
def test_planner_failure_with_an_active_job_keeps_cleanup_evidence(tmp_path, monkeypatch, local):
    engine = _FakeJobEngine()
    ctx = _ctx(tmp_path, ids=("0", "1"), dispatch="local" if local else "slurm")
    monkeypatch.setattr(dispatch, "sbatch_available", lambda **kw: True)
    job_id = "local-123" if local else "123"
    launch = Mock(return_value=job_id)
    cleanup = Mock()
    monkeypatch.setattr(slurm, "submit", launch)
    monkeypatch.setattr(slurm, "terminate_local_jobs", cleanup)
    monkeypatch.setattr(native, "admission_v5", Mock(side_effect=[True, ValueError("fault")]))
    with (
        _decisions.using(NativePlanner().recovery),
        pytest.raises(ChemRefineError, match="Admission"),
    ):
        run_batch(engine, engine.prepare(ctx), ctx)
    launch.assert_called_once()
    cleanup.assert_called_once_with((job_id,))
    leases = slurm.load_leases(ctx.step_dir)
    if local:
        assert not leases
    else:
        assert [lease.id for lease in leases] == [launch.call_args.kwargs["batch"], "123"]
