"""Check durable submission boundaries using a fake scheduler and a recorded event order."""

from __future__ import annotations

from types import SimpleNamespace
from unittest.mock import Mock, call

import pytest
from test_execution import _ctx, _FakeJobEngine

from chemrefine import execution, slurm
from chemrefine.engines import _execution
from chemrefine.errors import JobSubmissionError, OutputTreeError
from chemrefine.slurm import dispatch, script


@pytest.fixture
def events(monkeypatch):
    """Observe every external action alongside each journal call and the completion sink."""
    log = Mock()
    log.intent.side_effect = ("a", "b", "c")
    log.finished_jobs.side_effect = set
    log.record_leases.side_effect = slurm.record_leases
    log.on_complete.return_value = ()
    monkeypatch.setattr(dispatch, "sbatch_available", lambda **_: True)
    for name in ("intent", "accepted", "drained"):
        monkeypatch.setattr(execution, name, getattr(log, name))
    for name in (
        "submit",
        "submit_array",
        "wait_for_jobs",
        "finished_jobs",
        "record_leases",
        "terminate_local_jobs",
    ):
        monkeypatch.setattr(slurm, name, getattr(log, name))
    return log


def test_streamed_retry_can_reuse_a_drained_id_and_input(tmp_path, events, monkeypatch):
    engine = _FakeJobEngine()
    engine.gpu_count = 1
    monkeypatch.setattr(engine, "slurm_layout", lambda ctx: (2, 2))
    monkeypatch.setattr(engine, "memory_mb", lambda ctx: 4000)
    ctx = _ctx(tmp_path, dispatch="local", max_gpus=1)
    inputs = engine.prepare(ctx)
    (job,) = inputs.files
    monkeypatch.setitem(dispatch._LOCAL_PROCS, "local-1", (SimpleNamespace(pid=91), None, None))
    events.submit.return_value = "local-1"
    events.on_complete.side_effect = [(job,), ()]
    _execution.run_batch(engine, inputs, ctx, sink=events)
    assert [event[0] for event in events.mock_calls] == [
        "intent",
        "submit",
        "accepted",
        "record_leases",
        "finished_jobs",
        "drained",
        "on_complete",
    ] * 2
    assert (
        events.intent.call_args_list
        == [
            call(
                ctx,
                [job],
                job[0].with_suffix(".slurm"),
                local=True,
                batch=None,
                array=False,
                ntasks=2,
                cpus_per_task=2,
                gpus=1,
                memory_mb=4000,
            )
        ]
        * 2
    )
    assert events.accepted.call_args_list == [
        call("a", "local-1", pid=91),
        call("b", "local-1", pid=91),
    ]
    assert events.drained.call_args_list == [call(("local-1",))] * 2


def test_each_array_chunk_and_followup_has_its_own_receipt(tmp_path, events, monkeypatch):
    engine = _FakeJobEngine()
    ctx = _ctx(tmp_path, ids=("0", "1", "2"), slurm_array=True, dispatch="slurm")
    inputs = engine.prepare(ctx)
    monkeypatch.setattr(script, "_MAX_ARRAY_SIZE", 2)
    events.submit_array.side_effect = ["201", "202", "201"]
    events.on_complete.side_effect = [inputs.files[:1], (), (), ()]
    _execution.run_batch(engine, inputs, ctx, sink=events)
    submission = ["intent", "submit_array", "accepted", "record_leases"]
    assert [event[0] for event in events.mock_calls] == (
        submission * 2
        + ["wait_for_jobs", "drained", "on_complete", "on_complete", "on_complete"]
        + submission
        + ["wait_for_jobs", "drained", "on_complete"]
    )
    for entry, submit, chunk in zip(
        events.intent.call_args_list,
        events.submit_array.call_args_list,
        (inputs.files[:2], inputs.files[2:], inputs.files[:1]),
        strict=True,
    ):
        assert entry.args == (ctx, chunk, submit.args[0])
        assert entry.kwargs["batch"] == submit.kwargs["batch"]
        assert entry.kwargs["array"] and not entry.kwargs["local"]
    assert events.accepted.call_args_list == [
        call("a", "201", pid=None),
        call("b", "202", pid=None),
        call("c", "201", pid=None),
    ]
    assert events.drained.call_args_list == [call(["201", "202"]), call(["201"])]


@pytest.mark.parametrize("array", [False, True])
def test_no_submission_if_intent_cannot_be_committed(tmp_path, events, array):
    engine = _FakeJobEngine()
    ctx = _ctx(tmp_path, dispatch="slurm", slurm_array=array)
    events.intent.side_effect = OutputTreeError("journal full")
    with pytest.raises(OutputTreeError, match="journal full"):
        _execution.run_batch(engine, engine.prepare(ctx), ctx, sink=events)
    events.submit.assert_not_called()
    events.submit_array.assert_not_called()
    events.accepted.assert_not_called()
    events.drained.assert_not_called()


def test_lost_scheduler_response_leaves_only_the_intent_and_the_batch_lease(tmp_path, events):
    engine = _FakeJobEngine()
    ctx = _ctx(tmp_path)
    events.submit.side_effect = JobSubmissionError("response lost")
    with pytest.raises(JobSubmissionError, match="response lost"):
        _execution.run_batch(engine, engine.prepare(ctx), ctx, sink=events)
    assert events.submit.call_args.kwargs["dispatch"] == "slurm"
    (tag,) = slurm.load_leases(ctx.step_dir)
    assert tag.id == events.intent.call_args.kwargs["batch"]
    events.accepted.assert_not_called()
    events.drained.assert_not_called()


def test_local_receipt_failure_unwinds_the_registered_job(tmp_path, events):
    engine = _FakeJobEngine()
    ctx = _ctx(tmp_path, dispatch="local")
    events.submit.return_value = "local-9"
    events.accepted.side_effect = OutputTreeError("no receipt")
    with pytest.raises(OutputTreeError, match="no receipt"):
        _execution.run_batch(engine, engine.prepare(ctx), ctx, sink=events)
    events.terminate_local_jobs.assert_called_once_with(("local-9",))
    events.record_leases.assert_not_called()
    events.drained.assert_not_called()


def test_all_reaped_jobs_are_drained_even_if_the_first_parse_fails(tmp_path, events):
    engine = _FakeJobEngine()
    ctx = _ctx(tmp_path, ids=("0", "1"), dispatch="slurm")
    events.submit.side_effect = ["41", "42"]
    events.on_complete.side_effect = RuntimeError("parse failure")
    with pytest.raises(RuntimeError, match="parse failure"):
        _execution.run_batch(engine, engine.prepare(ctx), ctx, sink=events)
    assert set(events.drained.call_args.args[0]) == {"41", "42"}
    events.drained.assert_called_once()
    events.on_complete.assert_called_once()
