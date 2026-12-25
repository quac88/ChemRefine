"""Real resolution and recovery decisions with interruption before each durable effect."""

# ruff: noqa: S101 -- pytest assertions
from contextlib import nullcontext
from dataclasses import replace
from itertools import product

import _chemrefine_planner_test as native
import pytest
from native_planner import NativePlanner, rust_planner
from test_nms import _cfg, _ctx, _h2
from test_recovery import _nms_step, _register_fake_nms, _seeded_config
from test_step_artifact import _StubArtifactEngine

from chemrefine import _decisions as d
from chemrefine import _resolution as r
from chemrefine import cache, job_log, nms, recovery, step
from chemrefine.engines.api import ENGINES
from chemrefine.errors import ChemRefineError
from chemrefine.recovery import Action
from chemrefine.state import StepInputs


@pytest.mark.parametrize("target", [None, 0, 1])
@pytest.mark.parametrize("terminated", [None, False, True])
def test_stationary_point_boundaries(target, terminated):
    with d.using(NativePlanner().recovery):
        for count in [None, 0, 1, 2]:
            table = None if count is None else dict.fromkeys(range(count), -1.0)
            row = replace(_h2("example"), terminated_normally=terminated, imaginary_freqs=table)
            assert nms._already_at_target(row, target) is (target is not None and count == target)
            assert nms._is_resolved(row, target) is (
                terminated is not False and (target is None or count == target)
            )


@pytest.mark.parametrize("target", [None, 0, 1])
@pytest.mark.parametrize("resolved", [False, True])
def test_missing_and_equal_energies_keep_the_first_eligible_occurrence(target, resolved):
    parent = _h2("p")
    cfg = _cfg()
    with d.using(NativePlanner().recovery):
        for energies in product((None, -1.0, 0.0, -0.0, 2.0), repeat=3):
            children = [_h2(str(i), energy=e) for i, e in enumerate(energies)]
            survivors, failed = nms._select_survivors(
                children if resolved else [], children, parent, cfg, target
            )
            best = min(range(3), key=lambda i: float("inf") if energies[i] is None else energies[i])
            if not resolved:
                assert not survivors and failed[0].best is children[best]
            elif target is None:
                assert survivors is children and not failed
            else:
                assert (
                    not failed
                    and survivors[0].id == "p"
                    and survivors[0].resolved_from == str(best)
                )


def test_retry_membership_preserves_order_and_drops_failed_siblings():
    request = r.Reattempt(
        ("a", "\ud800"),
        ("a", "b", "\ud800", "a"),
        (("a", None), ("z", "b"), ("a-1", "a"), ("child", "\ud800"), ("z", "b")),
    )
    assert NativePlanner().recovery(request) == ([0, 2, 3], [1, 4])


@pytest.mark.parametrize(
    "completed",
    [
        ("seal",),
        ("record", "record"),
        ("record", "promote"),
        ("record", "seal", "promote", "geometry"),
        ("unrecognized",),
    ],
)
def test_invalid_promotion_prefix_never_authorizes_a_write(completed):
    with pytest.raises(ValueError):
        native.promotion_v8(completed)


@pytest.mark.parametrize(
    "method,observation,expected,damaged",
    [
        ("nms_choice_v8", r.NmsChoice(False, True, (0.0,)), ("promote", 0), ("promote", False)),
        ("completion_v8", r.Completion(True, (None,)), ("unreported", 0), ("unreported", False)),
        ("reattempt_v8", r.Reattempt(("p",), ("p",), ()), ([0], []), ([False], [])),
        ("nms_record_v8", r.NmsRecord("a", "b"), False, True),
        ("stationary_v8", r.Stationary(True, True, None, None), False, True),
    ],
)
def test_bad_native_decision_cannot_override_the_reference(
    monkeypatch, method, observation, expected, damaged
):
    planner = NativePlanner()
    monkeypatch.setattr(native, method, lambda *_: damaged)
    with (
        d.using(planner.recovery),
        pytest.raises(ChemRefineError, match=type(observation).__name__),
    ):
        d.choose(observation, expected)


@pytest.mark.parametrize("boundary", ["record", "seal", "promote", "geometry"])
def test_planner_failure_leaves_exactly_the_completed_promotion_prefix(
    tmp_path, monkeypatch, boundary
):
    engine = _register_fake_nms()
    try:
        engine.clean = {"0"}
        engine.resolved = {"1"}
        cfg = _seeded_config(tmp_path, [_nms_step(1.0)])
        parent = cfg.step_dir(cfg.steps[0]) / "1"
        attempt = parent / "attempt1"
        operations = []
        original = native.promotion_v8

        def reject(completed):
            operation = original(completed)
            operations.append(operation)
            return "forbidden" if boundary == operation else operation

        with (
            monkeypatch.context() as mp,
            rust_planner(),
            pytest.raises(ChemRefineError, match="Promotion"),
        ):
            mp.setattr(native, "promotion_v8", reject)
            recovery.execute(cfg, Action.RESUME)
        expected = ["record", "seal", "promote", "geometry"]
        assert operations == expected[: expected.index(boundary) + 1]
        assert (attempt / "resolution.json").exists() == (boundary != "record")
        assert (attempt / "step1_1.out").exists() == (boundary in ("promote", "geometry"))
        canonical = parent / "step1_1.out"
        if boundary == "promote":
            assert not canonical.exists()
        else:
            assert ("RESOLVED" in canonical.read_text()) == (boundary == "geometry")
        assert not (parent / "step1_1.xyz").exists()
        assert not cache.has_results(parent.parent)
    finally:
        ENGINES.pop("fake-nms2", None)


@pytest.mark.parametrize("start_native", [False, True])
@pytest.mark.parametrize("boundary", ["record", "seal", "promote", "geometry"])
def test_recover_across_planners_after_an_interrupted_install(
    tmp_path, monkeypatch, start_native, boundary
):
    """A missing round one may be resubmitted. A promoted output costs no jobs."""
    engine = _register_fake_nms()
    try:
        engine.clean = {"0"}
        engine.resolved = {"1"}
        cfg = _seeded_config(tmp_path, [_nms_step(1.0)])

        def stop(*_args, **_kwargs):
            raise SystemExit(143)

        target, method = {
            "record": (nms, "_write_resolution"),
            "seal": (nms.attempts, "seal"),
            "promote": (nms.attempts, "promote"),
            "geometry": (nms.io, "write_single_xyz"),
        }[boundary]
        with (
            monkeypatch.context() as mp,
            rust_planner() if start_native else nullcontext(),
            pytest.raises(SystemExit),
        ):
            if boundary == "geometry":
                promote = nms.attempts.promote

                def stop_after_promotion(*args, **kwargs):
                    promote(*args, **kwargs)
                    stop()

                mp.setattr(nms.attempts, "promote", stop_after_promotion)
            else:
                mp.setattr(target, method, stop)
            recovery.execute(cfg, Action.RESUME)
        assert not cache.has_results(cfg.step_dir(cfg.steps[0]))
        engine.submitted.clear()
        engine.children_submitted.clear()
        with nullcontext() if start_native else rust_planner():
            assert recovery.execute(cfg, Action.RESUME) == 0
        assert engine.submitted == (["1"] if boundary == "promote" else [])
        assert len(engine.children_submitted) == (0 if boundary == "geometry" else 2)
        saved = cache.load(cfg.step_dir(cfg.steps[0])).results.structures
        assert [(s.id, s.resolved_from) for s in saved] == [("0", None), ("1", "1_m5_pos")]
    finally:
        ENGINES.pop("fake-nms2", None)


def test_unknown_footer_cannot_mask_a_later_failed_job(tmp_path, monkeypatch):
    ctx = _ctx(tmp_path, (_h2("0"),))
    engine = _StubArtifactEngine()
    inputs = engine.prepare(ctx)
    engine.submit(inputs, ctx)
    inputs = StepInputs(files=inputs.files * 4)
    states = (None, job_log.Footer(0, False), job_log.Footer(0, True), job_log.Footer(1, True))
    planner = NativePlanner()
    with d.using(planner.recovery):
        for sequence in product(states, repeat=4):
            observed = []

            def lookup(_path, sequence=sequence, observed=observed):
                observed.append(_path)
                return sequence[len(observed) - 1]

            monkeypatch.setattr(job_log, "read_footer", lookup)
            issue = step._unfinished(engine, ctx, inputs)
            if states[-1] in sequence:
                assert issue is not None and not issue.adoptable
                assert len(observed) == sequence.index(states[-1]) + 1
            else:
                assert len(observed) == 4
                assert (issue is None) == all(v == states[1] for v in sequence)


@pytest.mark.parametrize("action", [Action.REBUILD_CACHE, Action.REBUILD_NMS])
@pytest.mark.parametrize("native_rebuild", [True, False])
def test_partial_winner_remains_uncredited_until_repaired(
    tmp_path, monkeypatch, action, native_rebuild
):
    """Rebuild cannot alter an interrupted copy. Resume repairs just that parent."""
    engine = _register_fake_nms()
    try:
        engine.clean = {"0"}
        engine.resolved = {"1"}
        cfg = _seeded_config(tmp_path, [_nms_step(1.0, on_failure="stop")])
        step_dir = cfg.step_dir(cfg.steps[0])
        parent = step_dir / "1"
        canonical = parent / "step1_1.out"

        def truncate(attempt_dir, *, step, source_id, target_id):
            original = (attempt_dir / source_id / f"step{step}_{source_id}.out").read_bytes()
            assert target_id == "1"
            canonical.write_bytes(original[: len(original) // 2])
            raise SystemExit(143)

        with (
            monkeypatch.context() as mp,
            nullcontext() if native_rebuild else rust_planner(),
            pytest.raises(SystemExit),
        ):
            mp.setattr(nms.attempts, "promote", truncate)
            recovery.execute(cfg, Action.RESUME)
        engine.submitted.clear()
        engine.children_submitted.clear()
        partial = canonical.read_bytes()
        with (
            rust_planner() if native_rebuild else nullcontext(),
            pytest.raises(ChemRefineError, match="rerun-errors 1"),
        ):
            recovery.execute(cfg, action, target=1)
        assert canonical.read_bytes() == partial
        assert not engine.submitted and not engine.children_submitted
        assert [s.id for s in cache.load(step_dir).results.structures] == ["0"]
        (problem,) = cache.load_failure_records(step_dir)
        assert problem.structure_id == "1" and problem.kind == nms.FailureKind.UNPROMOTED_NMS
        with nullcontext() if native_rebuild else rust_planner():
            assert recovery.execute(cfg, Action.RESUME) == 0
        assert not engine.submitted and len(engine.children_submitted) == 2
        assert not cache.load_failure_records(step_dir)
        assert b"RESOLVED" in canonical.read_bytes()
        assert [(s.id, s.resolved_from) for s in cache.load(step_dir).results.structures] == [
            ("0", None),
            ("1", "1_m5_pos"),
        ]
    finally:
        ENGINES.pop("fake-nms2", None)
