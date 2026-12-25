"""Run scoped recovery commands against separate copies of a three-step recording."""

# ruff: noqa: S101 -- pytest assertions
import csv
import logging

import pytest
import replay
import test_e2e_replay
from native_planner import rust_planner
from replay_snapshot import snapshot

from chemrefine import cache, recovery
from chemrefine.config import load_config
from chemrefine.errors import ChemRefineError, NoUsableCacheError
from chemrefine.recovery import Action


@pytest.mark.parametrize(
    ("action", "target", "missing"),
    [
        pytest.param(Action.RERUN, "ionise", None, id="rerun-by-name"),
        pytest.param(Action.REBUILD_NMS, None, None, id="sole-nms-step"),
        pytest.param(Action.REBUILD_CACHE, 2, None, id="report-whole-tail"),
        pytest.param(Action.REBUILD_CACHE, 2, 1, id="required-prefix"),
        pytest.param(Action.REBUILD_CACHE, 2, 3, id="best-effort-tail"),
    ],
)
def test_scoped_recovery(tmp_path, monkeypatch, caplog, action, target, missing):
    """Only a named rerun may submit, and only an unusable tail may stop quietly."""

    def execute(root):
        case = replay.extract_case(replay.recording("conformers"), root)
        replay.relocate(case)
        config = replay.with_backend_python(load_config(case.config_path))
        _first, kick, ionise = (config.step_dir(step) for step in config.steps)
        submitter = replay.ReplaySubmitter(case)
        rerun = action is Action.RERUN
        monkeypatch.setattr(
            test_e2e_replay.RUN_BATCH, submitter if rerun else replay.forbid_run_batch
        )
        if not rerun:
            # A successful rebuild must recover the missing target from its manifest.
            cache.invalidate(kick)
        if missing:
            cache.invalidate(config.step_dir(config.steps[missing - 1]))
        caplog.clear()
        with caplog.at_level(logging.INFO, logger="chemrefine"):
            if missing == 1:
                before = snapshot(case)
                with pytest.raises(NoUsableCacheError, match="rebuild-cache 1") as exc:
                    recovery.execute(config, action, target)
                assert snapshot(case) == before
                result = (exc.value.exit_code, str(exc.value))
            else:
                result = recovery.execute(config, action, target)
                assert result == 0
                assert cache.has_results(kick)
                with (case.output_dir / "steps.csv").open(encoding="utf-8", newline="") as fh:
                    reported = {int(row["Step"]) for row in csv.DictReader(fh)}
                if missing == 3:
                    assert reported == {1, 2}
                    assert not cache.has_results(ionise)
                    assert "rebuild-cache 3" in caplog.text
                else:
                    assert reported == {1, 2, 3}
        if rerun:
            expected = {
                job: len(attempts)
                for job, attempts in case.submissions().items()
                if job.startswith(f"{ionise.name}/")
            }
            assert expected and dict(submitter.served) == expected
        messages = [
            (record.levelname, record.getMessage().replace(str(root), "<case>"))
            for record in caplog.records
            if record.name.startswith("chemrefine.")
        ]
        return result, messages, submitter.submissions(), snapshot(case)

    reference = execute(tmp_path / "python")
    with rust_planner() as planner:
        assert execute(tmp_path / "rust") == reference
    assert planner.actions == [action.value]
    completed = range(1, missing or 4)
    assert planner.transitions == [(step, "continue") for step in completed]


def test_cli_recovery(tmp_path, caplog):
    """An archival rebuild, a cache hit and a bad selector keep the same CLI contract."""
    from typer.testing import CliRunner

    from chemrefine.cli import app

    def drive(root):
        case = replay.extract_case(replay.recording("conformers"), root)
        replay.relocate(case)
        runner = CliRunner()
        responses = []
        for command, arguments, expected in (
            ("rebuild-cache", ["kick"], 0),
            ("resume", [], 0),
            ("rerun", ["missing"], 2),
            ("rerun", ["ionise", "--dry-run"], 0),
        ):
            caplog.clear()
            before = snapshot(case)
            with caplog.at_level(logging.INFO, logger="chemrefine"):
                reply = runner.invoke(app, [command, str(case.config_path), *arguments])
            assert reply.exit_code == expected, reply.exception
            if expected or "--dry-run" in arguments:
                assert snapshot(case) == before
            logs = [
                (r.levelname, r.getMessage().replace(str(root), "<case>"))
                for r in caplog.records
                if r.name.startswith("chemrefine")
            ]
            responses.append((reply.exit_code, reply.output.replace(str(root), "<case>"), logs))
        return responses, snapshot(case)

    baseline = drive(tmp_path / "reference")
    with rust_planner() as planner:
        assert drive(tmp_path / "candidate") == baseline
    assert planner.actions == ["rebuild-cache", "resume"]


@pytest.mark.parametrize(
    ("invalid", "error"),
    [
        ({"discard": [True, 2, 3]}, ValueError),
        ({"discard": [3, 2, 1]}, ChemRefineError),
        ({"overrides": [(2, "execute"), (2, "execute")]}, ValueError),
        ({"stop_after": 1}, ChemRefineError),
        ({"default": "not-a-mode"}, ValueError),
    ],
)
def test_invalid_decision_keeps_existing_results(tmp_path, monkeypatch, invalid, error):
    """Reject a broken binding before even the first cache discard."""
    import _chemrefine_planner_test as native

    case = replay.extract_case(replay.recording("conformers"), tmp_path)
    replay.relocate(case)
    config = load_config(case.config_path)
    before = snapshot(case)
    valid = native.plan_v1([1, 2, 3], "run", None)
    monkeypatch.setattr(native, "plan_v1", lambda *_: valid | invalid)
    with rust_planner(), pytest.raises(error):
        recovery.execute(config, Action.RUN)
    assert snapshot(case) == before
    # The previous candidate must not be consulted on the next ordinary call.
    assert recovery.execute(config, Action.RESUME) == 0
