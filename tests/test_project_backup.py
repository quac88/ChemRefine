"""Round-trip one pinned project through both storage planes without running its workflows."""

import base64
import json
import sqlite3
from collections.abc import Mapping
from concurrent.futures import ThreadPoolExecutor
from contextlib import closing
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import Mock

import pytest
from catalog_samples import manifest
from typer.testing import CliRunner

from chemrefine import project_backup as pb
from chemrefine import team, team_commands, team_objects
from chemrefine.catalog_models import canonical
from chemrefine.errors import ChemRefineError, ConfigError
from chemrefine.team_records import Result, bundled_workflow


@pytest.fixture
def store(tmp_path, monkeypatch):
    monkeypatch.setenv("XDG_DATA_HOME", str(tmp_path / "data"))
    monkeypatch.delenv("CHEMREFINE_TEAM_BACKUP_ROOT", raising=False)
    s = pb.operator(False)
    s.call("local", "create", project="lab")
    return s


def populate(store):
    def call(action, **data):
        return store.call("local", action, project="lab", **data)

    call("grant", user="reader", role="viewer")
    flow = bundled_workflow("pyscf-water")
    outcome = Result(manifest=manifest(), workflow=flow.revision)
    for doc in (flow, outcome):
        call("put", document=doc.model_dump(mode="json"))
    chunk = call("stage", data=base64.b64encode(b"raw").decode())["digest"]
    artifact = team.Artifact(
        key="attachment",
        version="1",
        title="data",
        payload=team_objects.Payload(sha256=chunk, size=3, chunks=(chunk,)),
    )
    call("put", document=artifact.model_dump(mode="json"))
    token = call("preview", revision=outcome.revision, audience="reader")
    call("publish", revision=outcome.revision, audience="reader", approve=token["approval"])
    return flow, outcome


def test_snapshot_restores_access_explicitly_and_keeps_graph(store, tmp_path):
    flow, result = populate(store)
    dest = tmp_path / "archive"
    with pytest.raises(ConfigError, match="owner"):
        pb.backup(store, "lab", "reader", dest)
    b = pb.backup(store, "lab", "local", dest)
    assert b["records"] == 3 and b["members"] == 2 and pb.inspect(dest)["digest"] == b["digest"]
    for name, actor, approve, acl in (
        ("lab", "local", b["digest"], False),
        ("new", "local", "bad", False),
        ("new", "other", b["digest"], True),
        ("new", "bad/name", b["digest"], False),
    ):
        with pytest.raises(ConfigError):
            pb.restore(store, dest, name, actor, approve, preserve_access=acl)
    restored = pb.restore(store, dest, "copy", "local", b["digest"])
    assert restored["restored"] == "copy" and not restored["preserved_access"]
    with pytest.raises(ConfigError):
        store.call("reader", "get", project="copy", revision=result.revision)
    with pytest.raises(ConfigError, match="already exists"):
        pb.restore(store, dest, "copy", "local", b["digest"])
    pb.restore(store, dest, "mirror", "local", b["digest"], preserve_access=True)
    assert (
        store.call("reader", "get", project="mirror", revision=result.revision)["document"][
            "workflow"
        ]
        == flow.revision
    )
    assert store.call("local", "audit", project="mirror")["events"][0]["action"] == "restore"
    with pytest.raises(ConfigError):
        pb.backup(store, "lab", "local", dest)
    with pytest.raises(ChemRefineError):
        pb.inspect(tmp_path / "bad")
    chunk = next(f for f in (dest / "objects").rglob("*") if f.is_file() and len(f.name) == 64)
    chunk.write_bytes(b"damaged")
    with pytest.raises(ChemRefineError):
        pb.restore(store, dest, "missing", "local", b["digest"])
    assert "missing" not in [
        item["project"] for item in store.call("local", "projects")["projects"]
    ]


def test_backfill_unique_storage_and_serialized_reservations(store):
    def call(action, **data):
        return store.call("local", action, project="lab", **data)

    flow = bundled_workflow("pyscf-water")
    call("put", document=flow.model_dump(mode="json"))
    with store.database.transaction() as db:
        db.execute("DELETE FROM cr_storage")
    original = call("usage")
    assert original["objects"] == 1
    cap = original["bytes"] + 5
    call("limit", size=cap)
    assert not call("put", document=flow.model_dump(mode="json"))["created"]
    for invalid in (-1, True, 4, None):
        with pytest.raises(ConfigError):
            call("limit", size=invalid)

    def upload(n):
        try:
            return call("stage", data=base64.b64encode(bytes([n]) * 5).decode())["digest"]
        except ConfigError:
            return None

    with ThreadPoolExecutor(max_workers=6) as pool:
        rows = list(pool.map(upload, range(6)))
    assert sum(x is not None for x in rows) == 1
    assert call("usage") == {"limit": cap, "objects": 2, "bytes": cap}
    assert call("limit", size=0)["limit"] == 0


def test_migration_and_repeated_open_and_retention(store, tmp_path, monkeypatch):
    root = store.database.root
    with closing(sqlite3.connect(root / "projects.sqlite3")) as db, db:
        for name in ("cr_extensions", "cr_storage", "cr_limits"):
            db.execute("DROP TABLE " + name)
    store = team.Team.local(root)
    assert store.call("local", "projects")["projects"] == [{"project": "lab", "role": "owner"}]
    assert pb.policy(store, "lab")["keep"] == 0
    pb.configure(store, "lab", "local", 2)
    first = pb.policy(store, "lab")
    old = Path(first["directory"]) / first["copies"][0]
    pb.checkpoint(store, "lab")
    assert pb.policy(store, "lab") == first and old.is_dir()
    for user in ("a", "b"):
        store.call("local", "grant", project="lab", user=user, role="viewer")
    new = pb.policy(store, "lab")
    assert len(new["copies"]) == 2 and not old.exists()
    with pytest.raises(ConfigError):
        pb.configure(store, "lab", "a", 1)
    with pytest.raises(ConfigError):
        pb.configure(store, "lab", "local", -1)
    with pytest.raises(ConfigError):
        pb.policy(store, "../../escaped")
    pb.configure(store, "lab", "local", 0)
    assert pb.policy(store, "lab")["copies"] == new["copies"]
    path = Path(new["directory"]) / "managed.json"
    path.write_text("{}")
    assert "backup_warning" in store.call("local", "revoke", project="lab", user="b")
    assert "b" not in [r["user"] for r in store.call("local", "members", project="lab")["members"]]
    with closing(sqlite3.connect(root / "projects.sqlite3")) as db, db:
        db.execute("UPDATE cr_extensions SET version=999")
    with pytest.raises(ConfigError, match="version"):
        team.Team.local(root)
    monkeypatch.setattr(pb.portable_files, "is_private", lambda *a, **kw: False)
    with pytest.raises(ConfigError, match="Unsafe"):
        pb.policy(store, "lab")


def test_malformed_object_index_and_invalid_metadata(store, tmp_path, monkeypatch):
    populate(store)
    dest = tmp_path / "snapshot"
    b = pb.backup(store, "lab", "local", dest)
    file = dest / "project.json"
    raw = file.read_bytes()
    meta = json.loads(raw)
    altered: Mapping[str, object]
    for altered in (
        {"members": []},
        {"quota": 1},
        {"releases": meta["releases"] * 2},
        {"chunks": []},
        {"events": meta["events"][1:]},
        {"records": meta["records"] * 2},
        {"releases": meta["releases"][:1]},
    ):
        file.write_bytes(canonical({**meta, **altered}))
        with pytest.raises(ChemRefineError):
            pb.inspect(dest)
    file.write_bytes(raw + b"\n")
    with pytest.raises(ConfigError, match="canonical"):
        pb.inspect(dest)
    file.write_bytes(raw)
    with monkeypatch.context() as m:
        m.setattr(pb, "_LIMIT", 2)
        with pytest.raises(ConfigError, match="manifest"):
            pb.inspect(dest)
        with pytest.raises(ConfigError, match=r"budget|limit"):
            pb.backup(store, "lab", "local", tmp_path / "excess")
    with monkeypatch.context() as m:
        m.setattr(store.objects, "put", lambda *a: "wrong")
        with pytest.raises(ConfigError, match="verification"):
            pb.restore(store, dest, "copy", "local", b["digest"])
    with monkeypatch.context() as m:
        m.setattr(store.objects, "get", lambda *a: b"wrong")
        with pytest.raises(ConfigError, match="object changed"):
            pb.backup(store, "lab", "local", tmp_path / "racing")
    with monkeypatch.context() as m:
        current = pb._read(store, "lab", "local")
        m.setattr(
            pb, "_read", Mock(side_effect=[current, current.model_copy(update={"generation": 500})])
        )
        with pytest.raises(ConfigError, match="changed"):
            pb.backup(store, "lab", "local", tmp_path / "concurrent")
    assert not (tmp_path / "concurrent").exists()


def test_operator_commands_and_offline_index(store, tmp_path, monkeypatch):
    runner = CliRunner()

    def run(*args):
        result = runner.invoke(team_commands.app, list(args))
        assert result.exit_code == 0, result.output
        return json.loads(result.output)

    assert run("storage", "lab")["objects"] == 0
    assert run("storage", "lab", "--limit-bytes", "1024")["limit"] == 1024
    assert run("retention", "lab", "2")["keep"] == 2
    dest = str(tmp_path / "archive")
    row = run("backup", "lab", dest)
    assert run("inspect-backup", dest)["digest"] == row["digest"]
    assert run("restore-backup", "copy", dest, "--approve", row["digest"])["restored"] == "copy"
    with pytest.raises(ConfigError, match="Configure"):
        pb.operator(True)
    monkeypatch.setenv("CHEMREFINE_TEAM_DSN", "test")
    monkeypatch.setenv("CHEMREFINE_TEAM_BUCKET", "data")
    monkeypatch.setattr("chemrefine.team_store.Database", lambda **_: SimpleNamespace(root=None))
    server = pb.operator(True)
    assert pb.policy(server, "lab") == {"keep": 0, "copies": []}


def test_retention_preserves_unrecognized_content_and_stale_targets(store, tmp_path, monkeypatch):
    old = tmp_path / "old"
    populate(store)
    backup = pb.backup(store, "lab", "local", old)
    key = backup["digest"]
    pb._retire(tmp_path / "missing", key)
    with pytest.raises(ConfigError, match="identity"):
        pb._retire(old, "e" * 64)
    foreign = old / "keep.me"
    foreign.touch()
    with pytest.raises(ConfigError, match="kept"):
        pb._retire(old, key)
    assert foreign.is_file()
    foreign.unlink()
    redirected = next((old / "objects" / "lab").iterdir())
    with monkeypatch.context() as m:
        original = Path.resolve
        m.setattr(
            Path,
            "resolve",
            lambda path, *a, **kw: tmp_path if path == redirected else original(path, *a, **kw),
        )
        with pytest.raises(ConfigError, match="redirected"):
            pb._retire(old, key)
    pb._retire(old, key)
    assert not old.exists()
    with pytest.raises(ConfigError, match="private"):
        pb.inspect(tmp_path / ".." / tmp_path.name)
    with monkeypatch.context() as m:
        m.setattr(pb, "backup", lambda *a: {"digest": "different"})
        with pytest.raises(ConfigError, match="changed"):
            pb.configure(store, "lab", "local", 3)
    snap = pb._read(store, "lab", "local")
    with pytest.raises(ConfigError, match="budget"):
        pb._verify(snap, SimpleNamespace(get=lambda *args: b""))
    wf = bundled_workflow("pyscf-water")
    alt = team.Workflow.model_validate_json(wf.model_dump_json()).model_copy(
        update={
            "inputs": (
                team.Edge(role="data", ordinal=0, target=wf.revision),
                team.Edge(role="data", ordinal=1, target=wf.revision),
            ),
            "version": "2",
        }
    )
    store.call("local", "put", project="lab", document=alt.model_dump(mode="json"))
    preview = store.call("local", "preview", project="lab", revision=alt.revision)
    store.call(
        "local", "publish", project="lab", revision=alt.revision, approve=preview["approval"]
    )
    assert pb.backup(store, "lab", "local", tmp_path / "second")["records"] == 4
