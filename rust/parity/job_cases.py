"""Exercise private job accounting, concurrent callbacks and faulty native decisions."""

# ruff: noqa: S101 -- pytest assertions
import gc
from concurrent.futures import ThreadPoolExecutor
from dataclasses import replace
from random import Random
from threading import Event
from unittest.mock import Mock

import _chemrefine_planner_test as native
import pytest
from native_planner import NativePlanner
from test_lifecycle import _ctx, _h, _Recorder

from chemrefine import _decisions as d
from chemrefine import attempts, cache, lifecycle
from chemrefine.errors import ChemRefineError
from chemrefine.state import Failure, FailureKind, JobBatch, PipelineState


@pytest.mark.parametrize("seed", range(8))
def test_lifecycle_against_event_history(seed):
    """A restart forgets an entire origin. A retry replaces just its failure."""
    rng = Random(seed)  # noqa: S311 -- deterministic event histories for regression tests
    manifest = [b"0", b"5-3", b"5", b"5-3", b"5_m1_neg", b"\xed\xa0\x80"]
    jobs = native.jobs_v4(manifest, True)
    histories = {}
    claimed = set()
    for _ in range(200):
        sid = rng.choice(manifest)
        event = rng.randrange(5)
        if event == 0:
            assert jobs.restart(sid) is (histories.pop(sid, None) is not None)
        elif event == 1:
            assert jobs.claim(sid) is (sid not in claimed)
            claimed.add(sid)
        else:
            flags = [
                (rng.choice([True, False]), rng.choice([True, False]))
                for _ in range(rng.randrange(6))
            ]
            failed = rng.choice([True, False])
            history = histories.setdefault(sid, [])
            start = sum(len(frames) for frames, _ in history)
            assert jobs.report(sid, flags, failed) == start
            history.append((flags, failed))
        assert jobs.spent(sid) is (sid in claimed)
        expected = []
        for origin in manifest:
            if origin not in histories:
                expected.append(None)
                continue
            history = histories[origin]
            all_frames = [frame for frames, _ in history for frame in frames]
            expected.append(
                ([i for i, frame in enumerate(all_frames) if not any(frame)], history[-1][1])
            )
        assert jobs.emit() == expected


def test_simultaneous_first_reports_do_not_replace_a_live_ledger(monkeypatch):
    planner = NativePlanner()
    scope = d.JobScope(("x", "y"), True)
    waiting, release = Event(), Event()
    make = native.jobs_v4

    def delayed(*args):
        if not waiting.is_set():
            waiting.set()
            assert release.wait(10)
        return make(*args)

    monkeypatch.setattr(native, "jobs_v4", delayed)

    def report(sid):
        return planner.recovery(d.JobReport(scope, sid, ((False, False),), False))

    with ThreadPoolExecutor(max_workers=1) as pool:
        future = pool.submit(report, "x")
        try:
            assert waiting.wait(10)
            assert report("y") == 0
        finally:
            release.set()
        assert future.result(timeout=10) == 0
    assert planner.recovery(d.JobEmit(scope)) == [([0], False), ([0], False)]


def test_worker_callbacks_preserve_the_submitting_scope(tmp_path):
    """A worker thread has no inherited planner and must not retain one after a callback."""

    class Workers(_Recorder):
        def submit_streaming(self, inputs, ctx, sink):
            def finish(job):
                with d.using(None):
                    follow = sink.on_complete(job)
                    assert d.current() is None
                    return follow

            with ThreadPoolExecutor(max_workers=2) as pool:
                pending = inputs.files
                while pending:
                    self.submitted.append([job[2] for job in pending])
                    pending = tuple(
                        child for result in pool.map(finish, pending) for child in result
                    )
            return JobBatch(jobs={})

    planner = NativePlanner()
    engine = Workers({"1", "2"})
    ctx = replace(_ctx(tmp_path), prev_state=PipelineState(_h("0", "1", "2")))
    with d.using(planner.recovery):
        good, bad = lifecycle.run_with_retries(engine, ctx, engine.prepare(ctx))
    assert [s.id for s in good] == ["0", "1", "2"] and not bad
    assert engine.submitted == [["0", "1", "2"], ["1", "2"]]
    assert planner.decisions.count("job-report") == 5
    assert planner.decisions.count("retry-claim") == 2
    gc.collect()
    assert not planner._ledgers


@pytest.mark.parametrize("method,answer", [("spent", True), ("claim", False), ("claim", 1)])
def test_disagreement_cannot_archive_or_retry(tmp_path, monkeypatch, method, answer):
    engine = _Recorder({"0"})
    ctx = replace(_ctx(tmp_path), prev_state=PipelineState(_h("0")))
    archive = Mock(side_effect=AssertionError("unexpected archive"))
    monkeypatch.setattr(attempts, "archive_previous", archive)
    jobs = Mock(wraps=native.jobs_v4([b"0"], True))
    getattr(jobs, method).return_value = answer
    monkeypatch.setattr(native, "jobs_v4", lambda *_: jobs)
    with d.using(NativePlanner().recovery), pytest.raises(ChemRefineError, match="JobAction"):
        lifecycle.run_with_retries(engine, ctx, engine.prepare(ctx))
    archive.assert_not_called()
    assert engine.submitted == [["0"]]


@pytest.mark.parametrize("rows", [[], [None], [([False], False)], [([0], 0)], [([1], False)]])
def test_invalid_emission_cannot_select_a_different_frame(tmp_path, monkeypatch, rows):
    engine = _Recorder(set())
    ctx = replace(_ctx(tmp_path), prev_state=PipelineState(_h("0")))
    jobs = Mock(wraps=native.jobs_v4([b"0"], False))
    jobs.emit.return_value = rows
    monkeypatch.setattr(native, "jobs_v4", lambda *_: jobs)
    with d.using(NativePlanner().recovery), pytest.raises(ChemRefineError, match="JobEmit"):
        lifecycle.parse_with_failures(engine, engine.prepare(ctx), ctx)


def test_read_only_reparse_refuses_a_native_write(tmp_path, monkeypatch):
    engine = _Recorder(set())
    ctx = replace(_ctx(tmp_path), prev_state=PipelineState(_h("0")))
    jobs = native.jobs_v4([b"0"], True)
    monkeypatch.setattr(native, "jobs_v4", lambda *_: jobs)
    writer = Mock(side_effect=AssertionError("unexpected record write"))
    monkeypatch.setattr(cache, "save_result_records", writer)
    with d.using(NativePlanner().recovery), pytest.raises(ChemRefineError, match="JobWrite"):
        lifecycle.parse_with_failures(engine, engine.prepare(ctx), ctx)
    writer.assert_not_called()


@pytest.mark.parametrize("suffix", ["-1", "00", "0a", "٢", "1.0"])
def test_binding_rejects_unnormalized_frame_numbers(suffix):
    with pytest.raises(ValueError):
        native.parent_order_v4([b"seed"], [(b"child", b"seed", suffix)])


@pytest.mark.parametrize("bad", [[], [1, 0], [0, 0], [False, 1], [0, True], [-1, 1]])
def test_a_bad_permutation_cannot_reorder_the_cache(monkeypatch, bad):
    parents = PipelineState(_h("a", "b"))
    monkeypatch.setattr(native, "parent_order_v4", lambda *_: bad)
    with d.using(NativePlanner().recovery), pytest.raises(ChemRefineError, match="ParentOrder"):
        lifecycle._in_parent_order(parents.structures, parents)


@pytest.mark.parametrize("bad", [[], [1], [0, 0], [False]])
def test_a_bad_batch_retry_cannot_archive_or_submit(tmp_path, monkeypatch, bad):
    engine = _Recorder(set())
    (seed,) = _h("0")
    ctx = replace(_ctx(tmp_path), prev_state=PipelineState((seed,)))
    failed = [
        Failure("0", FailureKind.NOT_CONVERGED, seed),
        Failure("1", FailureKind.UNREADABLE, None),
    ]
    archive = Mock(side_effect=AssertionError("unexpected archive"))
    monkeypatch.setattr(attempts, "archive_previous", archive)
    monkeypatch.setattr(native, "batch_retries_v4", lambda *_: bad)
    with d.using(NativePlanner().recovery), pytest.raises(ChemRefineError, match="BatchRetry"):
        lifecycle.retry_unconverged(engine, ctx, [], failed)
    archive.assert_not_called()
    assert not engine.submitted


def test_obsolete_result_cannot_be_reused_on_restart(tmp_path, monkeypatch):
    engine = _Recorder(set())
    ctx = replace(_ctx(tmp_path), prev_state=PipelineState(_h("0")))
    jobs = Mock(wraps=native.jobs_v4([b"0"], True))
    jobs.restart.return_value = False
    monkeypatch.setattr(native, "jobs_v4", lambda *_: jobs)
    inputs = engine.prepare(ctx)
    with d.using(NativePlanner().recovery), pytest.raises(ChemRefineError, match="JobAction"):
        lifecycle.resubmit_unusable(engine, ctx, inputs, stale={"0"})
    assert not engine.submitted
