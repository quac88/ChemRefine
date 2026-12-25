"""Verified local wheel downloads, progress streaming and isolated remote setup tests."""

from __future__ import annotations

import hashlib
import io
import json
import os
import re
import subprocess
import threading
from pathlib import Path
from unittest.mock import Mock

import pytest
from typer.testing import CliRunner

from chemrefine import __version__, compute, compute_commands, paths, remote
from chemrefine import worker_progress as progress
from chemrefine import worker_setup as setup
from chemrefine import worker_wheels as wheels
from chemrefine.errors import ConfigError
from chemrefine.gui.app import create_app


def sha(data: bytes) -> str:
    """Hash tiny synthetic wheel contents."""
    return hashlib.sha256(data).hexdigest()


@pytest.fixture
def desktop(monkeypatch, tmp_path):
    for name in ("CONFIG", "STATE", "DATA"):
        monkeypatch.setenv("XDG_" + name + "_HOME", str(tmp_path / name))
    compute.add({"name": "ganymede", "host": "g2", "kind": "cluster", "max_cores": 4})
    monkeypatch.setattr(remote.shutil, "which", lambda cmd: str(tmp_path / "ssh"))
    monkeypatch.setattr(setup, "_wheel", lambda: (b"app", sha(b"app")))
    return tmp_path


@pytest.fixture
def archive(monkeypatch):
    record = wheels.Archive(
        path="/packages/ab/cc/" + "d" * 60 + "/example-1-py3-none-any.whl",
        size=5,
        sha256=sha(b"wheel"),
    )
    monkeypatch.setattr(wheels, "catalog", lambda *args: [record])
    return record


def test_pinned_platforms_and_extras_and_invalid_catalog(tmp_path, monkeypatch):
    for version in wheels.SUPPORTED:
        base = wheels.catalog(version, "core")
        full = wheels.catalog(version, "pyscf")
        assert len(base) == 28 and len(full) == 39 and full[:28] == base
        assert any(x.filename.startswith("pyscf-") for x in full[28:])
        assert all("arm64" not in x.filename and "cuda" not in x.filename for x in full)
    with pytest.raises(ConfigError, match="Offline setup"):
        wheels.catalog("unsupported", "pyscf")
    assert wheels.options()["pyscf"] == {"count": 39, "mib": 169}
    probe = Mock()
    monkeypatch.setattr(wheels.importlib, "import_module", probe)
    wheels.verify_backend("core")
    probe.assert_not_called()
    wheels.verify_backend("pyscf")
    probe.assert_called_once_with("pyscf")
    file = tmp_path / "bad"
    monkeypatch.setattr(wheels, "CATALOG", file)
    bad: dict
    for bad in ({}, {"targets": {"3.12": []}}, {"targets": {"3.12": ["missing.whl"]}, "files": {}}):
        file.write_text(json.dumps(bad))
        with pytest.raises(ConfigError, match="catalog"):
            wheels.catalog("3.12", "core")


def test_pypi_only_cache_repair_and_digest_guards(archive, desktop, monkeypatch):
    client = Mock()
    create = Mock(return_value=client)
    monkeypatch.setattr(wheels.http.client, "HTTPSConnection", create)
    resp = client.getresponse.return_value
    resp.status = 302
    with pytest.raises(ConfigError, match="download"):
        wheels._download(archive)
    assert create.call_args.args[0] == "files.pythonhosted.org"
    assert client.request.call_args.args == ("GET", archive.path)
    client.close.assert_called_once()
    resp.status = 200
    resp.read.return_value = b"WRONG"
    with pytest.raises(ConfigError, match="integrity"):
        wheels._verified(desktop, archive)
    resp.read.return_value = b"wheel"
    assert wheels._verified(desktop, archive) == (b"wheel", "downloaded")
    assert wheels._verified(desktop, archive) == (b"wheel", "cached")
    (desktop / archive.sha256).write_bytes(b"stale")
    assert wheels._verified(desktop, archive) == (b"wheel", "downloaded")
    assert resp.read.call_count == 3 and resp.read.call_args.args == (6,)
    monkeypatch.setattr(wheels.portable_files, "is_private", lambda _: False)
    with pytest.raises(ConfigError, match="permissions"):
        wheels._verified(desktop, archive)


def test_real_stream_protocol_offline_cli(desktop, archive, monkeypatch):
    monkeypatch.setattr(wheels, "_download", lambda item: b"wheel")
    calls = []

    def send(argv, **kwargs):
        calls.append(argv)
        assert argv[-2] == "g2" and "module load miniconda" in argv[-1]
        if len(calls) == 1:
            return subprocess.CompletedProcess([], 0, b"login banner\nworker-platform 3.12\n", b"")
        assert kwargs["timeout"] == 61 * 60 + 900 and kwargs["input"] is None
        source = kwargs["stdin"]
        assert source.read(3) == b"app"
        header = source.readline()
        assert json.loads(header) == ["3.12", [[archive.filename, 5, archive.sha256]]]
        assert sha(header) in argv[-1] and source.read() == b"wheel"
        matched = re.search(r"\b[0-9a-f]{24}\b", argv[-1])
        assert matched
        key = matched[0]
        for line in (
            "confidential",
            f"CR4 {key} unknown 0 0",
            f"CR4 {key} runtime 12 61",
            f"CR4 {key} heartbeat 10 0",
            f"CR4 {key} received 1 1",
            f"CR4 {key} ready 0 0",
            "chemrefine-worker " + __version__,
        ):
            os.write(kwargs["stdout"], (line + "\n").encode())
        return subprocess.CompletedProcess([], 0, None, b"confidential")

    monkeypatch.setattr(setup.subprocess, "run", send)
    args = [
        "install-worker",
        "--profile",
        "ganymede",
        "--extra",
        "pyscf",
        "--timeout-minutes",
        "61",
        "--offline",
    ]
    cli = CliRunner()
    assert cli.invoke(compute_commands.app, args).exit_code != 0
    assert not calls
    result = cli.invoke(compute_commands.app, [*args, "--confirm"])
    assert result.exit_code == 0, result.output
    assert len(calls) == 2 and "confidential" not in result.output
    assert "Verified download" in result.output and "Remote installation verified" in result.output
    (file,) = (paths.state_home() / "worker-setup").glob("*.json")
    assert "confidential" not in file.read_text() and "g2" not in file.read_text()
    journal = json.loads(file.read_text())
    assert journal["mode"] == "offline" and journal["timeout_minutes"] == 61
    assert journal["events"][-1]["stage"] == "complete"


@pytest.mark.parametrize(
    ("status", "diagnosis"), [(255, "unreachable"), (41, "Python"), (0, "Offline")]
)
def test_probe_stops_before_download_or_upload(desktop, monkeypatch, status, diagnosis):
    probe = Mock(return_value=subprocess.CompletedProcess([], status, b"noise", b"timed out"))
    monkeypatch.setattr(setup.subprocess, "run", probe)
    with pytest.raises(ConfigError, match=diagnosis):
        setup.install("ganymede", confirm=True, extra="core", mode="offline")
    probe.assert_called_once()


def test_log_id_and_boundaries(desktop, monkeypatch):
    msg = progress.Journal("ganymede", "core", "online", 1)
    msg.emit("child_exit", 1)
    assert not setup._read(io.BytesIO(b"crash\nCR4 " + b"0" * 24 + b" ready 0 0\n"), msg)
    assert msg.snapshot()["state"] == "running"
    for params in (
        {"mode": "something"},
        {"timeout_minutes": True},
        {"timeout_minutes": 181},
        {"timeout_minutes": 0},
    ):
        with pytest.raises(ConfigError, match="limit"):
            setup.Installation("ganymede", confirm=True, extra="core", **params)
    with pytest.raises(ConfigError, match="pyscf"):
        setup.Installation("ganymede", confirm=True, extra="pyscf-gpu", mode="offline")
    for err in (OSError("private"), RuntimeError("private")):
        monkeypatch.setattr(setup, "_send", Mock(side_effect=err))
        with pytest.raises(ConfigError, match="Setup log ID") as info:
            setup.install("ganymede", confirm=True, extra="core")
        assert "private" not in str(info.value)
    monkeypatch.setattr(progress.io, "atomic_write", Mock(side_effect=PermissionError))
    msg.end("")
    assert "save" in msg.snapshot()["message"]
    with pytest.raises(ConfigError, match="create"):
        setup.Installation("ganymede", confirm=True, extra="core")


def test_setup_status_is_private_nonblocking_and_never_replays(desktop, monkeypatch):
    origin = "http://127.0.0.1:32511"
    app = create_app(token="session", desktop=True)
    client = app.test_client()
    started, release = threading.Event(), threading.Event()
    calls = []

    def send(host, cluster, log):
        calls.append(host)
        log.emit("installing")
        started.set()
        release.wait(5)

    monkeypatch.setattr(setup, "_send", send)
    body = {
        "name": "ganymede",
        "host": "g2",
        "confirm": True,
        "extra": "pyscf",
        "mode": "offline",
        "timeout_minutes": 45,
    }

    def post(data, route="worker-start", origin_header=origin):
        return client.post(
            "/api/compute/" + route,
            base_url=origin,
            headers={"X-ChemRefine-Token": "session", "Origin": origin_header},
            json=data,
        )

    assert client.post("/api/compute/worker-start", json=body).status_code == 401
    assert post(body, origin_header="http://example.com").status_code == 400
    for override in ({"confirm": False}, {"name": None}, {"host": "changed"}, {"invalid": True}):
        assert post({**body, **override}).status_code == 400
    assert post({"attempt": 1}, "worker-status").status_code == 400
    assert post({"attempt": ""}, "worker-status").status_code == 400
    try:
        begin = post(body).get_json()
        assert started.wait(3)
        attempt = begin["attempt"]
        assert post(body).status_code == 400
        active = post({"attempt": attempt}, "worker-status").get_json()
        assert active["state"] == "running" and "python" not in active
        assert active["events"][-1]["stage"] == "installing"
        assert post({"attempt": "foreign"}, "worker-status").status_code == 400
        assert post({"attempt": ""}, "worker-status").get_json()["attempt"] == attempt
    finally:
        release.set()
    for thread in threading.enumerate():
        if thread.name == "worker-install":
            thread.join(3)
    finished = post({"attempt": attempt}, "worker-status")
    assert finished.get_json()["state"] == "complete"
    assert finished.get_json()["python"] == setup.worker_python()
    assert finished.cache_control.no_store
    assert calls == ["g2"]


def test_explicit_failure_signals_are_public(desktop, monkeypatch):
    monkeypatch.setattr(
        setup.subprocess,
        "run",
        Mock(return_value=subprocess.CompletedProcess([], 48, None, b"secret")),
    )
    task = setup.Installation("ganymede", confirm=True, extra="pyscf")
    task.run()
    state = task.snapshot()
    assert state["state"] == "failed" and "Time limit" in state["message"]
    assert "secret" not in Path(state["log"]).read_text()
    assert "Time limit" in Path(state["log"]).read_text()


def test_no_success_without_matching_acknowledgement(desktop, monkeypatch):
    monkeypatch.setattr(
        setup.subprocess, "run", Mock(return_value=subprocess.CompletedProcess([], 0, None, b""))
    )
    with pytest.raises(ConfigError, match="acknowledgement"):
        setup.install("ganymede", confirm=True, extra="core")


def test_invalid_lock_rejected_before_opening_remote_installer(desktop, archive, monkeypatch):
    monkeypatch.setattr(wheels, "_download", lambda item: b"wrong")
    probe = Mock(return_value=subprocess.CompletedProcess([], 0, b"worker-platform 3.12\n", b""))
    monkeypatch.setattr(setup.subprocess, "run", probe)
    with pytest.raises(ConfigError, match="integrity"):
        setup.install("ganymede", confirm=True, extra="pyscf", mode="offline")
    probe.assert_called_once()
    assert b"app" not in probe.call_args.args


def test_rejects_non_cdn_paths_in_catalog(archive):
    from pydantic import ValidationError

    for path in ("../unsafe.whl", "https://other.invalid/a.whl", archive.path + "?secret=1"):
        with pytest.raises(ValidationError):
            wheels.Archive(path=path, sha256=archive.sha256, size=3)
