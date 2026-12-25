"""Native installed-wheel smoke cases and portable branches exercised on every host."""

from __future__ import annotations

import io as streams
import os
import subprocess
import sys
from pathlib import Path
from unittest.mock import Mock

import pytest
from catalog_samples import manifest

from chemrefine import (
    cloud_run,
    compute,
    input_tree,
    paths,
    platforms,
    pool,
    remote,
    remote_wire,
    runtime,
    team_client,
    team_records,
    tofu,
    workflows,
)
from chemrefine.catalog import Catalog, default_root
from chemrefine.errors import ConfigError
from chemrefine.gui.app import create_app


@pytest.fixture
def private(tmp_path, monkeypatch):
    """Exercise paths with whitespace and Unicode, without using the developer's storage."""
    home = tmp_path.resolve() / "Data café Å"
    home.mkdir()
    for name in ("HOME", "USERPROFILE", "LOCALAPPDATA"):
        monkeypatch.setenv(name, str(home))
    for area in ("CONFIG", "DATA", "STATE"):
        monkeypatch.setenv(f"XDG_{area}_HOME", str(home / area))
    return home


def test_user_storage_and_legacy_precedence(private, monkeypatch):
    for key in ("CONFIG", "DATA", "STATE"):
        monkeypatch.setenv(f"XDG_{key}_HOME", "relative")
    with monkeypatch.context() as mp:
        mp.setattr(sys, "platform", "darwin")
        root = private / "Library/Application Support/ChemRefine"
        assert paths.data_home() == root / "Data"
        assert paths.config_home() == root / "Config"
        assert paths.state_home() == root / "State"
        assert paths.backend_home() == root / "Data"
        legacy = private / ".local/share/chemrefine"
        legacy.mkdir(parents=True)
        assert paths.data_home() == legacy
        (private / ".chemrefine").mkdir()
        assert paths.backend_home() == private / ".chemrefine"
    with monkeypatch.context() as mp:
        mp.setattr(sys, "platform", "win32")
        assert paths.config_home() == private / "ChemRefine/Config"
        mp.setenv("LOCALAPPDATA", "relative")
        assert paths.state_home() == private / "AppData/Local/ChemRefine/State"
    with monkeypatch.context() as mp:
        mp.setattr(sys, "platform", "linux")
        assert paths.config_home() == private / ".config/chemrefine"


def test_installed_app_can_open_profiles_results_and_private_projects(private):
    """Real platform locks, database reindexing and file permissions, with no network."""
    from chemrefine import desktop

    assert callable(desktop.main)
    app = create_app(token="private-test", desktop=True, launch_code="test-launch")
    browser = app.test_client()
    for url in ("/", "/static/app.js"):
        with browser.get(url) as file:
            assert file.status_code == 200 and file.data
    response = browser.get("/api/bootstrap", headers={"X-ChemRefine-Launch": "test-launch"})
    assert response.status_code == 200
    assert response.json is not None
    assert response.json["capabilities"]["native_windows"] == (os.name == "nt")
    assert response.json["session_token"] == "private-test" and response.json["desktop"]
    assert (
        browser.get("/api/bootstrap", headers={"X-ChemRefine-Launch": "test-launch"}).status_code
        == 401
    )
    compute.add({"name": "office", "kind": "local", "max_cores": 2})
    assert compute.get_target("office").max_cores == 2
    compute.remove("office")
    db = Catalog(default_root())
    db.initialize()
    sample = manifest()
    assert db.ingest(sample)["created"]
    assert not db.ingest(sample)["created"]
    assert db.reindex() == db.verify()
    copy = private / "exported result.json"
    db.export(sample.revision, copy)
    assert not db.import_file(copy)["created"]
    assert db.get(sample.revision) == sample
    project = team_client.connect()
    project.call("create", project="lab")
    workflow = team_records.bundled_workflow("pyscf-water")
    row = workflow.model_dump(mode="json")
    assert project.call("put", project="lab", document=row)["revision"] == workflow.revision
    assert project.call("get", project="lab", revision=workflow.revision)["document"] == row


@pytest.mark.parametrize("windows", [False, True])
def test_portable_transfer_and_workflow_roundtrip(private, monkeypatch, windows):
    """Exercise both directory traversal implementations on Unix and the native one on Windows."""
    if os.name == "nt" and not windows:
        pytest.skip("The dir_fd implementation is POSIX-only.")
    monkeypatch.setattr(runtime, "windows", lambda: windows)
    folder = private / "Water study"
    workflows.copy_workflow("pyscf-water", folder)
    draft = team_records.read_workflow(folder, key="water", version="1", title="Water")
    team_records.checkout(draft, private / "copy")
    assert (
        team_records.read_workflow(private / "copy", key="water", version="1", title="Water")
        == draft
    )
    compute.add({"name": "desk", "kind": "ssh", "host": "lab-box", "max_cores": 2, "max_gpus": 0})
    review = remote.preview("desk", str(folder))
    assert review["workflows"] == 1
    assert all("\\" not in f for f in review["files"])
    stream = streams.BytesIO()
    digest = remote_wire.pack(folder, stream)
    stream.seek(0)
    remote_wire.unpack(stream, private / "received", digest)
    assert remote_wire.pack(private / "received") == digest
    assert (private / "received/input.yaml").read_bytes() == (folder / "input.yaml").read_bytes()


@pytest.mark.parametrize(
    "name",
    [
        "AUX",
        "NUL.txt",
        "Lpt1",
        "com1.LOG",
        "bad.",
        "bad ",
        "file:stream",
        "a/b",
        "..",
        "\\bad",
        "x?",
        "a|b",
    ],
)
def test_disallowed_input_names_are_never_opened(name):
    assert not input_tree.portable(name)
    with pytest.raises(ValueError), input_tree.file(Path.cwd(), name):
        pytest.fail("unsafe file")
    with pytest.raises(ValueError), input_tree.directory(Path(name), Path.cwd()):
        pytest.fail("unsafe directory")


def test_host_capabilities_and_fail_closed_operations(private, monkeypatch):
    monkeypatch.setattr(runtime, "windows", lambda: True)
    monkeypatch.setattr(platforms, "wsl_executable", lambda: None)
    monkeypatch.setattr(platforms.shutil, "which", lambda name: None)
    report = platforms.capabilities()
    assert not any(report[k] for k in ("run", "slurm", "remote", "cloud", "pools", "wsl"))
    assert "WSL" in str(report["message"])
    with pytest.raises(ConfigError, match="WSL"):
        pool.launch("missing", str(private), None, "0" * 64)
    with pytest.raises(ConfigError, match="WSL"):
        cloud_run.launch("missing", str(private), 1, "0" * 64)
    with pytest.raises(ConfigError, match="WSL"):
        tofu.plan("test", private, 2)
    assert not (private / "STATE").exists()
    monkeypatch.setattr(runtime, "windows", lambda: False)
    assert "Bash" in str(platforms.capabilities()["message"])


def test_remote_client_passes_only_required_windows_paths(monkeypatch, tmp_path):
    monkeypatch.setattr(runtime, "windows", lambda: True)
    monkeypatch.setattr(remote.shutil, "which", lambda _name: str(tmp_path / "ssh.exe"))
    monkeypatch.setenv("SystemRoot", str(tmp_path))
    monkeypatch.setenv("API_KEY", "secret")
    run = Mock(return_value=subprocess.CompletedProcess([], 0))
    monkeypatch.setattr(subprocess, "run", run)
    remote._ssh("desktop", streams.BytesIO(), streams.BytesIO())
    assert run.call_args.kwargs["env"]["SystemRoot"] == str(tmp_path)
    assert "API_KEY" not in run.call_args.kwargs["env"]
