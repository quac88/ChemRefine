"""Pool CLI tests use temporary private profiles. All external operations are doubles."""

from __future__ import annotations

import json
import subprocess
from unittest.mock import Mock

import pytest
from typer.testing import CliRunner

from chemrefine import cli, compute, pool, tofu
from chemrefine.errors import ConfigError


@pytest.fixture(autouse=True)
def offline(tmp_path, monkeypatch):
    monkeypatch.setenv("HOME", str(tmp_path))
    monkeypatch.setenv("XDG_CONFIG_HOME", str(tmp_path / "config"))
    monkeypatch.setenv("XDG_STATE_HOME", str(tmp_path / "state"))
    forbidden = Mock(side_effect=AssertionError("CLI attempted a live operation"))
    monkeypatch.setattr(subprocess, "Popen", forbidden)
    monkeypatch.setattr(subprocess, "run", forbidden)
    yield
    forbidden.assert_not_called()


def _command(*args):
    result = CliRunner().invoke(cli.app, ["pool", *args])
    assert result.exit_code == 0, result.output
    assert not result.stderr and "PRIVATE" not in result.stdout
    return json.loads(result.stdout)


def test_offline_pool_from_inventory_to_reviewed_batch(tmp_path, monkeypatch):
    """Plan two real input folders, with only the OpenTofu inventory read mocked."""
    aliases = Mock(return_value=["PRIVATE-node-a", "PRIVATE-node-b"])
    monkeypatch.setattr(tofu, "outputs", aliases)
    imported = _command("import-tofu", "demo", "--prefix", "fleet", "--cpus", "2")
    assert imported == {"profiles": ["fleet-000", "fleet-001"]}
    aliases.assert_called_once_with("demo")
    assert compute.get_target("fleet-001").host == "PRIVATE-node-b"

    assert _command("list") == []
    definition = _command(
        "add",
        "lab",
        "--member",
        "fleet-000=10",
        "--member",
        "fleet-001=10",
        "--strategy",
        "time",
        "--max-cpus",
        "4",
        "--deadline-minutes",
        "20",
        "--max-workers",
        "2",
    )
    assert _command("list") == [definition]
    source = tmp_path / "batch"
    for name in ("second", "first"):
        folder = source / name
        folder.mkdir(parents=True)
        (folder / "input.yaml").write_text("input: seed.xyz\nsteps: [{step: 1, engine: fake}]\n")
        (folder / "seed.xyz").write_text("1\nHydrogen\nH 0 0 0\n")
    plan = _command("plan", "lab", str(source))
    assert plan["sources"] == ["first", "second"]
    assert (plan["workflows"], plan["workers"], plan["forecast_minutes"]) == (2, 2, 10)
    assert (plan["cpus"], plan["gpus"], plan["estimated_usd"]) == (4, 0, 0)
    assert {(a["profile"], a["jobs"]) for a in plan["assignments"]} == {
        ("fleet-000", 1),
        ("fleet-001", 1),
    }
    narrowed = _command("plan", "lab", str(source), "--workers", "1")
    assert (narrowed["workers"], narrowed["forecast_minutes"]) == (1, 20)
    assert len(plan["approval"]) == 64 and plan["digest"] != narrowed["digest"]
    assert not (tmp_path / "state").exists()
    assert _command("remove", "lab") == {"removed": "lab"} and _command("list") == []
    assert compute.get_target("fleet-000").max_cores == 2


def test_cli_member_timing_and_price_syntax():
    compute.add({"name": "desk", "kind": "ssh", "host": "PRIVATE-desk", "max_cores": 1})
    result = _command(
        "add",
        "lab",
        "--member",
        "here=3,1",
        "--member",
        "desk=4,2,0.25",
        "--deadline-minutes",
        "30",
        "--max-cpus",
        "2",
        "--budget-usd",
        "1.5",
    )
    assert result["members"] == [
        {"profile": "here", "minutes": 3, "startup_minutes": 1, "hourly_usd": 0},
        {"profile": "desk", "minutes": 4, "startup_minutes": 2, "hourly_usd": 0.25},
    ]
    assert result["policy"]["budget_usd"] == 1.5
    assert not result["policy"]["allow_cloud"]


@pytest.mark.parametrize("invalid", ["here", "here=bad", "here=2,1,0,5", "here=2,1,bad", "here=0"])
def test_bad_member_never_creates_a_pool(invalid):
    result = CliRunner().invoke(
        cli.app,
        [
            "pool",
            "add",
            "broken",
            "--member",
            invalid,
            "--max-cpus",
            "4",
            "--deadline-minutes",
            "20",
        ],
    )
    assert result.exit_code == ConfigError.exit_code
    assert result.stderr.startswith("ConfigError:") and result.stdout == ""
    assert _command("list") == []


def test_cli_launch_and_lifecycle_use_exact_approval_and_saved_run_id(monkeypatch):
    approval = "a" * 64
    run_id = "b" * 20
    run = {"run_id": run_id, "state": "pending"}
    actions = Mock()
    for name in ("launch", "status", "recover", "stop", "recent"):
        method = getattr(actions, name)
        method.return_value = [run] if name == "recent" else run
        monkeypatch.setattr(pool, name, method)
    result = CliRunner().invoke(cli.app, ["pool", "launch", "lab", "my batch"])
    assert result.exit_code == 2 and actions.mock_calls == []
    assert _command("launch", "lab", "my batch", "--approve", approval, "--workers", "3") == run
    actions.launch.assert_called_once_with("lab", "my batch", 3, approval)
    assert _command("status") == {"runs": [run]}
    actions.recent.assert_called_once_with()
    for command in ("status", "recover", "stop"):
        assert _command(command, run_id) == run
        getattr(actions, command).assert_called_once_with(run_id)
    actions.launch.assert_called_once()


def test_failed_tofu_output_never_creates_profiles(monkeypatch):
    monkeypatch.setattr(tofu, "outputs", Mock(side_effect=ConfigError("Unverified deployment.")))
    result = CliRunner().invoke(
        cli.app, ["pool", "import-tofu", "lab", "--prefix", "n", "--cpus", "2"]
    )
    assert result.exit_code == 2 and result.stderr.strip() == "ConfigError: Unverified deployment."
    assert [target["name"] for target in compute.inventory()["targets"]] == ["here"]
