"""Verify literal forwarding and error propagation without invoking a real distribution."""

from __future__ import annotations

import subprocess
from unittest.mock import Mock

import pytest
from typer.testing import CliRunner

from chemrefine import cli, runtime, wsl
from chemrefine.recovery import Action


def _invoke(*args):
    return CliRunner().invoke(cli.app, ["wsl", *args])


@pytest.fixture
def bridge(tmp_path, monkeypatch):
    root = tmp_path / "Windows folder"
    path = root / "System32" / "wsl.exe"
    path.parent.mkdir(parents=True)
    path.touch()
    monkeypatch.setenv("SYSTEMROOT", str(root))
    monkeypatch.delenv("PROCESSOR_ARCHITEW6432", raising=False)
    monkeypatch.setattr(runtime, "windows", lambda: True)
    call = Mock(return_value=Mock(returncode=0))
    monkeypatch.setattr(subprocess, "run", call)
    return path, call


def test_lookup_uses_only_windows_system_directories(bridge, monkeypatch):
    path, call = bridge
    assert wsl.wsl_executable() == str(path)
    monkeypatch.setenv("PROCESSOR_ARCHITEW6432", "AMD64")
    assert wsl.wsl_executable() is None
    native = path.parents[1] / "Sysnative" / "wsl.exe"
    native.parent.mkdir()
    native.touch()
    assert wsl.wsl_executable() == str(native)
    monkeypatch.chdir(path.parent)
    monkeypatch.setenv("PATH", str(path.parent))
    monkeypatch.setenv("SYSTEMROOT", ".")
    assert wsl.wsl_executable() is None
    monkeypatch.setattr(runtime, "windows", lambda: False)
    assert wsl.wsl_executable() is None
    result = _invoke("run", "input.yaml")
    assert result.exit_code == 2 and "WSL2" in result.output
    call.assert_not_called()


@pytest.mark.parametrize("action", [a.value for a in Action])
def test_each_driver_action_is_forwarded_explicitly(bridge, action):
    path, call = bridge
    result = _invoke(action, "study A/input.yaml", "--dry-run")
    assert result.exit_code == 0, result.output
    call.assert_called_once_with(
        [str(path), "--exec", "chemrefine", action, "study A/input.yaml", "--dry-run"], check=False
    )


def test_linux_flags_and_paths_are_never_reparsed_by_the_wrapper(bridge):
    path, call = bridge
    forwarded = ["rerun", "--compute", "here", "--", "path with spaces/input.yaml", "step $1"]
    result = _invoke(
        "--distribution",
        "Ubuntu Lab-24.04",
        "--directory",
        "/mnt/c/my study",
        "--python",
        "/opt/env one/bin/python3.12",
        *forwarded,
    )
    assert result.exit_code == 0, result.output
    call.assert_called_once_with(
        [
            str(path),
            "--distribution",
            "Ubuntu Lab-24.04",
            "--cd",
            "/mnt/c/my study",
            "--exec",
            "/opt/env one/bin/python3.12",
            "-I",
            "-m",
            "chemrefine",
            *forwarded,
        ],
        check=False,
    )


@pytest.mark.parametrize(
    "args", [("gui", "--no-browser"), ("run", "--help"), ("validate", "x.yaml")]
)
def test_gui_and_child_options_are_preserved(bridge, args):
    path, call = bridge
    result = _invoke(*args)
    assert result.exit_code == 0, result.output
    call.assert_called_once_with([str(path), "--exec", "chemrefine", *args], check=False)


@pytest.mark.parametrize(
    "args",
    [
        ("unsupported",),
        ("wsl", "run"),
        ("--distribution", "--user", "run"),
        ("--distribution", "trailing ", "run"),
        ("--directory", "C:\\Users\\Alex", "run"),
        ("--directory", "/x/../y", "run"),
        ("--directory", "//other", "run"),
        ("--directory", "/new\nline", "run"),
        ("--python", "python3", "run"),
        ("--python", "/bin/sh", "run"),
    ],
)
def test_unsafe_or_ambiguous_launches_refused(bridge, args):
    _, call = bridge
    result = _invoke(*args)
    assert result.exit_code == 2, result.output
    call.assert_not_called()


def test_failed_launcher_and_linux_exit_codes(bridge):
    _, call = bridge
    call.side_effect = OSError("missing")
    failure = _invoke("schema")
    assert failure.exit_code == 2 and "Cannot start" in failure.output
    call.side_effect = None
    for code in (7, 126, 127):
        call.return_value.returncode = code
        result = _invoke("history", "input.yaml")
        assert result.exit_code == code
        assert ("--python" in result.output) == (code in (126, 127))
