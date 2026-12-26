"""Probe real engine registrations while isolating filesystem and process actions."""

from __future__ import annotations

import hashlib
import json
import sys
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import Mock

import pytest

from chemrefine import __version__, runtime, worker_wheels
from chemrefine import environments as env
from chemrefine.engines import _provision
from chemrefine.errors import ConfigError


@pytest.fixture
def desktop(tmp_path, monkeypatch):
    home = tmp_path / "base"
    monkeypatch.setenv("CHEMREFINE_HOME", str(home))
    monkeypatch.setenv("XDG_DATA_HOME", str(tmp_path / "data"))
    monkeypatch.setenv("CHEMREFINE_PYTHON", sys.executable)
    monkeypatch.setattr(
        env,
        "sys",
        SimpleNamespace(
            platform="linux",
            prefix=str(tmp_path / "python"),
            executable=sys.executable,
            version_info=(3, 12),
        ),
    )
    monkeypatch.setattr(env.runtime, "require_execution", lambda: None)
    monkeypatch.setattr(env.runtime, "windows", lambda: False)
    wheel = Path(env.sys.prefix) / "chemrefine-wheel" / f"chemrefine-{__version__}-py3-none-any.whl"
    wheel.parent.mkdir(parents=True)
    wheel.write_bytes(b"local")
    manifest = {
        "version": __version__,
        "application": {
            "wheel": wheel.name,
            "sha256": hashlib.sha256(wheel.read_bytes()).hexdigest(),
        },
    }
    (tmp_path / "manifest.json").write_text(json.dumps(manifest))
    return home


def test_engine_inventory_uses_registered_checks_and_companion_binaries(
    desktop, tmp_path, monkeypatch
):
    checks = env.probes()
    assert checks.keys() == _provision.known_backend_extras()
    assert "qiskit_ibm_runtime" in checks["qiskit-runtime"] and "mace" in checks["mlip-mace"]
    assert "pyscf" in checks["pyscf-gpu"]
    assert env.selected(desktop, "../outside") is None
    reader = tmp_path / "orca"
    reader.touch()
    monkeypatch.setattr(env.shutil, "which", lambda name: str(reader) if name == "orca" else None)
    info = env.inventory()
    assert all(item["state"] == "Available" for item in info["packages"])
    assert {"name": "orca", "path": None} in info["executables"]
    (tmp_path / "orca_2json").touch()
    assert {"name": "orca", "path": str(reader)} in env.inventory()["executables"]
    assert not env._pinned("mlip-chgnet")
    monkeypatch.setattr("platform.machine", lambda: "x86_64")
    assert env._pinned("pyscf")
    (tmp_path / "manifest.json").unlink()
    assert env.selected(desktop, "pyscf") is None
    assert all(item["state"] == "Check installation" for item in env.inventory()["packages"])
    (tmp_path / "manifest.json").write_text(
        '{"version":"wrong","application":{"sha256":"-","wheel":"invalid"}}'
    )
    with pytest.raises(ConfigError):
        env._app()


def test_isolated_install_and_repair_never_replace_active_copy_on_failure(desktop, monkeypatch):
    commands = []

    def fake(args, **kw):
        commands.append(args)
        if "venv" in args:
            p = runtime.env_python(Path(args[-1]))
            p.parent.mkdir()
            p.touch()
        assert "PRIVATE_TOKEN" not in kw["env"] and kw["stdin"] == -3
        return SimpleNamespace(returncode=0)

    monkeypatch.setenv("PRIVATE_TOKEN", "not for a worker")
    runner = Mock(side_effect=fake)
    monkeypatch.setattr(env.subprocess, "run", runner)
    monkeypatch.setattr(env, "_pinned", lambda _: True)
    file = worker_wheels.Archive(
        path="/packages/ab/cc/" + "1" * 60 + "/easy-1-py3-none-any.whl",
        size=4,
        sha256=hashlib.sha256(b"data").hexdigest(),
    )
    monkeypatch.setattr(worker_wheels, "catalog", lambda *args: [file])
    monkeypatch.setattr(worker_wheels, "_download", lambda _: b"data")
    events: list[str] = []

    def action(operation, copy=""):
        return env.manage(operation, "pyscf", copy, events.append)

    action("install")
    first = env.selected(desktop, "pyscf")
    assert first == _provision.backend_env_path("pyscf")
    assert first != _provision.backend_env_path("pyscf-gpu")
    assert "0/1" in events[1] and "1/1" in events[2] and "--no-index" in commands[1]
    assert commands[2][-1] == "check" and commands[3][-1] == "pyscf"
    compile(commands[3][commands[3].index("-c") + 1], "<probe>", "exec")
    action("verify")
    runner.side_effect = lambda *a, **k: SimpleNamespace(returncode=1)
    with pytest.raises(ConfigError):
        action("install")
    assert first == env.selected(desktop, "pyscf")
    runner.side_effect = fake
    monkeypatch.setattr(env, "_pinned", lambda _: False)
    action("install")
    assert any("https://pypi.org/simple" in cmd for cmd in commands)
    assert first != env.selected(desktop, "pyscf")
    package = next(row for row in env.inventory()["packages"] if row["extra"] == "pyscf")
    assert package["state"] == "Installed" and package["previous"] == [first.parent.name]
    action("restore", first.parent.name)
    assert env.selected(desktop, "pyscf") == first
    with pytest.raises(ConfigError):
        action("restore", "invalid")
    with pytest.raises(ConfigError):
        action("restore", "a" * 24)
    with pytest.raises(ConfigError):
        action("remove")
    env._app()[0].write_bytes(b"changed")
    with pytest.raises(ConfigError, match="wheel changed"):
        action("install")
    monkeypatch.setattr(env.portable_files, "is_private", lambda *a, **kw: False)
    with pytest.raises(ConfigError, match="permissions"):
        env.selected(desktop, "pyscf")
    monkeypatch.setattr(env.portable_files, "mkdir_private", lambda *a, **kw: None)
    with pytest.raises(ConfigError, match="private"):
        action("install")
