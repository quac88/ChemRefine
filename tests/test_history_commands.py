"""Execution history and reconciliation interfaces, with no real submissions or probes."""

from __future__ import annotations

import json
import sys
from types import ModuleType
from unittest.mock import Mock

import pytest
from typer.testing import CliRunner

from chemrefine.cli import app
from chemrefine.config import load_config
from chemrefine.errors import ConfigError
from chemrefine.gui.app import create_app

_RUN = "a0" * 16
_ATTEMPT = "b1" * 16
_URL = "/api/executions"
_AUTH = {"X-ChemRefine-Token": "test"}
_ENTRY = {
    "run_id": _RUN,
    "started_at": 10,
    "ended_at": None,
    "action": "rerun",
    "status": "interrupted",
    "dispatch": "slurm",
    "max_cores": 4,
    "max_gpus": None,
    "step_target": 2,
    "attempt_count": 2,
    "steps": [],
}
_JOB = {
    "attempt_id": _ATTEMPT,
    "run_id": _RUN,
    "step": 2,
    "engine": "fake",
    "state": "submitting",
    "local": False,
    "task_count": 3,
    "job_id": None,
    "batch": "group",
}
_REPORT = {
    "schema": "chemrefine.executions/1",
    "runs": [_ENTRY],
    "pending": [_JOB],
    "truncated": False,
}


@pytest.fixture
def service(monkeypatch):
    """Stand in for the journal API while exercising the real config loader."""
    module = ModuleType("chemrefine.execution_history")
    module.history = Mock(return_value=_REPORT)
    module.reconcile = Mock(return_value=_REPORT)
    monkeypatch.setitem(sys.modules, module.__name__, module)
    return module


@pytest.fixture
def workflow(tmp_path):
    path = tmp_path / "study file.yaml"
    path.write_text("steps: [{step: 1, engine: fake}, {step: 2, engine: fake}]\n", encoding="utf-8")
    return path


@pytest.fixture
def client():
    return create_app(token="test").test_client()


@pytest.mark.parametrize("selected", [None, _RUN])
def test_history_json_matches_the_authenticated_read_only_route(
    service, client, workflow, selected
):
    selector = ["--run-id", selected] if selected else []
    result = CliRunner().invoke(app, ["history", str(workflow), "--json", *selector])
    assert result.exit_code == 0, result.output
    assert json.loads(result.stdout) == _REPORT
    config = load_config(workflow)
    service.history.assert_called_once_with(config, run_id=selected, limit=20)
    service.history.reset_mock()
    body = {"config_path": str(workflow)}
    if selected:
        body["run_id"] = selected
    response = client.post(_URL, json=body, headers=_AUTH)
    assert response.status_code == 200 and response.cache_control.no_store
    assert response.get_json() == _REPORT
    service.history.assert_called_once_with(config, run_id=selected)
    service.reconcile.assert_not_called()


def test_human_history_keeps_ids_and_distinguishes_unknown_handles(service, workflow):
    attempt = {**_JOB, "attempt_id": "c" * 32, "local": True, "job_id": "42", "batch": None}
    service.history.return_value = {
        **_REPORT,
        "truncated": True,
        "runs": [
            {**_ENTRY, "attempts": [attempt]},
            {**_ENTRY, "step_target": None, "action": "resume", "run_id": "d" * 32},
        ],
    }
    result = CliRunner().invoke(app, ["history", str(workflow), "--limit", "100"])
    assert result.exit_code == 0, result.output
    service.history.assert_called_once_with(load_config(workflow), run_id=None, limit=100)
    assert _RUN in result.stdout and _ATTEMPT in result.stdout
    assert "rerun step 2" in result.stdout and "attempts 2" in result.stdout
    assert "local 42" in result.stdout and "Slurm ID unknown" in result.stdout
    assert "batch group" in result.stdout and "Only recent" in result.stdout
    assert "Unresolved submissions" in result.stdout
    service.history.return_value = {**_REPORT, "runs": [], "pending": []}
    empty = CliRunner().invoke(app, ["history", str(workflow)])
    assert empty.exit_code == 0 and "No execution records" in empty.stdout


@pytest.mark.parametrize("confirmation", [None, _ATTEMPT])
def test_reconcile_passes_an_exact_confirmation_only_when_explicit(service, workflow, confirmation):
    args = ["--confirm-inactive", confirmation.upper()] if confirmation else []
    result = CliRunner().invoke(app, ["reconcile", str(workflow), "--json", *args])
    assert result.exit_code == 0 and json.loads(result.stdout) == _REPORT
    service.reconcile.assert_called_once_with(load_config(workflow), confirm_inactive=confirmation)
    service.history.assert_not_called()
    assert "duplicate" in CliRunner().invoke(app, ["reconcile", "--help"]).stdout


@pytest.mark.parametrize(
    ("command", "arguments"),
    [
        ("history", ["--run-id", "a" * 31]),
        ("history", ["--limit", "0"]),
        ("history", ["--limit", "101"]),
        ("reconcile", ["--confirm-inactive", "z" * 32]),
        ("reconcile", ["--confirm-inactive", ""]),
    ],
)
def test_cli_rejects_partial_ids_and_invalid_limits(service, workflow, command, arguments):
    result = CliRunner().invoke(app, [command, str(workflow), *arguments])
    assert result.exit_code == 2
    service.history.assert_not_called()
    service.reconcile.assert_not_called()


def test_gui_never_reconciles_or_guesses_a_request(service, client):
    assert client.post(_URL, json={}).status_code == 401
    assert client.get(_URL, headers=_AUTH).status_code == 405
    assert client.post("/api/reconcile", json={}, headers=_AUTH).status_code == 404
    for raw in (
        b"null",
        b'{"config_path": " "}',
        b'{"config_path": 42}',
        b'{"config_path":"one","config_path":"two"}',
        b'{"config_path":"a","confirm_inactive":"PRIVATE"}',
        b'{"config_path":"a","run_id":4}',
        b'{"config_path":"a","run_id":"PRIVATE"}',
    ):
        reply = client.post(_URL, data=raw, content_type="application/json", headers=_AUTH)
        assert reply.status_code == 400 and "PRIVATE" not in reply.text
    service.history.assert_not_called()
    service.reconcile.assert_not_called()


def test_history_refusals_do_not_masquerade_as_empty_history(service, workflow, client):
    service.history.side_effect = ConfigError("Journal unavailable.")
    cli = CliRunner().invoke(app, ["history", str(workflow), "--json"])
    assert cli.exit_code == 2 and cli.stdout == ""
    assert cli.stderr.strip() == "ConfigError: Journal unavailable."
    reply = client.post(_URL, json={"config_path": str(workflow)}, headers=_AUTH)
    assert reply.status_code == 400
    assert reply.get_json() == {"exit_code": 2, "error": "Journal unavailable."}


def test_interrupted_submission_stays_pending_until_confirmed(client, workflow):
    """Exercise a real journal across both APIs without starting a process or contacting Slurm."""
    from chemrefine import execution, pipeline, step
    from chemrefine.engines.api import get_engine
    from chemrefine.state import PipelineState

    runner = CliRunner()
    config = load_config(workflow)
    history = ["history", str(workflow), "--json"]
    reconcile = ["reconcile", str(workflow), "--json"]
    assert json.loads(runner.invoke(app, history).stdout)["runs"] == []
    assert not config.output_dir.exists()

    ctx = step.build_context(config, config.steps[0], PipelineState(), get_engine("fake"))
    with (
        pytest.raises(SystemExit),
        pipeline.run_lock(config.output_dir),
        execution.recording(config, "resume"),
    ):
        key = execution.intent(
            ctx,
            [(workflow, config.output_dir / "example.out", "0")],
            workflow,
            local=True,
            batch=None,
            array=False,
            ntasks=1,
            cpus_per_task=1,
            gpus=0,
            memory_mb=None,
        )
        raise SystemExit(143)

    assert key is not None
    snapshot = json.loads(runner.invoke(app, history).stdout)
    assert snapshot["runs"][0]["status"] == "interrupted"
    assert snapshot["pending"][0]["attempt_id"] == key
    run_id = snapshot["runs"][0]["run_id"]
    details = [*history, "--run-id", run_id]
    body = {"config_path": str(workflow), "run_id": run_id}
    reply = client.post(_URL, json=body, headers=_AUTH)
    assert reply.get_json() == json.loads(runner.invoke(app, details).stdout)
    assert reply.get_json()["runs"][0]["attempts"][0]["state"] == "submitting"

    assert json.loads(runner.invoke(app, reconcile).stdout)["pending"] == snapshot["pending"]
    confirmed = runner.invoke(app, [*reconcile, "--confirm-inactive", key])
    assert confirmed.exit_code == 0 and json.loads(confirmed.stdout)["pending"] == []
    after = client.post(_URL, json=body, headers=_AUTH).get_json()
    assert after["runs"][0]["attempts"][0]["state"] == "confirmed_inactive"
