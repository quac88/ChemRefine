"""Explicit pytest target for comparing the native planner with the live Python decisions.

Collection must fail if the extension is absent. This file lives outside the
ordinary Python suite, so running ChemRefine's tests never requires a Rust build.
"""

# ruff: noqa: S101 -- pytest assertions
import inspect
from typing import get_args

import _chemrefine_planner_test as native
import fake_engine  # noqa: F401 -- register the test engine outside tests/conftest.py
import pytest
from test_pipeline import capture_transition
from test_recovery import capture_plan, plan_cases

from chemrefine.config import Config, FailurePolicy
from chemrefine.step import StepMode


def test_native_contract():
    assert native.CONTRACT_VERSION == 8
    assert all(
        inspect.isbuiltin(f)
        for f in (
            native.component_v8,
            native.manifest_path_v8,
            native.replacement_v8,
            native.dependencies_v8,
            native.input_conflict_v8,
            native.diagnostic_v8,
            native.abnormal_v8,
            native.stationary_v8,
            native.nms_choice_v8,
            native.nms_record_v8,
            native.promotion_v8,
            native.reattempt_v8,
            native.completion_v8,
            native.lock_v8,
            native.lock_match_v8,
            native.lease_update_v8,
            native.local_lease_v8,
            native.queue_fence_v8,
            native.queue_rows_v8,
            native.wait_state_v8,
            native.binding_v8,
            native.inventory_v8,
            native.plan_v1,
            native.commit_v3,
            native.jobs_v4,
            native.batch_retries_v4,
            native.parent_order_v4,
            native.layout_v5,
            native.array_wave_v5,
            native.admission_v5,
            native.device_v5,
            native.release_v5,
            native.factor_v6,
            native.scientific_v6,
            native.finite_v6,
            native.lineage_v6,
            native.ranking_v6,
            native.compose_v6,
            native.pair_v6,
            native.molecular_v6,
            native.selection_v7,
            native.parents_v7,
            native.training_v7,
            native.partition_v7,
            native.modes_v7,
            native.column_v7,
            native.mode_rules_v1,
            native.report_scope_v1,
            native.after_step_v1,
            native.cache_v2,
            native.fingerprint_v2,
            native.manifest_v2,
            native.rows_v2,
            native.search_conflict_v2,
            native.artifact_stamp_v2,
            native.product_v2,
            native.retry_v2,
            native.policy_v2,
        )
    )


@pytest.mark.parametrize(
    ("cfg", "action", "target"),
    list(plan_cases()),
    ids=lambda value: f"{len(value.steps)}-steps" if isinstance(value, Config) else None,
)
def test_plan(cfg, action, target):
    """Replay one normalized request without giving either planner a live executor."""
    discarded, plan = capture_plan(cfg, action, target)
    steps = [s.step for s in cfg.steps]
    observed = native.plan_v1(steps, action.value, target)
    assert observed == {
        "discard": list(discarded),
        "default": plan.default.value,
        "overrides": [(k, v.value) for k, v in plan.overrides.items()],
        "stop_after": plan.stop_after,
    }
    for step in steps:
        scope = native.report_scope_v1(step, observed["stop_after"])
        assert scope == ("best-effort" if plan.best_effort(step) else "required")


@pytest.mark.parametrize("mode", list(StepMode))
def test_permissions(mode):
    assert native.mode_rules_v1(mode.value) == (
        mode.may_submit(),
        mode.runs_through_run_step(),
        mode.can_halt(),
    )


@pytest.mark.parametrize("mode", list(StepMode))
@pytest.mark.parametrize("policy", get_args(FailurePolicy))
@pytest.mark.parametrize("survivors", [False, True])
@pytest.mark.parametrize("pending", [False, True])
def test_after_summary(tmp_path, monkeypatch, mode, policy, survivors, pending):
    """Only disclose ledger contents if Rust asks for the same read as Python."""
    monkeypatch.setenv("CUDA_VISIBLE_DEVICES", "")
    read, outcome = capture_transition(tmp_path, mode, policy, survivors, pending)
    answer = native.after_step_v1(mode.value, policy, survivors, "not-read")
    assert (answer == "read-ledger") is read
    if read:
        ledger = "pending" if pending else "empty"
        answer = native.after_step_v1(mode.value, policy, survivors, ledger)
    assert answer == outcome


@pytest.mark.parametrize(
    ("steps", "action", "target", "error"),
    [
        ([], "run", None, ValueError),
        ([1, 1], "run", None, ValueError),
        ([1, 3], "run", None, ValueError),
        ([True], "run", None, TypeError),
        ([1], "rerun", True, TypeError),
        ([1], "rerun", 1.0, TypeError),
        ([1], "rerun", 2**128, OverflowError),
        ([1], "rerun", -1, OverflowError),
        ([1], "rerun", 0, ValueError),
        ([1], "rebuild-cache", 2, ValueError),
        ([1], "rerun-errors", None, ValueError),
        ([1], "resume", 1, ValueError),
        ([1], "unknown", None, ValueError),
    ],
)
def test_reject_invalid_requests(steps, action, target, error):
    with pytest.raises(error):
        native.plan_v1(steps, action, target)


def test_reject_invalid_observations():
    with pytest.raises(TypeError):
        native.report_scope_v1(True, 1)
    with pytest.raises(ValueError):
        native.report_scope_v1(1, 0)
    with pytest.raises(ValueError):
        native.mode_rules_v1("unknown")
    with pytest.raises(ValueError):
        native.after_step_v1("resume", "unknown", True, "not-read")
    with pytest.raises(ValueError):
        native.after_step_v1("resume", "stop", True, "unknown")
