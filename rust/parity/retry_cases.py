"""Check recovery, in-flight retry and backfill choices against the Python executor."""

# ruff: noqa: S101 -- pytest assertions
from dataclasses import replace
from typing import get_args

import _chemrefine_planner_test as native
import pytest
from native_planner import NativePlanner, rust_planner
from test_lifecycle import _ctx, _FakeRound, _Recorder, _StreamingRecorder, _struct
from test_recovery import _HISTORIES, _run_history

from chemrefine import _decisions, lifecycle
from chemrefine.config import FailurePolicy
from chemrefine.state import Failure, FailureKind, PipelineState


@pytest.mark.parametrize("kind", list(FailureKind))
@pytest.mark.parametrize("has_best", [False, True])
@pytest.mark.parametrize("spent", [False, True])
@pytest.mark.parametrize(
    ("stage", "stale"), [("fresh", False), ("retry", False), ("recover", False), ("recover", True)]
)
def test_retry_classification(stage, kind, has_best, stale, spent):
    """Exercise every Python failure kind, even those only emitted after NMS resolution."""
    failure = Failure("0", kind, _struct() if has_best else None)
    if stale or (stage == "recover" and kind not in lifecycle._NOT_RESUBMITTED):
        expected = "resubmit"
    elif stage != "retry" and not spent and lifecycle.retryable_best(failure) is not None:
        expected = "retry-best"
    else:
        expected = "keep"
    assert native.retry_v2(stage, kind.name, has_best, stale, spent) == expected


@pytest.mark.parametrize("policy", get_args(FailurePolicy))
@pytest.mark.parametrize("has_best", [False, True])
@pytest.mark.parametrize("has_input", [False, True])
def test_backfill_source(tmp_path, policy, has_best, has_input):
    """Only a result of the current step can contribute a computed energy."""
    ctx = _ctx(tmp_path)
    submitted = _struct(parent_id="parent", energy_hartree=-2.0)
    best = _struct(energy_hartree=-3.0) if has_best else None
    failure = Failure("0", FailureKind.NOT_TERMINATED_NORMALLY, best)
    ctx = replace(
        ctx,
        step_cfg=ctx.step_cfg.model_copy(update={"on_failure": policy}),
        prev_state=PipelineState((submitted,) if has_input else ()),
    )
    kept = lifecycle.apply_failure_policy([], [failure], ctx, ctx.step_cfg)
    if not kept:
        expected = "unavailable" if policy == "best" else "successes"
    elif kept[0] is best:
        expected = "best"
    else:
        expected = "input"
        assert kept[0].atoms is submitted.atoms
        assert kept[0].parent_id == submitted.parent_id
        assert kept[0].energy_hartree is None
    assert native.policy_v2(policy, has_best, has_input) == expected


@pytest.mark.parametrize("history", sorted(_HISTORIES))
def test_convergence_history(tmp_path, history):
    """Verify submission counts, parent order and downstream fingerprints across restarts."""
    reference = _run_history(tmp_path / "python", history)
    with rust_planner() as planner:
        assert _run_history(tmp_path / "rust", history) == reference
    assert planner.actions
    if history != "converged-first-time":
        assert "retry" in planner.decisions
    if _HISTORIES[history] == 3:
        # The first run exhausts its retry budget and finalizes a pending failure.
        assert "policy" in planner.decisions


def test_invalid_retry_inputs():
    """A corrupt token must never be treated as permission to rerun a job."""
    for stage in ["fresh", "retry"]:
        with pytest.raises(ValueError, match="stale"):
            native.retry_v2(stage, "UNREADABLE", False, True, False)
    with pytest.raises(ValueError, match="stage"):
        native.retry_v2("unrecognized", "MISSING_OUTPUT", False, False, False)
    with pytest.raises(ValueError, match="kind"):
        native.retry_v2("recover", "unrecognized", False, True, False)
    with pytest.raises(ValueError, match="policy"):
        native.policy_v2("unrecognized", True, True)


@pytest.mark.parametrize("engine_cls", [_Recorder, _StreamingRecorder])
def test_fanout_with_independent_retry_budgets(tmp_path, engine_cls):
    """A failed frame and a good sibling's children can share one follow-up batch."""

    def drive(root):
        engine = engine_cls(unconverged={"0", "0-2", "0-0_c0"}, fanout={"0": 3})
        ctx = replace(_ctx(root), prev_state=PipelineState((_struct(),)))
        children = _FakeRound(root, wanted={"0-0"})
        kept, failed = lifecycle.run_with_retries(
            engine, ctx, engine.prepare(ctx), children=children
        )
        assert engine.submitted == [["0"], ["0-2", "0-0_c0", "0-0_c1"], ["0-0_c0"]]
        assert children.settled_at == {"0-0": ["0-0_c0", "0-0_c1"]}
        return [(s.id, s.parent_id) for s in kept], [(f.sid, f.kind) for f in failed]

    reference = drive(tmp_path / "python")
    planner = NativePlanner()
    with _decisions.using(planner.recovery):
        assert drive(tmp_path / "native") == reference
    assert planner.decisions.count("retry") == 3
