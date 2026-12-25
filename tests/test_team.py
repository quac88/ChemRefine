"""Transaction, visibility and pinning contracts on the same implementation used by the API."""

from __future__ import annotations

import base64
import hashlib
import sqlite3
from concurrent.futures import ThreadPoolExecutor
from contextlib import closing
from types import SimpleNamespace
from unittest.mock import MagicMock, Mock

import pytest
from catalog_samples import manifest

from chemrefine import team, team_store
from chemrefine.errors import CacheError, ConfigError, WriteRefusedError
from chemrefine.team import Artifact, Team, parse_document
from chemrefine.team_objects import Payload
from chemrefine.team_records import Dataset, Edge, Member, Result, bundled_workflow
from chemrefine.team_store import Database


@pytest.fixture
def workspace(tmp_path):
    service = Team.local(tmp_path / "projects")
    service.call("pi", "create", project="lab")
    for name, role in (
        ("reader", "viewer"),
        ("curator", "maintainer"),
        ("researcher", "contributor"),
    ):
        service.call("pi", "grant", project="lab", user=name, role=role)
    return service


def _call(service, action, actor="pi", **kw):
    return service.call(actor, action, project="lab", **kw)


def _put(service, doc, actor="pi"):
    return _call(service, "put", actor, document=doc.model_dump(mode="json"))


def _release(service, doc, audience="*"):
    review = _call(service, "preview", "curator", revision=doc.revision, audience=audience)
    _call(
        service,
        "publish",
        "curator",
        revision=doc.revision,
        audience=audience,
        approve=review["approval"],
    )
    return review


def test_isolated_roles_immutable_versions_and_conditional_publish(workspace):
    db = workspace
    assert db.call("other", "projects") == {"actor": "other", "projects": []}
    assert db.call("reader", "projects")["projects"] == [{"project": "lab", "role": "viewer"}]
    assert len(_call(db, "members")["members"]) == 4
    wf = bundled_workflow("pyscf-water")
    for action, actor, kwargs in [
        ("create", "reader", {}),
        ("members", "reader", {}),
        ("grant", "curator", {"user": "x", "role": "owner"}),
        ("revoke", "pi", {"user": "pi"}),
        ("grant", "pi", {"user": "x", "role": "admin"}),
        ("revoke", "pi", {"user": "none"}),
        ("search", "other", {}),
        ("search", "pi", {"limit": False}),
        ("search", "pi", {"kind": "run"}),
        ("get", "pi", {"revision": "../not-a-revision"}),
        ("unknown", "pi", {}),
        ("search", "pi", {"private_path": "/tmp/file"}),
    ]:
        with pytest.raises(ConfigError):
            _call(db, action, actor, **kwargs)
    with pytest.raises(ConfigError):
        db.call("pi", "create", project="../other")
    with pytest.raises(ConfigError):
        _put(db, wf, "reader")
    assert _put(db, wf, "researcher")["created"]
    assert not _put(db, wf, "researcher")["created"]
    with pytest.raises(ConfigError, match="conflict"):
        _put(db, wf.model_copy(update={"title": "Same version, different bytes"}))
    assert _call(db, "search", "reader")["records"] == []
    assert (
        _call(db, "search", "researcher", query="WATER", kind="workflow")["records"][0]["revision"]
        == wf.revision
    )
    assert _call(db, "search", query="%")["records"] == []
    with pytest.raises(ConfigError):
        _call(db, "get", "reader", revision=wf.revision)
    with pytest.raises(ConfigError):
        _call(db, "preview", "researcher", revision=wf.revision)
    approval = _call(db, "preview", revision=wf.revision)["approval"]
    _call(db, "grant", user="new", role="viewer")
    with pytest.raises(ConfigError, match="Review"):
        _call(db, "publish", revision=wf.revision, approve=approval)
    _release(db, wf, "reader")
    assert _call(db, "search", "new")["records"] == []
    assert _call(db, "get", "reader", revision=wf.revision)["document"] == wf.model_dump(
        mode="json"
    )
    _call(db, "revoke", user="reader")
    with pytest.raises(ConfigError):
        _call(db, "search", "reader")
    _call(db, "grant", user="reader", role="viewer")
    assert _call(db, "search", "reader")["records"] == []
    events = _call(db, "audit", limit=3)["events"]
    assert [e["action"] for e in events] == ["grant", "revoke", "publish"]
    assert _call(db, "releases")["releases"] == []


def test_diamond_repeated_occurrences_reverse_lookup_and_overlapping_access(workspace):
    db = workspace
    wf = bundled_workflow("pyscf-water")
    result = Result(manifest=manifest(), workflow=wf.revision)
    repeated = Member(result=result.revision, step=1, ordinal=0, split="train")
    collection = Dataset(
        key="water", title="Water cohort", version="v1", members=(repeated, repeated)
    )
    other = Result(manifest=manifest("9" * 32), workflow=wf.revision)
    for doc in (wf, result, collection, other):
        assert _put(db, doc)["created"]
    with pytest.raises(ConfigError):
        _call(db, "graph", "reader", revision=collection.revision)
    _release(db, wf, "reader")
    assert _call(db, "graph", "reader", revision=wf.revision, reverse=True)["edges"] == []
    review = _release(db, collection)
    assert len(review["records"]) == 3
    graph = _call(db, "graph", "reader", revision=collection.revision)
    assert [row["ordinal"] for row in graph["edges"][:2]] == [0, 1]
    assert {s["revision"] for s in graph["nodes"]} == {
        collection.revision,
        result.revision,
        wf.revision,
    }
    assert len(_call(db, "graph", "reader", revision=wf.revision, reverse=True)["edges"]) == 3
    assert len(_call(db, "graph", revision=wf.revision, reverse=True)["edges"]) == 4
    assert len(_call(db, "releases")["releases"]) == 2
    _call(db, "withdraw", revision=collection.revision)
    assert [x["revision"] for x in _call(db, "search", "reader")["records"]] == [wf.revision]
    with pytest.raises(ConfigError):
        _call(db, "withdraw", revision=collection.revision)
    assert (
        _call(db, "get", revision=collection.revision)["document"]["members"][0]["split"] == "train"
    )


def test_broken_dependency_and_cross_project_refs_refused(workspace):
    db = workspace
    result = Result(manifest=manifest())
    _put(db, result)
    db.call("pi", "create", project="other")
    derived = Result(
        manifest=manifest("1" * 32),
        parents=(Edge(target=result.revision, role="input", ordinal=0),),
    )
    with pytest.raises(ConfigError):
        db.call("pi", "put", project="other", document=derived.model_dump(mode="json"))
    with pytest.raises(ConfigError):
        _put(db, Result(manifest=manifest("2" * 32), workflow=result.revision))
    invalid = Dataset(
        key="bad",
        version="1",
        title="Missing data",
        members=(Member(result=result.revision, step=2, ordinal=0),),
    )
    with pytest.raises(ConfigError):
        _put(db, invalid)
    with pytest.raises(ConfigError):
        team.validate_dependencies(derived, {})
    with pytest.raises(ConfigError):
        parse_document({"kind": "workflow", "command": "run"})
    with pytest.raises(ConfigError):
        parse_document({**result.model_dump(mode="json"), "workflow": "f" * 64, "credential": "no"})
    _put(db, derived)
    assert _call(db, "graph", revision=derived.revision)["edges"][0]["target"] == result.revision


def _blob(data):
    key = hashlib.sha256(data).hexdigest()
    return Artifact(
        key="snapshot",
        version="1",
        title="Structure snapshot",
        payload=Payload(chunks=(key,), size=len(data), sha256=key),
    )


def test_chunk_ownership_and_revocation_during_a_transfer(workspace, monkeypatch):
    db = workspace
    data = b"immutable sample"
    artifact = _blob(data)
    text = base64.b64encode(data).decode()
    _call(db, "stage", data=text)
    with pytest.raises(ConfigError, match="Upload"):
        _put(db, artifact, "researcher")
    _put(db, artifact)
    with pytest.raises(ValueError):
        Artifact.model_validate({**artifact.model_dump(), "title": "private/path"})
    with pytest.raises(ConfigError):
        _call(db, "fetch", "reader", revision=artifact.revision, index=0)
    _release(db, artifact)
    assert _call(db, "fetch", "reader", revision=artifact.revision, index=0)["data"] == text
    with pytest.raises(ConfigError):
        _call(db, "fetch", "reader", revision=artifact.revision, index=1)
    original = db.objects.get

    def withdraw(project, key):
        value = original(project, key)
        _call(db, "withdraw", revision=artifact.revision)
        return value

    monkeypatch.setattr(db.objects, "get", withdraw)
    with pytest.raises(ConfigError, match="Access changed"):
        _call(db, "fetch", "reader", revision=artifact.revision, index=0)


def test_concurrent_import_and_failed_staging_leave_no_partial_publication(workspace, monkeypatch):
    db = workspace
    doc = bundled_workflow("pyscf-water")
    with ThreadPoolExecutor(max_workers=6) as pool:
        replies = list(pool.map(lambda _: _put(db, doc), range(9)))
    assert sum(row["created"] for row in replies) == 1
    assert sum(e["action"] == "put" for e in _call(db, "audit")["events"]) == 1
    with monkeypatch.context() as patch:
        patch.setattr(db.objects, "put", Mock(side_effect=CacheError("failed storage")))
        with pytest.raises(CacheError):
            _put(db, Result(manifest=manifest()))
    assert len(_call(db, "search")["records"]) == 1
    unrelated = Result(manifest=manifest())
    monkeypatch.setattr(
        db.objects, "get", lambda *args: team.canonical(unrelated.model_dump(mode="json"))
    )
    with pytest.raises(CacheError, match="revision"):
        _call(db, "get", revision=doc.revision)


def test_permissions_schema_and_connection_errors(tmp_path, monkeypatch):
    with pytest.raises(ConfigError):
        Database()
    with pytest.raises(ConfigError):
        Database(root=tmp_path, dsn="secret")
    with pytest.raises(ConfigError):
        Database(root=tmp_path / ".." / "outside")
    db = Team.local(tmp_path / "data")
    path = tmp_path / "data" / "projects.sqlite3"
    with closing(sqlite3.connect(path)) as conn, conn:
        conn.execute("UPDATE cr_schema SET version=2")
    with pytest.raises(ConfigError, match="version"):
        Team.local(path.parent)
    path.chmod(0o640)
    with pytest.raises(ConfigError, match="private"):
        Team.local(path.parent)
    with pytest.raises(ConfigError, match="transaction"), db.database.transaction() as session:
        session.execute("SELECT * FROM missing")
    path.unlink()
    with pytest.raises(WriteRefusedError):
        db.call("pi", "projects")
    monkeypatch.setattr(team_store, "import_module", Mock(side_effect=ImportError))
    with pytest.raises(ConfigError, match="team extra"):
        Database(dsn="secret")
    driver = SimpleNamespace(connect=Mock(side_effect=RuntimeError("secret")), Error=RuntimeError)
    monkeypatch.setattr(team_store, "import_module", lambda key: driver)
    with pytest.raises(ConfigError, match="PostgreSQL") as exc:
        Database(dsn="secret")
    assert "secret" not in str(exc.value)


def test_postgres_driver_uses_bound_parameters_and_postgres_transaction_locks(monkeypatch):
    # Exercise the optional driver's protocol on machines without a PostgreSQL server.
    driver = MagicMock()
    driver.Error = RuntimeError
    conn = driver.connect.return_value.__enter__.return_value
    conn.execute.return_value.fetchone.side_effect = [(1,), ("owner", 0)]
    monkeypatch.setattr(team_store, "import_module", lambda key: driver)
    database = Database(dsn="service=catalog")
    with database.transaction() as s:
        assert s.member("lab", "pi") == ("owner", 0)
        s.many("INSERT INTO t VALUES(?,?)", [("one", "two")])
    assert any("FOR UPDATE" in call.args[0] for call in conn.execute.call_args_list)
    conn.cursor.return_value.executemany.assert_called_once_with(
        "INSERT INTO t VALUES(%s,%s)", [("one", "two")]
    )


def test_cross_document_validation_including_canonical_fields():
    wf = bundled_workflow("pyscf-water")
    team.validate_dependencies(wf, {})
    linked = Result(manifest=manifest(), workflow=wf.revision)
    team.validate_dependencies(linked, {wf.revision: wf})
    stripped = wf.model_dump(mode="json")
    stripped.pop("tags")
    with pytest.raises(ConfigError):
        parse_document(stripped)


def test_hidden_consumers_cannot_exhaust_a_readers_traversal_budget(workspace, monkeypatch):
    db = workspace
    wf = bundled_workflow("pyscf-water")
    _put(db, wf)
    _release(db, wf)
    for i in range(3):
        _put(db, Result(manifest=manifest(str(i) * 32), workflow=wf.revision))
    monkeypatch.setattr(team, "_MAX_GRAPH", 2)
    visible = _call(db, "graph", "reader", revision=wf.revision, reverse=True)
    assert len(visible["nodes"]) == 1 and visible["edges"] == []
    with pytest.raises(ConfigError, match="relationships"):
        _call(db, "graph", revision=wf.revision, reverse=True)


def test_local_init_refuses_links_before_creating_any_file(tmp_path):
    root = tmp_path / "private"
    root.mkdir(mode=0o700)
    other = tmp_path / "outside"
    (root / "projects.sqlite3").symlink_to(other)
    with pytest.raises(ConfigError, match="private"):
        Team.local(root)
    assert not other.exists()
    root.chmod(0o755)
    with pytest.raises(ConfigError, match="directory"):
        Team.local(root)


def test_signed_zero_has_one_portable_edge_encoding():
    negative = Edge(target="b" * 64, role="input", ordinal=0, coefficient=-0.0)
    positive = Edge(target="b" * 64, role="input", ordinal=0, coefficient=0.0)
    assert negative.model_dump_json() == positive.model_dump_json()
