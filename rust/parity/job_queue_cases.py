"""Compare batch and streaming lifecycle decisions under deliberately colliding job IDs."""

# ruff: noqa: S101 -- pytest assertions
from collections import Counter
from dataclasses import replace
from itertools import permutations

import pytest
import replay
from native_planner import NativePlanner
from replay_snapshot import snapshot
from test_lifecycle import _ctx, _Recorder, _StreamingRecorder, _struct

from chemrefine import _decisions, lifecycle
from chemrefine.errors import ChemRefineError
from chemrefine.state import FailureKind, JobBatch, PipelineState, StepInputs, StepResults


class _Batch(_Recorder):
    """Job x reuses its input path across retries. Only one scope fails it twice."""

    def __init__(self, fail_retry=False):
        bad = {"fan", "fan-2"} if fail_retry else {"fan"}
        super().__init__(unconverged=bad, fanout={"fan": 3})
        self.completions = []
        self.attempts = Counter()

    def parse(self, inputs, ctx):
        ((inp, _, sid),) = inputs.files
        assert inp.parent.parent == ctx.step_dir
        key = (ctx.step_dir.name, sid)
        self.completions.append(key)
        self.attempts[key] += 1
        assert self.attempts[key] <= 2, "an origin was retried twice"
        parsed = super().parse(inputs, ctx)
        if sid != "x":
            return parsed
        (row,) = parsed.structures
        ok = self.attempts[key] == 2 and ctx.step_dir.name != "fan-0"
        return StepResults((replace(row, converged=ok),))


class _Reverse(_Batch):
    submit_streaming = _StreamingRecorder.submit_streaming


class _Interleaved(_Batch):
    """Finish follow-ups immediately, even with earlier root jobs still outstanding."""

    def submit_streaming(self, inputs, ctx, sink):
        pending = list(inputs.files)
        while pending:
            job = pending.pop()
            self.submitted.append([job[2]])
            pending.extend(sink.on_complete(job))
        return JobBatch(jobs={})


def _verdict(successes, failures):
    return (
        [(s.id, s.parent_id, s.energy_hartree) for s in successes],
        [(f.sid, f.kind, f.best.id, f.best.parent_id) for f in failures],
    )


class _Rounds:
    def __init__(self, root):
        self.root = root
        self.asked = []
        self.results = {}

    def children_for(self, parent):
        assert lifecycle.succeeded(parent)
        self.asked.append(parent.id)
        if parent.id not in {"x", "fan-0", "fan-2"}:
            return None
        # The children of every parent have identical IDs, one shared with a root job.
        children = tuple(replace(_struct(), id=i, parent_id=parent.id) for i in ("x", "y"))
        return lifecycle.ChildRun(self.root / "rounds" / parent.id, children)

    def settled(self, owner, successes, failures):
        assert owner not in self.results
        self.results[owner] = _verdict(successes, failures)


def _check_rounds(engine, rounds, owners):
    assert set(rounds.results) == owners
    for owner in owners:
        assert engine.attempts[owner, "x"] == 2
        assert engine.attempts[owner, "y"] == 1
        assert (rounds.root / "rounds" / owner / "x" / "attempt1").is_dir()
        if owner == "fan-0":
            assert rounds.results[owner] == (
                [("y", owner, -1.0)],
                [("x", FailureKind.NOT_CONVERGED, "x", owner)],
            )
        else:
            assert rounds.results[owner] == ([("x", owner, -1.0), ("y", owner, -1.0)], [])


def _compare(root, scenario):
    """Check the public outcome and every file under independent Python and native runs."""

    def drive(label, planner):
        case = replay.ReplayCase(root / label, root / "unused")
        with _decisions.using(planner.recovery if planner else None):
            verdict = scenario(case.output_dir)
        return verdict, snapshot(case)

    expected = drive("reference", None)
    planner = NativePlanner()
    assert drive("native", planner) == expected
    return planner


@pytest.mark.parametrize("engine_type", [_Batch, _Reverse, _Interleaved])
@pytest.mark.parametrize("order", list(permutations(("x", "fan", "tail"))))
@pytest.mark.parametrize("fail_retry", [False, True])
def test_overlapping_child_and_root_retries(tmp_path, engine_type, order, fail_retry):
    """Each ledger emits manifest order, even when two rounds finish before a root job."""

    def scenario(root):
        parents = tuple(replace(_struct(), id=i, parent_id="seed") for i in order)
        ctx = replace(_ctx(root), prev_state=PipelineState(parents))
        engine = engine_type(fail_retry)
        rounds = _Rounds(root)
        result = _verdict(
            *lifecycle.run_with_retries(engine, ctx, engine.prepare(ctx), children=rounds)
        )
        fan = [("fan-0", "fan", -1.0), ("fan-1", "fan", -2.0)]
        failures = []
        if fail_retry:
            failures.append(("fan-2", FailureKind.NOT_CONVERGED, "fan-2", "fan"))
        else:
            fan.append(("fan-2", "fan", -1.0))
        expected = []
        for sid in order:
            expected.extend(fan if sid == "fan" else [(sid, "seed", -1.0)])
        assert result == (expected, failures)
        assert sorted(rounds.asked) == sorted(sid for sid, _, _ in expected)
        owners = {"x", "fan-0"} if fail_retry else {"x", "fan-0", "fan-2"}
        _check_rounds(engine, rounds, owners)
        assert engine.attempts["outputs", "x"] == 2
        assert engine.attempts["outputs", "fan-2"] == 1
        assert sum(map(len, engine.submitted)) == len(engine.completions) == 5 + 3 * len(owners)
        return result, engine.submitted, engine.completions, rounds.asked, rounds.results

    traces = Counter(_compare(tmp_path, scenario).decisions)
    scopes = 2 if fail_retry else 3
    assert traces["job-report"] == 5 + 3 * scopes
    assert traces["job-emit"] == 1 + scopes
    assert traces["register-round"] == scopes
    assert traces["retry-claim"] == 2 + scopes
    assert traces["child-round"] and traces["retry"]


@pytest.mark.parametrize("engine_type", [_Batch, _Reverse, _Interleaved])
@pytest.mark.parametrize("ids", [("tail", "tail"), ("x", "fan-0", "x", "fan-2")])
def test_recovered_parents_start_each_round_at_most_once(tmp_path, engine_type, ids):
    def scenario(root):
        parents = tuple(replace(_struct(), id=i) for i in ids)
        engine = engine_type()
        rounds = _Rounds(root)
        lifecycle.run_child_rounds(engine, _ctx(root), parents, rounds)
        # A declined parent did not start a round, so a later request is still eligible.
        assert rounds.asked == [i for n, i in enumerate(ids) if i == "tail" or i not in ids[:n]]
        owners = set(ids) - {"tail"}
        _check_rounds(engine, rounds, owners)
        assert len(engine.completions) == 3 * len(owners)
        if not owners:
            assert engine.submitted == []
        return engine.submitted, engine.completions, rounds.results

    assert "child-round" in _compare(tmp_path, scenario).decisions


def test_read_only_child_results_do_not_spend_another_retry(tmp_path):
    class RecordingBatch(_Batch):
        def prepare(self, ctx):
            inputs = super().prepare(ctx)
            if not self.completions:
                self.original = (inputs, ctx)
            return inputs

    def scenario(root):
        rounds = _Rounds(root)
        engine = RecordingBatch()
        parent = replace(_struct(), id="fan-0")
        lifecycle.run_child_rounds(engine, _ctx(root), (parent,), rounds)
        _check_rounds(engine, rounds, {parent.id})

        def files():
            return {
                p: (p.stat().st_ino, p.stat().st_mtime_ns) for p in root.rglob("*") if p.is_file()
            }

        before = files()
        # Parse the completed round with a fresh reader. Its remaining failed
        # child must not cause another write or another convergence retry.
        reader = _Batch()
        result = _verdict(*lifecycle.parse_with_failures(reader, *engine.original))
        assert result == rounds.results[parent.id]
        assert reader.submitted == [] and reader.completions == [("fan-0", "x"), ("fan-0", "y")]
        assert files() == before
        return result

    _compare(tmp_path, scenario)


@pytest.mark.parametrize("count", [0, 2])
def test_retry_preparation_error_is_not_another_submission(tmp_path, count):
    class BrokenRetry(_Batch):
        def prepare(self, ctx):
            inputs = super().prepare(ctx)
            return StepInputs(inputs.files * count) if self.completions else inputs

    def scenario(root):
        ctx = replace(_ctx(root), prev_state=PipelineState((replace(_struct(), id="x"),)))
        engine = BrokenRetry()
        with pytest.raises(ChemRefineError) as caught:
            lifecycle.run_with_retries(engine, ctx, engine.prepare(ctx))
        assert str(caught.value) == f"retry of x: expected one prepared job, got {count}"
        assert engine.submitted == [["x"]]
        # The failed scope already claimed x. A new invocation with the same
        # manifest, directory and planner still gets one attempt of its own.
        fresh = _Batch()
        successes, failures = lifecycle.run_with_retries(fresh, ctx, fresh.prepare(ctx))
        assert fresh.submitted == [["x"], ["x"]]
        assert [s.id for s in successes] == ["x"] and not failures
        return type(caught.value), caught.value.exit_code, str(caught.value)

    assert _compare(tmp_path, scenario).decisions.count("retry-claim") == 2


@pytest.mark.parametrize("child_scope", [False, True])
def test_a_dropped_completion_still_reports_the_missing_structure(tmp_path, child_scope):
    """A scheduler returning early must not emit a partial set or settle a child round."""

    class LostCompletion(_Batch):
        def submit_streaming(self, inputs, ctx, sink):
            self.submit(inputs, ctx)
            assert not sink.on_complete(inputs.files[-1])
            return JobBatch(jobs={})

    def scenario(root):
        engine = LostCompletion()
        rounds = _Rounds(root)
        ctx = replace(
            _ctx(root), prev_state=PipelineState((_struct(), replace(_struct(), id="tail")))
        )
        with pytest.raises(ChemRefineError) as caught:
            if child_scope:
                lifecycle.run_child_rounds(engine, ctx, (replace(_struct(), id="fan-0"),), rounds)
            else:
                lifecycle.run_with_retries(engine, ctx, engine.prepare(ctx))
        missing = "x" if child_scope else "0"
        assert str(caught.value) == f"structure {missing} was submitted but never reported"
        assert not rounds.results
        assert len(engine.submitted) == len(engine.completions) == 1
        return type(caught.value), caught.value.exit_code, str(caught.value)

    _compare(tmp_path, scenario)
