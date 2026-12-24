"""Check per-job result accounting against the original batch recovery paths."""

# ruff: noqa: S101 -- pytest assertions
import errno
from dataclasses import replace

import pytest
from job_queue_cases import _compare
from test_lifecycle import _ctx, _FanOut, _h, _Recorder

from chemrefine import cache, lifecycle
from chemrefine.errors import ChemRefineError
from chemrefine.state import FailureKind, PipelineState, StepInputs, StepResults


class _Mixed(_Recorder):
    """A crashed fan-out, an unconverged sibling and a protected output."""

    def parse(self, inputs, ctx):
        ((_, out, sid),) = inputs.files
        if sid == "8":
            raise PermissionError(errno.EACCES, "permission denied", str(out))
        parsed = super().parse(inputs, ctx)
        if sid == "5" and self.parses[sid] == 1:
            # A fresh calculation will replace the two good frames as well as the bad.
            self.fanout[sid] = 2
            *good, last = parsed.structures
            return StepResults((*good, replace(last, terminated_normally=False)))
        return parsed


@pytest.mark.parametrize("retry_fails", [False, True])
@pytest.mark.parametrize("policy", ["stop", "skip", "best"])
def test_whole_job_replacement_and_frame_retry(tmp_path, retry_fails, policy):
    """A retry preserves siblings. An unreadable output must never trigger a resubmission."""

    def exercise(root):
        parents = PipelineState(_h("9", "2", "5", "8"))
        cfg = _ctx(root).step_cfg.model_copy(update={"on_failure": policy})
        ctx = replace(_ctx(root), step_cfg=cfg, prev_state=parents)
        engine = _Mixed({"2", "2-2"} if retry_fails else {"2"}, fanout={"2": 3, "5": 3})
        prepared = engine.prepare(ctx)
        prepared.files[0][1].unlink()
        inputs = StepInputs(tuple(reversed(prepared.files)))
        good, bad = lifecycle.resubmit_unusable(engine, ctx, inputs)
        assert engine.submitted == [["9", "5"]]
        assert [s.id for s in good] == ["5-0", "5-1", "2-0", "2-1", "9"]
        assert [(f.sid, f.kind) for f in bad] == [
            ("8", FailureKind.UNREADABLE),
            ("2", FailureKind.NOT_CONVERGED),
        ]
        assert bad[1].best.id == "2-2"
        assert (root / "5" / "attempt1" / "step1_5.out").is_file()
        assert not (root / "8" / "attempt1").exists()

        kept, failed = lifecycle.retry_unconverged(engine, ctx, good, bad)
        assert engine.submitted == [["9", "5"], ["2-2"]]
        assert [f.sid for f in failed] == (["8", "2-2"] if retry_fails else ["8"])
        retried = failed[-1].best if retry_fails else kept[-1]
        assert (retried.id, retried.parent_id) == ("2-2", "2")
        key = cache.StepKey.of(cfg, parents.structures, None)
        results = lifecycle.finalize(ctx, cfg, key, kept, failed)
        ids = ["9", "2-0", "2-1"]
        if not retry_fails or policy == "best":
            ids.append("2-2")
        ids.extend(["5-0", "5-1"])
        if policy == "best":
            ids.append("8")
        assert [s.id for s in results.structures] == ids
        assert [s.id for s in cache.load(root).results.structures] == ids
        assert [r.structure_id for r in cache.load_failure_records(root)] == [f.sid for f in failed]
        next_step = cfg.model_copy(update={"step": 2})
        downstream = cache.StepKey.of(next_step, results.structures, None)
        return engine.submitted, engine.parses, downstream.fingerprint, [f.reason for f in failed]

    decisions = _compare(tmp_path, exercise).decisions
    assert {"job-report", "job-restart", "job-emit", "batch-retry", "parent-order"} <= set(
        decisions
    )


@pytest.mark.parametrize("interrupt", [False, True])
def test_retried_frame_rejoins_siblings_in_numeric_order(tmp_path, interrupt):
    """A stop after preparing the retry leaves the original job's results intact."""

    def exercise(root):
        engine = _FanOut(fail_frame=1)
        parents = PipelineState(_h("7", "4"))
        ctx = replace(_ctx(root), prev_state=parents)
        manifest = engine.prepare(ctx)
        engine.submit(manifest, ctx)
        good, bad = lifecycle.resubmit_unusable(engine, ctx, manifest)
        assert [s.id for s in good] == ["7-0", "7-2", "4-0", "4-2"]
        assert [f.best.id for f in bad] == ["7-1", "4-1"]
        original = {p: p.read_bytes() for p in root.glob("*/*.result.json")}
        assert len(original) == 6
        if interrupt:

            def stop(inputs, ctx):
                assert [sid for _, _, sid in inputs.files] == ["7-1", "4-1"]
                raise InterruptedError("after prepare")

            with pytest.MonkeyPatch.context() as patch:
                patch.setattr(engine, "submit", stop)
                with pytest.raises(InterruptedError, match="after prepare"):
                    lifecycle.retry_unconverged(engine, ctx, good, bad)
            assert all(p.read_bytes() == data for p, data in original.items())
        kept, failed = lifecycle.retry_unconverged(engine, ctx, good, bad)
        assert not failed
        assert [(s.id, s.parent_id) for s in kept[-2:]] == [("7-1", "7"), ("4-1", "4")]
        key = cache.StepKey.of(ctx.step_cfg, parents.structures, None)
        result = lifecycle.finalize(ctx, ctx.step_cfg, key, kept, failed)
        assert [s.id for s in result.structures] == ["7-0", "7-1", "7-2", "4-0", "4-1", "4-2"]
        assert all(p.read_bytes() == data for p, data in original.items())
        return engine.parses

    assert {"batch-retry", "parent-order"} <= set(_compare(tmp_path, exercise).decisions)


def test_read_only_parse_preserves_an_existing_verdict(tmp_path):
    def exercise(root):
        ctx = replace(_ctx(root), prev_state=PipelineState(_h("3", "9", "1")))
        engine = _Recorder({"3"}, fanout={"3": 3, "9": 0})
        inputs = engine.prepare(ctx)
        inputs.files[-1][1].unlink()
        record = root / "3" / "step1_3-0.result.json"
        record.write_bytes(b"prior verdict")
        before = {p: p.read_bytes() for p in root.rglob("*") if p.is_file()}
        successes, failures = lifecycle.parse_with_failures(engine, inputs, ctx)
        assert {p: p.read_bytes() for p in root.rglob("*") if p.is_file()} == before
        assert [s.id for s in successes] == ["3-0", "3-1"]
        assert [(f.sid, f.kind) for f in failures] == [
            ("3", FailureKind.NOT_CONVERGED),
            ("1", FailureKind.MISSING_OUTPUT),
        ]
        return engine.parses, [f.reason for f in failures]

    assert {"job-report", "job-emit"} <= set(_compare(tmp_path, exercise).decisions)


def test_restarted_origin_must_report_again(tmp_path):
    def exercise(root):
        ctx = replace(_ctx(root), prev_state=PipelineState(_h("7", "3")))
        engine = _Recorder(set(), fanout={"7": 3})
        inputs = engine.prepare(ctx)
        ledger = lifecycle._ResultLedger(inputs)
        ledger.absorb_all(engine, ctx, inputs)
        ledger.restart("7")
        with pytest.raises(
            ChemRefineError, match="structure 7 was submitted but never reported"
        ) as exc:
            ledger.emit()
        return type(exc.value), exc.value.exit_code, str(exc.value)

    assert "job-restart" in _compare(tmp_path, exercise).decisions


@pytest.mark.parametrize("after_write", [False, True])
def test_partial_result_record_write_does_not_complete_an_origin(tmp_path, after_write):
    """An interrupted report must be safe to absorb again in the same ledger."""

    def exercise(root):
        ctx = replace(_ctx(root), prev_state=PipelineState(_h("7")))
        engine = _Recorder(set(), fanout={"7": 3})
        inputs = engine.prepare(ctx)
        ledger = lifecycle._ResultLedger(inputs)
        write = cache.write_json

        def interrupt(path, *args, **kwargs):
            if path.name != "step1_7-1.result.json":
                return write(path, *args, **kwargs)
            if after_write:
                write(path, *args, **kwargs)
            raise InterruptedError("second frame")

        with pytest.MonkeyPatch.context() as patch:
            patch.setattr(cache, "write_json", interrupt)
            with pytest.raises(InterruptedError, match="second frame"):
                ledger.absorb_all(engine, ctx, inputs)
        assert len(list(root.glob("*/*.result.json"))) == (2 if after_write else 1)
        with pytest.raises(ChemRefineError, match="structure 7 was submitted but never reported"):
            ledger.emit()
        ledger.absorb_all(engine, ctx, inputs)
        successes, failures = ledger.emit()
        assert [s.id for s in successes] == ["7-0", "7-1", "7-2"]
        assert not failures and not engine.submitted
        return engine.parses

    assert "job-report" in _compare(tmp_path, exercise).decisions


@pytest.mark.parametrize("reverse", [False, True])
def test_numeric_frame_order_and_stable_ties(tmp_path, reverse):
    """Keep the interpreter's decimal ordering, even beyond a machine-sized integer."""
    huge = "μ-" + "9" * 80

    def exercise(_root):
        parents = PipelineState(_h("μ", "μ-0", "4"))
        frames = [huge, "μ-10", "μ-02", "μ-٢", "μ-1", "μ_m3_pos", "μ_m3_neg", "μ-0"]
        if reverse:
            frames.reverse()
        siblings = [replace(s, parent_id="μ") for s in _h(*frames)]
        orphan, known, foreign = _h("orphan", "4", "unknown-2")
        incoming = [orphan, known, replace(foreign, parent_id="unknown"), *siblings]
        ordered = lifecycle._in_parent_order(iter(incoming), parents)
        ties = ["μ-٢", "μ-02"] if reverse else ["μ-02", "μ-٢"]
        nms = ["μ_m3_neg", "μ_m3_pos"] if reverse else ["μ_m3_pos", "μ_m3_neg"]
        # An ID matching a parent takes precedence over the explicit parent_id.
        ids = [*nms, "μ-1", *ties, "μ-10", huge, "μ-0", "4", "orphan", "unknown-2"]
        assert [s.id for s in ordered] == ids
        return [(s.id, s.parent_id) for s in ordered]

    assert "parent-order" in _compare(tmp_path, exercise).decisions
