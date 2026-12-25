"""Exercise the full team CLI on isolated local projects with no provider access."""

from __future__ import annotations

import hashlib
import json
import os
import stat
from types import SimpleNamespace
from unittest.mock import Mock

import numpy as np
import pytest
from catalog_samples import manifest
from typer.testing import CliRunner

from chemrefine import cli, team_commands, team_objects, team_server
from chemrefine.catalog import Catalog
from chemrefine.errors import ConfigError
from chemrefine.team_client import connect
from chemrefine.team_records import Result


@pytest.fixture(autouse=True)
def isolated(tmp_path, monkeypatch):
    monkeypatch.setenv("HOME", str(tmp_path))
    monkeypatch.setenv("XDG_DATA_HOME", str(tmp_path / "storage"))
    for key in ("URL", "TOKEN_FILE", "DSN", "BUCKET", "PREFIX"):
        monkeypatch.delenv("CHEMREFINE_TEAM_" + key, raising=False)


def _call(*args, error=False):
    result = CliRunner().invoke(team_commands.app, list(map(str, args)))
    if error:
        assert result.exit_code == ConfigError.exit_code, (result.output, result.exception)
        assert not result.stdout
        return result.stderr
    assert result.exit_code == 0, (result.output, result.exception)
    assert not result.stderr
    return json.loads(result.stdout)


@pytest.fixture
def project(tmp_path):
    assert _call("create", "lab") == {"project": "lab", "role": "owner"}
    doc = Result(manifest=manifest())
    path = tmp_path / "draft.json"
    path.write_text(doc.model_dump_json())
    review = _call("review", path)
    assert review["document"] == doc.model_dump(mode="json")
    assert review["revision"] == doc.revision
    assert _call("put", "lab", path, "--approve", doc.revision) == {
        "revision": doc.revision,
        "created": True,
    }
    return doc


def test_releases_membership_scope_and_audit(project):
    result = CliRunner().invoke(cli.app, ["team", "list"])
    assert result.exit_code == 0, result.output
    assert json.loads(result.stdout) == {
        "actor": "local",
        "projects": [{"project": "lab", "role": "owner"}],
    }
    assert _call("grant", "lab", "other", "viewer") == {"user": "other", "role": "viewer"}
    assert {"user": "other", "role": "viewer"} in _call("members", "lab")["members"]
    assert (
        _call("search", "lab", "Example", "--kind", "result")["records"][0]["revision"]
        == project.revision
    )
    assert _call("show", "lab", project.revision) == project.model_dump(mode="json")
    assert _call("graph", "lab", project.revision, "--reverse")["edges"] == []
    options = ["lab", project.revision, "--audience", "other"]
    preview = _call("preview", *options)
    assert preview["audience"] == "other"
    assert _call("releases", "lab") == {"releases": []}
    assert "changed" in _call("publish", *options, "--approve", "wrong", error=True)
    assert (
        _call("publish", *options, "--approve", preview["approval"])["revision"] == project.revision
    )
    assert _call("releases", "lab", "--limit", 1)["releases"] == [
        {"audience": "other", "revision": project.revision, "records": 1}
    ]
    assert _call("withdraw", *options)["audience"] == "other"
    assert not _call("releases", "lab")["releases"]
    assert _call("revoke", "lab", "other")["role"] is None
    events = _call("audit", "lab", "--limit", 3)["events"]
    assert [row["action"] for row in events] == ["revoke", "withdraw", "publish"]


def test_restore_and_offline_bundle_roundtrip(project, tmp_path):
    catalog = Catalog(tmp_path / "private")
    catalog.initialize()
    result = _call("restore", "lab", project.revision, "--root", catalog.root)
    assert result["revision"] == project.manifest.revision
    assert catalog.get(result["revision"]) == project.manifest
    package = tmp_path / "bundle"
    assert _call("export", "lab", project.revision, package)["records"] == 1
    reviewed = _call("inspect", package)
    assert reviewed["revision"] == project.revision
    _call("create", "copy")
    assert _call("import", "copy", package, "--approve", reviewed["revision"])["created"] == 1
    assert _call("show", "copy", project.revision) == project.model_dump(mode="json")
    assert not _call("releases", "copy")["releases"]


def test_trajectory_review_upload_slice_and_full_download(project, tmp_path):
    path = tmp_path / "water.npy"
    xyz = np.arange(9 * 3 * 3, dtype="<f8").reshape(9, 3, 3)
    np.save(path, xyz, allow_pickle=False)
    args = [
        "lab",
        path,
        "traj",
        "1",
        "Water trajectory",
        "--unit",
        "angstrom",
        "--parent",
        "origin=" + project.revision,
    ]
    plan = _call("upload", *args)
    assert plan["document"]["payload"]["shape"] == [9, 3, 3]
    assert not _call("search", "lab", "--kind", "artifact")["records"]
    result = _call("upload", *args, "--approve", plan["revision"])
    artifact = result["revision"]
    assert result["created"] and artifact == plan["revision"]
    assert _call("graph", "lab", artifact)["edges"][0]["target"] == project.revision
    assert "result revision" in _call("restore", "lab", artifact, error=True)
    assert "artifact revision" in _call(
        "download", "lab", project.revision, tmp_path / "unused", error=True
    )
    dest = tmp_path / "retrieved"
    downloaded = _call("download", "lab", artifact, dest)
    assert downloaded["sha256"] == hashlib.sha256(path.read_bytes()).hexdigest()
    assert dest.read_bytes() == path.read_bytes()
    subset = tmp_path / "first.npy"
    assert _call("frames", "lab", artifact, 2, 5, subset) == {
        "shape": [3, 3, 3],
        "start": 2,
        "stop": 5,
        "unit": "angstrom",
    }
    assert np.array_equal(np.load(subset, allow_pickle=False), xyz[2:5])
    assert stat.S_IMODE(subset.stat().st_mode) == 0o600


def test_drafts_require_a_valid_review_and_exact_retrieved_revision(tmp_path, monkeypatch):
    path = tmp_path / "draft"
    assert "draft" in _call("review", path, error=True)
    path.write_text(Result(manifest=manifest()).model_dump_json())
    assert "Review" in _call("put", "lab", path, "--approve", "0" * 64, error=True)
    with monkeypatch.context() as patch:
        patch.setattr(team_commands, "MAX_REQUEST", 8)
        assert "draft" in _call("review", path, error=True)
    fifo = tmp_path / "no-block"
    os.mkfifo(fifo)
    assert "draft" in _call("review", fifo, error=True)
    with monkeypatch.context() as patch:
        # Simulate concurrent growth between opening the file and reading it.
        info = path.stat()
        changed = SimpleNamespace(st_mode=info.st_mode, st_size=info.st_size - 1)
        patch.setattr(
            team_commands, "os", SimpleNamespace(fdopen=os.fdopen, fstat=lambda fd: changed)
        )
        assert "draft" in _call("review", path, error=True)
    client = Mock()
    client.call.return_value = {"document": json.loads(path.read_bytes())}
    monkeypatch.setattr(team_commands, "connect", lambda remote: client)
    assert "match" in _call("show", "lab", "a" * 64, error=True)


def test_changed_file_and_incorrect_receipt_cannot_be_approved(tmp_path, monkeypatch):
    source = tmp_path / "record.bin"
    source.write_bytes(b"reviewed")
    args = ["lab", source, "data", "1", "Record"]
    assert "parent" in _call("upload", *args, "--parent", "bad", error=True)
    review = _call("upload", *args)
    assert "changed" in _call("upload", *args, "--approve", "0" * 64, error=True)
    _call("create", "lab")
    original = team_objects.upload
    reads = 0

    def mismatch(path, send, *, unit=None):
        nonlocal reads
        reads += 1
        current = original(path, send, unit=unit)
        if reads == 2:
            return current.model_copy(update={"sha256": "f" * 64})
        return current

    monkeypatch.setattr(team_objects, "upload", mismatch)
    assert "No record" in _call("upload", *args, "--approve", review["revision"], error=True)
    assert connect().call("search", project="lab")["records"] == []


def test_keygen_and_selected_server_configuration(tmp_path, monkeypatch):
    secret = tmp_path / "token"
    reply = _call("keygen", secret)
    token = secret.read_bytes().strip()
    assert reply == {"fingerprint": hashlib.sha256(token).hexdigest()}
    assert stat.S_IMODE(secret.stat().st_mode) == 0o600
    assert "CHEMREFINE_TEAM" in _call("list", "--remote", error=True)
    start = Mock()
    monkeypatch.setattr(team_server, "serve", start)
    keys = tmp_path / "keys"
    result = CliRunner().invoke(team_commands.app, ["serve", "--keys", str(keys), "--port", "8111"])
    assert result.exit_code == 0, result.output
    start.assert_called_once_with(keys, 8111)
