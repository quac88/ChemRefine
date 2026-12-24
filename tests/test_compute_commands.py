"""Exercise the two CLI groups with a private profile store and offline IBM doubles."""

from __future__ import annotations

import json
from unittest.mock import Mock

import pytest
from typer.testing import CliRunner

from chemrefine import cli, compute, compute_ibm
from chemrefine.errors import ConfigError, WriteRefusedError

_SERVICE = {"kind": "ibm", "name": "lab", "account": "saved", "instance": "Lab Instance"}


@pytest.fixture(autouse=True)
def isolated_home(tmp_path, monkeypatch):
    monkeypatch.setenv("HOME", str(tmp_path))
    monkeypatch.setenv("XDG_CONFIG_HOME", str(tmp_path / "settings"))
    monkeypatch.setattr(cli, "execute", Mock(side_effect=AssertionError("unexpected execution")))
    yield
    cli.execute.assert_not_called()


def test_compute_list_is_offline_and_test_resolves_only_the_requested_service(monkeypatch):
    assert {"compute", "workflows"} <= cli.SUBCOMMANDS
    probe = Mock(return_value={"backends": ["ibm_lab"]})
    monkeypatch.setattr(compute_ibm, "check_ibm", probe)
    expected = compute.add(_SERVICE)
    runner = CliRunner()
    result = runner.invoke(cli.app, ["compute", "list"])
    assert result.exit_code == 0, result.output
    assert json.loads(result.stdout) == expected
    assert result.stderr == ""
    rejected = runner.invoke(cli.app, ["compute", "test", "here"])
    assert rejected.exit_code == ConfigError.exit_code
    assert "ConfigError: Unknown compute service" in rejected.stderr
    assert rejected.stdout == ""
    probe.assert_not_called()

    result = runner.invoke(cli.app, ["compute", "test", "lab"])
    assert result.exit_code == 0, result.output
    assert json.loads(result.stdout) == probe.return_value
    assert result.stderr == ""
    probe.assert_called_once_with("saved", "Lab Instance")

    probe.side_effect = ConfigError("Connection unavailable.")
    rejected = runner.invoke(cli.app, ["compute", "test", "lab"])
    assert rejected.exit_code == ConfigError.exit_code
    assert rejected.stderr.strip() == "ConfigError: Connection unavailable."
    assert rejected.stdout == ""


def test_setup_requires_both_selectors_and_has_no_key_option(monkeypatch):
    setup = Mock()
    monkeypatch.setattr(compute_ibm, "setup_ibm", setup)
    args = ["compute", "setup-ibm", "--account", "saved", "--instance", "Lab Instance"]
    runner = CliRunner()
    for malformed in (args[:-2], args[:2] + args[4:], [*args, "--api-key", "unused"]):
        assert runner.invoke(cli.app, malformed).exit_code == 2
    setup.assert_not_called()
    result = runner.invoke(cli.app, args)
    assert result.exit_code == 0, result.output
    setup.assert_called_once_with("saved", "Lab Instance")
    assert "Account saved" in result.stdout
    assert "Lab Instance" not in result.output
    assert compute.inventory()["services"] == []


def test_domain_errors_retain_exit_code_and_do_not_print_a_traceback(monkeypatch):
    failure = WriteRefusedError("Store unavailable.")
    monkeypatch.setattr(compute, "inventory", Mock(side_effect=failure))
    result = CliRunner().invoke(cli.app, ["compute", "list"])
    assert result.exit_code == failure.exit_code
    assert result.stdout == ""
    assert result.stderr.strip() == "WriteRefusedError: Store unavailable."


def test_query_bundled_workflows_as_json_and_readable_text():
    runner = CliRunner()
    command = ["workflows", "list", "--query", "ethylene glycol"]
    result = runner.invoke(cli.app, [*command, "--json"])
    assert result.exit_code == 0, result.output
    rows = json.loads(result.stdout)
    first = next(row for row in rows if row["id"] == "first-run")
    assert first["system"] == "Ethylene glycol"
    assert "input.yaml" in first["files"]
    readable = runner.invoke(cli.app, command)
    assert readable.exit_code == 0, readable.output
    assert readable.stdout.splitlines() == [
        f"{row['id']:24} {row['title']} ({row['system']})" for row in rows
    ]
    empty = runner.invoke(cli.app, ["workflows", "list", "--query", "no-such-workflow", "--json"])
    assert empty.exit_code == 0
    assert json.loads(empty.stdout) == []


def test_copy_materializes_an_unexecuted_workflow_and_refuses_to_overwrite(tmp_path):
    runner = CliRunner()
    dest = tmp_path / "a new project"
    command = ["workflows", "copy", "first-run", str(dest)]
    result = runner.invoke(cli.app, command)
    assert result.exit_code == 0, result.output
    assert result.stdout.strip() == str(dest / "input.yaml")
    assert (dest / "input.yaml").is_file()
    assert (dest / "step1.xyz").is_file()
    assert (dest / "templates").is_dir()
    assert not (dest / "outputs").exists()

    (dest / "input.yaml").write_text("preserve my work")
    rejected = runner.invoke(cli.app, command)
    assert rejected.exit_code == ConfigError.exit_code
    assert rejected.stderr.startswith("ConfigError:")
    assert rejected.stdout == ""
    assert (dest / "input.yaml").read_text() == "preserve my work"
