"""The cloud CLI and GUI share one approval sequence. No provider or worker is started."""

from __future__ import annotations

import json
from unittest.mock import Mock

import pytest
from typer.testing import CliRunner

from chemrefine import cli, cloud_provider, cloud_run, compute
from chemrefine.errors import ConfigError
from chemrefine.gui.app import create_app

_AUTH = {"X-ChemRefine-Token": "test"}
_URL = "/api/compute"
_PLAN = {"name": "lab", "directory": "input folder", "workers": 3}
_APPROVAL = "a" * 64
_PREVIEW = {
    "approval": _APPROVAL,
    "digest": "b" * 64,
    "files": 9,
    "workers": 3,
    "estimated_usd": 4.5,
    "workflows": 3,
    "profile": {"name": "lab"},
}
_RUN = {
    "run_id": _APPROVAL[:20],
    "workers": [{"state": "pending", "cluster": "test"}],
    "results": "example",
    "profile": {"name": "lab"},
    "stopping": False,
}
_STOPPED = {**_RUN, "stopping": True}
_ARGS = ["input folder", "--profile", "lab", "--workers", "3"]


@pytest.fixture(autouse=True)
def actions(monkeypatch, tmp_path):
    monkeypatch.setenv("HOME", str(tmp_path))
    monkeypatch.setenv("XDG_CONFIG_HOME", str(tmp_path / "config"))
    monkeypatch.setenv("XDG_STATE_HOME", str(tmp_path / "state"))
    ops = Mock()
    for name, value in (
        ("preview", _PREVIEW),
        ("launch", _RUN),
        ("status", _RUN),
        ("recover", _RUN),
        ("recent", [_RUN]),
        ("down", _STOPPED),
    ):
        method = getattr(ops, name)
        method.return_value = value
        monkeypatch.setattr(cloud_run, name, method)
    monkeypatch.setattr(cloud_provider, "check_cloud", ops.check)
    return ops


@pytest.fixture
def client():
    return create_app(token="test").test_client()


def _command(*argv):
    result = CliRunner().invoke(cli.app, ["cloud", *argv])
    assert result.exit_code == 0, result.output
    assert result.stderr == ""
    return json.loads(result.stdout)


def test_cli_check_selects_a_saved_cloud_without_running_work(actions):
    assert "cloud" in cli.SUBCOMMANDS
    compute.add(
        {
            "kind": "elastic",
            "name": "lab",
            "provider": "aws",
            "region": "us-east-1",
            "cpus": 4,
            "memory_gb": 8,
            "max_workers": 5,
            "max_minutes": 60,
            "hourly_usd": 1,
            "budget_usd": 10,
        }
    )
    assert _command("check", "lab") == {"ok": True}
    actions.check.assert_called_once_with(compute.get_cloud("lab"))
    actions.launch.assert_not_called()
    actions.check.side_effect = ConfigError("Check failed.")
    refused = CliRunner().invoke(cli.app, ["cloud", "check", "lab"])
    assert refused.exit_code == ConfigError.exit_code
    assert refused.stdout == "" and refused.stderr.strip() == "ConfigError: Check failed."


def test_cli_uses_the_reviewed_approval_and_returns_json(actions):
    planned = _command("plan", *_ARGS)
    assert planned == _PREVIEW
    actions.preview.assert_called_once_with("lab", "input folder", 3)
    actions.launch.assert_not_called()
    actions.check.assert_not_called()
    assert _command("launch", *_ARGS, "--approve", planned["approval"]) == _RUN
    actions.launch.assert_called_once_with("lab", "input folder", 3, _APPROVAL)
    assert _command("status") == {"runs": [_RUN]}
    actions.recent.assert_called_once_with()
    assert _command("status", _RUN["run_id"]) == _RUN
    actions.status.assert_called_once_with(_RUN["run_id"])
    actions.down.assert_not_called()
    assert _command("down", _RUN["run_id"], "--yes") == _STOPPED
    actions.down.assert_called_once_with(_RUN["run_id"])


@pytest.mark.parametrize(
    "args",
    [
        ["launch", *_ARGS],
        ["launch", *_ARGS, "--approve", "not-an-approval"],
        ["launch", *_ARGS, "--approve", "x" * 64],
        ["launch", *_ARGS[:-1], "0", "--approve", _APPROVAL],
        ["plan", *_ARGS[:-1], "257"],
        ["down", _RUN["run_id"]],
    ],
)
def test_cli_rejects_missing_or_invalid_approval_and_excessive_workers(actions, args):
    result = CliRunner().invoke(cli.app, ["cloud", *args])
    assert result.exit_code == ConfigError.exit_code, result.output
    assert actions.mock_calls == []


def test_authenticated_gui_uses_identical_arguments_and_never_caches_runs(client, actions):
    def post(endpoint, body, expected):
        reply = client.post(f"{_URL}/{endpoint}", json=body, headers=_AUTH)
        assert reply.status_code == 200 and reply.cache_control.no_store
        assert reply.get_json() == expected

    post("plan", _PLAN, _PREVIEW)
    actions.preview.assert_called_once_with("lab", "input folder", 3)
    actions.launch.assert_not_called()
    post("launch", {**_PLAN, "approve": _APPROVAL}, _RUN)
    actions.launch.assert_called_once_with("lab", "input folder", 3, _APPROVAL)
    identity = {"run_id": _RUN["run_id"]}
    post("status", identity, _RUN)
    actions.status.assert_called_once_with(_RUN["run_id"])
    reply = client.get(f"{_URL}/runs", headers=_AUTH)
    assert reply.cache_control.no_store and reply.get_json() == {"runs": [_RUN]}
    actions.recent.assert_called_once_with()
    actions.down.assert_not_called()
    post("down", {**identity, "confirm": True}, _STOPPED)
    actions.down.assert_called_once_with(_RUN["run_id"])


def test_recovery_takes_only_an_existing_run_id_and_preserves_the_snapshot(client, actions):
    run_id = str(_RUN["run_id"])
    assert _command("recover", run_id) == _RUN
    actions.recover.assert_called_once_with(run_id)
    actions.recover.reset_mock()
    response = client.post(f"{_URL}/recover", json={"run_id": run_id}, headers=_AUTH)
    assert response.status_code == 200 and response.cache_control.no_store
    assert response.get_json() == _RUN
    actions.recover.assert_called_once_with(run_id)
    actions.launch.assert_not_called()
    actions.down.assert_not_called()
    actions.check.assert_not_called()

    actions.recover.side_effect = ConfigError("This run is stopping.")
    refused = CliRunner().invoke(cli.app, ["cloud", "recover", run_id])
    assert refused.exit_code == ConfigError.exit_code
    assert refused.stdout == "" and refused.stderr.strip() == "ConfigError: This run is stopping."
    error = client.post(f"{_URL}/recover", json={"run_id": run_id}, headers=_AUTH)
    assert error.status_code == 400
    assert error.get_json() == {"exit_code": 2, "error": "This run is stopping."}


def test_unauthorized_or_malformed_requests_never_reach_cloud_actions(client, actions):
    assert client.get(f"{_URL}/runs").status_code == 401
    for endpoint in ("plan", "launch", "status", "recover", "down"):
        path = f"{_URL}/{endpoint}"
        assert client.post(path, json={}).status_code == 401
        assert client.post(path, headers=_AUTH, json={}).status_code == 400
        assert client.post(path, headers=_AUTH, data='{"a":1,"a":2}').status_code == 400
    assert actions.mock_calls == []


@pytest.mark.parametrize(
    ("endpoint", "body"),
    [
        ("plan", {**_PLAN, "workers": True}),
        ("plan", {**_PLAN, "workers": 257}),
        ("plan", {**_PLAN, "workers": "3"}),
        ("plan", {**_PLAN, "directory": "bad\0path"}),
        ("plan", {**_PLAN, "name": "../etc"}),
        ("plan", {**_PLAN, "token": "PRIVATE"}),
        ("launch", _PLAN),
        ("launch", {**_PLAN, "approve": "PRIVATE"}),
        ("launch", {**_PLAN, "approve": _APPROVAL, "key": "PRIVATE"}),
        ("status", {"run_id": "../other"}),
        ("recover", {"run_id": "../other"}),
        ("recover", {"run_id": _RUN["run_id"], "confirm": True}),
        ("recover", {"run_id": _RUN["run_id"], "approve": _APPROVAL}),
        ("status", {"run_id": _RUN["run_id"], "provider": "aws"}),
        ("down", {"run_id": _RUN["run_id"]}),
        ("down", {"run_id": _RUN["run_id"], "confirm": True, "extra": "PRIVATE"}),
        *[
            ("down", {"run_id": _RUN["run_id"], "confirm": value})
            for value in (False, 1, "true", None)
        ],
    ],
)
def test_gui_requires_exact_fields_and_explicit_boolean_confirmation(
    client, actions, endpoint, body
):
    reply = client.post(f"{_URL}/{endpoint}", headers=_AUTH, json=body)
    assert reply.status_code == 400 and reply.get_json()["exit_code"] == ConfigError.exit_code
    assert "PRIVATE" not in reply.text
    assert actions.mock_calls == []


_ADD = [
    "add",
    "lab",
    "--provider",
    "aws",
    "--region",
    "us-east-1",
    "--cpus",
    "4",
    "--memory-gb",
    "16",
    "--max-workers",
    "2",
    "--max-minutes",
    "30",
    "--hourly-usd",
    "1",
    "--budget-usd",
    "2",
]


@pytest.mark.parametrize("with_gpu", [False, True])
def test_cli_manages_cpu_and_prepared_gpu_profiles_offline(actions, with_gpu):
    extra = ["--accelerator", "A100", "--gpus", "1", "--image-id", "ami-0123456789abcdef0"]
    assert _command(*_ADD, *(extra if with_gpu else [])) == {"added": "lab"}
    saved = compute.get_cloud("lab")
    assert saved.model_dump() == {
        "kind": "elastic",
        "name": "lab",
        "provider": "aws",
        "region": "us-east-1",
        "cpus": 4,
        "memory_gb": 16,
        "max_workers": 2,
        "max_minutes": 30,
        "hourly_usd": 1.0,
        "budget_usd": 2.0,
        "gpus": int(with_gpu),
        "accelerator": "A100" if with_gpu else None,
        "image_id": "ami-0123456789abcdef0" if with_gpu else None,
    }
    duplicate = CliRunner().invoke(cli.app, ["cloud", *_ADD])
    assert duplicate.exit_code == ConfigError.exit_code
    assert "already in use" in duplicate.stderr and compute.get_cloud("lab") == saved
    assert _command("remove", "lab") == {"removed": "lab"}
    assert compute.inventory()["clouds"] == [] and actions.mock_calls == []


def test_cli_remove_refuses_other_profile_kinds(actions):
    compute.add({"kind": "local", "name": "desk", "max_cores": 2})
    compute.add({"kind": "ibm", "name": "quantum", "account": "test", "instance": "lab"})
    original = compute.inventory()
    for name in ("desk", "quantum", "unknown", "here"):
        result = CliRunner().invoke(cli.app, ["cloud", "remove", name])
        assert result.exit_code == ConfigError.exit_code
        assert "Unknown cloud profile" in result.stderr
    assert compute.inventory() == original and actions.mock_calls == []


@pytest.mark.parametrize(
    "arguments",
    [
        _ADD[:-2],
        [*_ADD, "--gpus", "1"],
        [*_ADD[:-1], "nan"],
        [*_ADD, "--api-key", "unused"],
        [*_ADD, "--image-id", "https://PRIVATE@example.com/"],
    ],
)
def test_cli_rejects_incomplete_or_unsafe_cloud_profiles(actions, arguments):
    result = CliRunner().invoke(cli.app, ["cloud", *arguments])
    assert result.exit_code == ConfigError.exit_code and "PRIVATE" not in result.output
    assert compute.inventory()["clouds"] == [] and actions.mock_calls == []
