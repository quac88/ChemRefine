"""Run the same archived jobs through the Python executor under both planners."""

# ruff: noqa: S101 -- pytest assertions
import logging
from contextlib import nullcontext

import pytest
import replay
from native_planner import rust_planner
from replay_snapshot import snapshot
from test_e2e_replay import CHECKS, RUN_BATCH, check_recording

from chemrefine import cache, pipeline, recovery
from chemrefine.config import load_config
from chemrefine.errors import ChemRefineError
from chemrefine.recovery import Action


def _batches(submitter):
    """Keep batch boundaries, retries, nested attempt paths and ordering."""
    root = submitter.case.output_dir
    return [
        [(p.relative_to(root), out.relative_to(root), sid) for p, out, sid in batch.files]
        for batch in submitter.calls
    ]


def _exercise(name, root, use_rust, caplog):
    """Run the archived scenario, inspecting the tree before another action can repair it."""
    original = recovery.execute
    events = []
    steps = []
    case = replay.ReplayCase(root, root / "captured_outputs")

    def observe_step(driver):
        def trace(config, step, state, **kwargs):
            outcome = driver(config, step, state, **kwargs)
            survivors = [(s.id, s.parent_id, s.resolved_from) for s in outcome.state.structures]
            steps.append((step.step, driver.__name__, outcome.cache_hit, survivors))
            return outcome

        return trace

    def observe_action(config, action, target=None):
        native = use_rust(len(events))
        start = len(steps)
        with rust_planner() if native else nullcontext() as planner:

            def record(result):
                if planner is not None:
                    assert planner.actions == [action.value]
                    assert [n for n, _ in planner.transitions] == [n for n, *_ in steps[start:]]
                events.append((action, result, snapshot(case)))

            try:
                code = original(config, action, target)
            except ChemRefineError as error:
                record((type(error), error.exit_code, str(error).replace(str(root), "<case>")))
                raise
            record(code)
            return code

    caplog.clear()
    with pytest.MonkeyPatch.context() as patch, caplog.at_level(logging.INFO, logger="chemrefine"):
        for driver in (pipeline.run_step, pipeline.rebuild_cache_step):
            patch.setattr(pipeline, driver.__name__, observe_step(driver))
        patch.setattr(recovery, "execute", observe_action)
        # Includes the original per-case scientific checks and assert_replayed().
        run = check_recording(replay.recording(name), root, patch)
        assert len(events) == len(run.spec.scenario)
        if run.spec.halts_at is None:
            # check_recording has forbidden further submissions. Read the same tree
            # in both directions, with no migration and no new cache writes.
            before = snapshot(run.case)
            cache_files = [p for p in run.case.output_dir.glob("*/_cache/*") if p.is_file()]
            stamps = {p: (p.stat().st_ino, p.stat().st_mtime_ns) for p in cache_files}
            for _ in range(2):
                start = len(steps)
                assert recovery.execute(run.config, Action.RESUME) == 0
                assert len(steps[start:]) == len(run.config.steps)
                assert all(hit for _, _, hit, _ in steps[start:])
                assert snapshot(run.case) == before
                assert {p: (p.stat().st_ino, p.stat().st_mtime_ns) for p in cache_files} == stamps
    messages = [
        (record.name, record.levelname, record.getMessage().replace(str(root), "<case>"))
        for record in caplog.records
        if record.name.startswith("chemrefine.")
    ]
    return events, steps, _batches(run.submitter), messages


@pytest.mark.parametrize("name", replay.recorded_cases())
def test_recorded_workflow(name, tmp_path, caplog):
    """Compare each scenario and crossed resumes against an independent Python run."""
    assert name in CHECKS
    reference = _exercise(name, tmp_path / "python", lambda _: False, caplog)
    # The failure scenario has three actions of its own. Exercise it entirely
    # under Rust first, then change planner at each halt in both directions.
    halted = replay.CaseSpec.read(replay.CASES_DIR / name).halts_at is not None
    if halted:
        assert _exercise(name, tmp_path / "native", lambda _: True, caplog) == reference
    for first in (True, False):
        actual = _exercise(
            name,
            tmp_path / f"rust-first-{first}",
            lambda i, first=first: first != bool(i % 2),
            caplog,
        )
        assert actual == reference


def test_interrupted_commit(tmp_path, monkeypatch):
    """Change planners after the final outputs arrive but before the cache is committed."""
    save = cache.save

    def interrupt(**kwargs):
        if kwargs["step_cfg"].step == 3:
            raise InterruptedError("interrupted before cache commit")
        save(**kwargs)

    def drive(root, rust_first):
        case = replay.extract_case(replay.recording("conformers"), root)
        config = replay.with_backend_python(load_config(case.config_path))
        submitter = replay.ReplaySubmitter(case)
        monkeypatch.setattr(RUN_BATCH, submitter)
        with (
            monkeypatch.context() as patch,
            rust_planner() if rust_first else nullcontext() as planner,
            pytest.raises(InterruptedError, match="before cache commit"),
        ):
            patch.setattr(cache, "save", interrupt)
            recovery.execute(config, Action.RUN)
        if planner:
            assert planner.actions == ["run"]
            assert planner.transitions == [(1, "continue"), (2, "continue")]
        submitter.assert_replayed()
        last = config.step_dir(config.steps[-1])
        assert cache.load_manifest(last) is not None and not cache.has_results(last)
        partial = snapshot(case)
        monkeypatch.setattr(RUN_BATCH, replay.forbid_run_batch)
        for use_native in (not rust_first, rust_first):
            with rust_planner() if use_native else nullcontext() as planner:
                assert recovery.execute(config, Action.RESUME) == 0
            if planner:
                assert planner.actions == ["resume"]
                assert [n for n, _ in planner.transitions] == [1, 2, 3]
            assert cache.has_results(last)
            assert snapshot(case) == complete
        return partial, _batches(submitter)

    baseline = check_recording(replay.recording("conformers"), tmp_path / "baseline", monkeypatch)
    complete = snapshot(baseline.case)
    assert drive(tmp_path / "python-first", False) == drive(tmp_path / "rust-first", True)
