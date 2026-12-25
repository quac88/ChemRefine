"""IBM connection commands always run against fakes and a temporary home."""

from __future__ import annotations

import json
import logging
import stat
import subprocess
import sys
import warnings
from types import SimpleNamespace
from unittest.mock import Mock

import pytest

from chemrefine import compute_ibm as ibm
from chemrefine.errors import ConfigError

_FAKE_KEY = "unit-test-private-value"


@pytest.fixture
def sdk(monkeypatch, tmp_path):
    monkeypatch.setenv("HOME", str(tmp_path))
    runtime = Mock()
    runtime.saved_accounts.return_value = {"test": {"token": _FAKE_KEY, "instance": "lab"}}
    service = runtime.return_value
    service.instances.return_value = [{"name": "lab", "crn": "crn:v1:lab"}]
    service.active_instance.return_value = "crn:v1:lab"
    service.backends.return_value = [
        SimpleNamespace(name="ibm_y"),
        SimpleNamespace(name="ibm_x"),
    ]
    monkeypatch.setattr(ibm, "version", lambda package: "0.50.1")
    module = SimpleNamespace(QiskitRuntimeService=runtime)
    monkeypatch.setattr(ibm, "import_module", lambda package: module)
    return runtime


@pytest.fixture
def account_file(sdk, tmp_path):
    dest = tmp_path / ".qiskit" / "qiskit-ibm.json"
    dest.parent.mkdir(mode=0o700)
    dest.write_text('{"original": {"is_default_account": true}}')
    dest.chmod(0o600)
    return dest


@pytest.fixture
def terminal(monkeypatch, sdk, capsys):
    monkeypatch.setattr(sys, "stdin", Mock())
    sys.stdin.readline.return_value = "yes\n"
    monkeypatch.setattr(type(sys.stderr), "isatty", lambda self: True)
    prompt = Mock(return_value=_FAKE_KEY)
    monkeypatch.setattr(ibm.getpass, "getpass", prompt)
    return prompt


@pytest.mark.parametrize("account,instance", [("", "a"), ("a", " "), ("a", "auto"), ("a\n", "a")])
def test_selectors_are_mandatory_before_any_import(monkeypatch, sdk, account, instance):
    monkeypatch.setattr(ibm, "version", Mock(side_effect=AssertionError))
    with pytest.raises(ConfigError):
        ibm.check_ibm(account, instance)
    ibm.version.assert_not_called()


@pytest.mark.parametrize("version", ["0.49.1", "0.50.1"])
def test_wrong_version_or_import_failure_is_actionable_and_sanitized(monkeypatch, sdk, version):
    monkeypatch.setattr(ibm, "version", lambda package: version)
    monkeypatch.setattr(ibm, "import_module", Mock(side_effect=ImportError(_FAKE_KEY)))
    with pytest.raises(ConfigError, match="pip install") as refused:
        ibm._probe_ibm("test", "lab")
    assert _FAKE_KEY not in str(refused.value)


@pytest.mark.parametrize("instance", ["lab", "crn:v1:lab"])
def test_check_is_named_read_only_and_returns_just_device_names(sdk, account_file, instance):
    sdk.saved_accounts.return_value["test"]["instance"] = instance
    original = account_file.read_bytes()
    assert ibm._probe_ibm("test", instance) == ["ibm_y", "ibm_x"]
    sdk.saved_accounts.assert_called_once_with(name="test", filename=str(account_file))
    sdk.assert_called_once_with(name="test", instance=instance, filename=str(account_file))
    service = sdk.return_value
    service.backends.assert_called_once_with(instance="crn:v1:lab", simulator=False)
    assert [call[0] for call in service.method_calls] == [
        "instances",
        "active_instance",
        "backends",
        "active_instance",
    ]
    sdk.save_account.assert_not_called()
    assert account_file.read_bytes() == original


def test_check_never_creates_missing_sdk_storage(sdk, tmp_path):
    with pytest.raises(ConfigError, match="saved name"):
        ibm._probe_ibm("test", "lab")
    assert not (tmp_path / ".qiskit").exists()
    sdk.saved_accounts.assert_not_called()


@pytest.mark.parametrize("saved", [{}, {"test": {}}, {"test": {"instance": "other"}}])
def test_missing_account_or_instance_mismatch_prevents_connecting(sdk, account_file, saved):
    sdk.saved_accounts.return_value = saved
    with pytest.raises(ConfigError, match="matching instance"):
        ibm._probe_ibm("test", "lab")
    sdk.assert_not_called()


@pytest.mark.parametrize("change", ["absent", "ambiguous", "wrong", "switched"])
def test_rejects_ambiguous_instances_or_untrusted_output(sdk, account_file, change):
    service = sdk.return_value
    if change == "absent":
        service.instances.return_value = []
    elif change == "ambiguous":
        service.instances.return_value.append({"name": "lab", "crn": "crn:v1:other"})
    elif change == "wrong":
        service.active_instance.return_value = "crn:v1:other"
    else:
        service.active_instance.side_effect = ["crn:v1:lab", "crn:v1:other"]
    with pytest.raises(ConfigError, match="connection check failed"):
        ibm._probe_ibm("test", "lab")
    if change in {"absent", "ambiguous", "wrong"}:
        service.backends.assert_not_called()


def test_sdk_diagnostics_are_private_and_streams_and_logging_restored(
    sdk, account_file, capsys, caplog
):
    def fail(**kwargs):
        logging.error(_FAKE_KEY)
        print(_FAKE_KEY)
        print(_FAKE_KEY, file=sys.stderr)
        raise RuntimeError(_FAKE_KEY)

    sdk.side_effect = fail
    with pytest.raises(ConfigError, match="connection check failed") as refused:
        ibm._probe_ibm("test", "lab")
    logging.error("restored")
    print("after")
    print("restored", file=sys.stderr)
    assert capsys.readouterr() == ("after\n", "restored\n")
    assert caplog.messages == ["restored"]
    assert _FAKE_KEY not in str(refused.value)


@pytest.mark.parametrize("stream", ["stdin", "stderr"])
def test_setup_requires_a_terminal_before_asking_for_anything(monkeypatch, sdk, terminal, stream):
    monkeypatch.setattr(getattr(sys, stream), "isatty", lambda: False)
    with pytest.raises(ConfigError, match="interactive terminal"):
        ibm.setup_ibm("test", "lab")
    terminal.assert_not_called()
    sdk.save_account.assert_not_called()


def test_setup_rejects_sdk_default_alias(terminal):
    with pytest.raises(ConfigError, match="non-default"):
        ibm.setup_ibm("default-ibm-quantum-platform", "lab")
    terminal.assert_not_called()


def test_setup_requires_consent_before_prompting(sdk, tmp_path, terminal, capsys):
    sys.stdin.readline.return_value = "\n"
    with pytest.raises(ConfigError, match="cancelled"):
        ibm.setup_ibm("test", "lab")
    warning = capsys.readouterr().err
    assert "plain text" in warning and "trusted personal machine" in warning
    terminal.assert_not_called()
    sdk.save_account.assert_not_called()
    assert not (tmp_path / ".qiskit").exists()


def test_setup_never_allows_echoing_fallback(sdk, terminal):
    def fallback(prompt):
        warnings.warn("insecure fallback", ibm.getpass.GetPassWarning, stacklevel=1)
        pytest.fail("fallback must be refused before getpass can read echoed data")

    terminal.side_effect = fallback
    with pytest.raises(ConfigError, match="hidden API key"):
        ibm.setup_ibm("test", "lab")
    sdk.save_account.assert_not_called()


def test_setup_rejects_empty_key(sdk, terminal):
    terminal.return_value = ""
    with pytest.raises(ConfigError, match="nonempty"):
        ibm.setup_ibm("test", "lab")
    sdk.save_account.assert_not_called()


def test_save_new_account_then_add_another_preserving_private_sdk_file(
    sdk, terminal, tmp_path, capsys
):
    def save(**kwargs):
        path = tmp_path / kwargs.pop("filename")
        assert stat.S_IMODE(path.stat().st_mode) == 0o600
        assert kwargs.pop("overwrite") is False
        assert kwargs.pop("set_as_default") is False
        assert kwargs["channel"] == "ibm_quantum_platform"
        assert kwargs["token"] == _FAKE_KEY
        assert kwargs["instance"] == "lab"
        data = json.loads(path.read_text())
        data[kwargs.pop("name")] = kwargs
        path.write_text(json.dumps(data))

    sdk.save_account.side_effect = save
    dest = tmp_path / ".qiskit" / "qiskit-ibm.json"
    for name in ("test", "second"):
        ibm.setup_ibm(name, "lab")
        assert stat.S_IMODE(dest.stat().st_mode) == 0o600
    assert set(json.loads(dest.read_text())) == {"test", "second"}
    assert sdk.save_account.call_count == 2
    sdk.assert_not_called()
    assert _FAKE_KEY not in str(capsys.readouterr())


@pytest.mark.parametrize(
    "failure", ["duplicate", "linked", "unsafe_dir", "writable", "sdk", "raced"]
)
def test_failed_setup_leaves_other_accounts_intact(sdk, terminal, account_file, failure, capsys):
    expected = account_file.read_bytes()

    def fail(**kwargs):
        print(kwargs["token"])
        raise ValueError(kwargs["token"])

    def concurrent_save(**kwargs):
        account_file.write_bytes(b"{}")

    account = "test"
    if failure == "duplicate":
        account = "original"
    elif failure == "linked":
        other = account_file.rename(account_file.with_suffix(".old"))
        account_file.symlink_to(other)
    elif failure == "unsafe_dir":
        account_file.parent.chmod(0o777)
    elif failure == "writable":
        account_file.chmod(0o666)
    elif failure == "sdk":
        sdk.save_account.side_effect = fail
    else:
        expected = b"{}"
        sdk.save_account.side_effect = concurrent_save
    with pytest.raises(ConfigError, match="Could not save") as refused:
        ibm.setup_ibm(account, "lab")
    assert account_file.read_bytes() == expected
    assert _FAKE_KEY not in str(capsys.readouterr()) + str(refused.value)
    if failure in {"duplicate", "linked", "unsafe_dir", "writable"}:
        sdk.save_account.assert_not_called()


@pytest.mark.parametrize("problem", ["timeout", "launch", "failed", "bad-json", "unsafe", "type"])
def test_check_refuses_failures_and_invalid_worker_output(monkeypatch, sdk, problem):
    run = Mock()
    monkeypatch.setattr(ibm.subprocess, "run", run)
    if problem == "launch":
        run.side_effect = OSError(_FAKE_KEY)
    elif problem == "timeout":
        run.side_effect = subprocess.TimeoutExpired(_FAKE_KEY, timeout=60)
    else:
        output = {
            "failed": _FAKE_KEY,
            "bad-json": _FAKE_KEY,
            "unsafe": json.dumps(["one\ntwo"]),
            "type": "[null]",
        }
        run.return_value = SimpleNamespace(
            returncode=int(problem == "failed"), stdout=output[problem]
        )
    with pytest.raises(ConfigError) as refused:
        ibm.check_ibm("test", "lab")
    assert _FAKE_KEY not in str(refused.value)
    assert run.call_args.kwargs["timeout"] == 60
    assert run.call_args.kwargs["stderr"] == subprocess.DEVNULL
    assert json.loads(run.call_args.kwargs["input"]) == {"account": "test", "instance": "lab"}
    assert "lab" not in str(run.call_args.args)
    sdk.assert_not_called()


def test_worker_runs_in_isolation_without_credentials_or_network(
    monkeypatch, sdk, account_file, tmp_path, capsys
):
    # Both module and distribution metadata are fakes. Do not import any real provider.
    (tmp_path / "qiskit_ibm_runtime-0.50.1.dist-info").mkdir()
    (tmp_path / "qiskit_ibm_runtime-0.50.1.dist-info/METADATA").write_text(
        "Name: qiskit-ibm-runtime\nVersion: 0.50.1\n"
    )
    (tmp_path / "qiskit_ibm_runtime.py").write_text(
        """from types import SimpleNamespace
class QiskitRuntimeService:
    def __init__(self, **settings):
        assert settings["name"] == "test" and settings["instance"] == "lab"
        print("child-only output")
    @staticmethod
    def saved_accounts(**kwargs):
        return {"test":{"instance":"lab"}}
    def instances(self):
        return [{"crn":"crn:v1:lab", "name":"lab"}]
    def active_instance(self):
        return "crn:v1:lab"
    def backends(self, **selectors):
        return [SimpleNamespace(name=name) for name in ["ibm_y", "ibm_x", "ibm_y"]]
"""
    )
    from pathlib import Path

    source = Path(ibm.__file__).resolve().parents[1]
    monkeypatch.setenv("PYTHONPATH", f"{tmp_path}:{source}")
    monkeypatch.setattr(ibm.logging, "disable", Mock(side_effect=AssertionError))
    assert ibm.check_ibm("test", "lab") == {"backends": ["ibm_x", "ibm_y"]}
    assert capsys.readouterr() == ("", "")
    ibm.logging.disable.assert_not_called()
    sdk.assert_not_called()
