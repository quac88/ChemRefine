"""Credential probes use a simulated CLI. No SkyPilot installation or accounts required."""

from __future__ import annotations

import json
import subprocess
from unittest.mock import Mock

import pytest

from chemrefine import cloud_provider as provider
from chemrefine.compute import CloudProfile
from chemrefine.errors import ConfigError


@pytest.fixture(autouse=True)
def runner(monkeypatch, tmp_path):
    """Replace both executable discovery and execution, including on developer machines."""
    monkeypatch.setenv("HOME", str(tmp_path))
    monkeypatch.setattr(provider.shutil, "which", Mock(return_value="/bin/sky"))
    mock = Mock()
    monkeypatch.setattr(provider.subprocess, "run", mock)
    return mock


def _profile(cloud="aws"):
    return CloudProfile(
        kind="elastic",
        name="gpu",
        provider=cloud,
        region="US" if cloud == "runpod" else "west",
        cpus=4,
        memory_gb=16,
        accelerator="A100",
        gpus=1,
        max_workers=5,
        max_minutes=60,
        hourly_usd=1.2,
        budget_usd=6,
    )


def _result(stdout: bytes, code: int = 0):
    return subprocess.CompletedProcess([], code, stdout=stdout, stderr=b"PRIVATE")


@pytest.mark.parametrize(
    ("cloud", "key"),
    [
        ("aws", "AWS"),
        ("gcp", "GCP"),
        ("runpod", "RunPod"),
        ("do", "DO"),
        ("azure", "Azure"),
        ("oci", "OCI"),
    ],
)
def test_only_explicit_compute_capability_succeeds(cloud, key, runner, monkeypatch, capsys):
    payload = {"default": {key: ["storage", "compute"]}}
    runner.side_effect = [
        _result(b"skypilot, version 0.15.0\n"),
        _result(json.dumps(payload).encode()),
    ]
    for secret in (
        "AWS_SECRET_ACCESS_KEY",
        "QISKIT_IBM_TOKEN",
        "CHEMREFINE_LLM_API_KEY",
        "PYTHONPATH",
    ):
        monkeypatch.setenv(secret, "PRIVATE")
    monkeypatch.setenv("AWS_PROFILE", "team")
    monkeypatch.setenv("GOOGLE_APPLICATION_CREDENTIALS", "/gcp/identity")
    provider.check_cloud(_profile(cloud))
    version, check = runner.call_args_list
    assert version.args[0] == ["/bin/sky", "--version"]
    assert check.args[0] == ["/bin/sky", "check", cloud, "--workspace", "default", "-o", "json"]
    for invocation in (version, check):
        assert invocation.kwargs["stdin"] == subprocess.DEVNULL
        assert invocation.kwargs["stderr"] == subprocess.DEVNULL
        assert invocation.kwargs["stdout"] == subprocess.PIPE
        assert invocation.kwargs["timeout"] <= 60
        assert "PRIVATE" not in str(invocation)
    assert ("AWS_PROFILE" in check.kwargs["env"]) == (cloud == "aws")
    assert ("GOOGLE_APPLICATION_CREDENTIALS" in check.kwargs["env"]) == (cloud == "gcp")
    assert capsys.readouterr() == ("", "")


@pytest.mark.parametrize("path", [None, "./sky", "tools/sky"])
def test_missing_or_relative_cli_never_runs(path, runner, monkeypatch):
    monkeypatch.setattr(provider.shutil, "which", Mock(return_value=path))
    with pytest.raises(ConfigError, match=r"SkyPilot 0\.15"):
        provider.check_cloud(_profile())
    runner.assert_not_called()


@pytest.mark.parametrize(
    "version",
    [
        b"skypilot, version 0.14.3",
        b"skypilot, version 0.15.1.dev1",
        b"other, version 0.15.0",
        b"PRIVATE",
    ],
)
def test_wrong_tool_or_release_blocks_lookup(version, runner):
    runner.return_value = _result(version)
    with pytest.raises(ConfigError, match=r"SkyPilot 0\.15") as error:
        provider.check_cloud(_profile())
    assert "PRIVATE" not in str(error.value)
    runner.assert_called_once()


@pytest.mark.parametrize(
    "reply",
    [
        _result(b'{"default":{"AWS":["compute"]}}', code=1),
        _result(b'{"default":{"AWS":["storage"]}}'),
        _result(b'{"default":{"GCP":["compute"]}}'),
        _result(b'{"another":{"AWS":["compute"]}}'),
        _result(b'{"default":[]}'),
        _result(b'{"default":{"AWS":"compute"}}'),
        _result(b'{"default":{"AWS":["storage"],"AWS":["compute"]}}'),
        _result(b"PRIVATE"),
        OSError("PRIVATE"),
        subprocess.TimeoutExpired("PRIVATE", 60),
    ],
)
def test_failed_or_ambiguous_check_surfaces_no_provider_diagnostics(reply, runner, capsys, caplog):
    runner.side_effect = [_result(b"skypilot, version 0.15.2\n"), reply]
    with pytest.raises(ConfigError, match=r"sky check aws|timed out") as error:
        provider.check_cloud(_profile())
    assert "PRIVATE" not in str(error.value) + caplog.text
    assert capsys.readouterr() == ("", "")
    assert runner.call_count == 2
