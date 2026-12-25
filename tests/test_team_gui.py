"""Project GUI permissions and immutable selectors, exercised without a network provider."""

from __future__ import annotations

import subprocess
from unittest.mock import Mock

import pytest
from catalog_samples import manifest

from chemrefine import team_client
from chemrefine.catalog import Catalog, default_root
from chemrefine.errors import ConfigError
from chemrefine.gui.app import create_app
from chemrefine.team import Team

_AUTH = {"X-ChemRefine-Token": "local"}
_LOCAL = {"remote": False, "project": "study"}
_KEY = "a" * 64
_WORKFLOW = {"kind": "workflow", "identifier": "pyscf-water"}
_CREATE = {"kind": "create"}


@pytest.fixture
def client(tmp_path, monkeypatch):
    monkeypatch.setenv("HOME", str(tmp_path))
    monkeypatch.setenv("XDG_DATA_HOME", str(tmp_path / "data"))
    monkeypatch.delenv("CHEMREFINE_TEAM_URL", raising=False)
    monkeypatch.delenv("CHEMREFINE_TEAM_TOKEN_FILE", raising=False)
    blocked = Mock(side_effect=AssertionError("should not launch a process or contact a service"))
    monkeypatch.setattr(subprocess, "Popen", blocked)
    monkeypatch.setattr(subprocess, "run", blocked)
    monkeypatch.setattr("http.client.HTTPSConnection", blocked)
    yield create_app(token="local").test_client()
    blocked.assert_not_called()


def _post(client, endpoint, data, code=200):
    r = client.post("/api/team/" + endpoint, headers=_AUTH, json=data)
    assert r.status_code == code, r.text
    assert r.cache_control.no_store
    assert "PRIVATE" not in r.text
    return r.get_json()


def _put(client, change, dest=_LOCAL):
    body = {**dest, "change": change}
    approval = _post(client, "review", body)["approval"]
    return _post(client, "confirm", {**body, "approval": approval})


def _member(result, split="train"):
    return {"result": result, "step": 1, "ordinal": 0, "split": split}


def _dataset(*members):
    return {
        "kind": "dataset",
        "key": "reference",
        "version": "1.0",
        "title": "Water results",
        "members": list(members),
    }


def test_project_lifecycle_including_immutable_order_and_exact_publication(client):
    local = Catalog(default_root())
    local.initialize()
    first, second = manifest(), manifest("b" * 32)
    for record in (first, second):
        local.ingest(record)
    assert _post(client, "projects", {"remote": False})["projects"] == []
    _put(client, _CREATE)
    assert _post(client, "projects", {"remote": False})["projects"] == [
        {"project": "study", "role": "owner"}
    ]
    assert "already exists" in _post(client, "review", {**_LOCAL, "change": _CREATE}, 400)["error"]
    workflow = _put(client, _WORKFLOW)["revision"]
    versions = [
        _put(client, {"kind": "result", "revision": m.revision, "workflow": workflow})["revision"]
        for m in (first, second)
    ]
    members = [_member(versions[1]), _member(versions[0], "test")]
    dataset = _dataset(*members)
    body = {**_LOCAL, "change": dataset}
    receipt = _post(client, "review", body)
    assert receipt["review"]["count"] == 2
    reordered = {**body, "change": _dataset(*reversed(members)), "approval": receipt["approval"]}
    assert "Review" in _post(client, "confirm", reordered, 400)["error"]
    assert not _post(client, "search", {**_LOCAL, "kind": "dataset"})["records"]
    revision = _post(client, "confirm", {**body, "approval": receipt["approval"]})["revision"]
    assert _put(client, dataset)["created"] is False
    query = {**_LOCAL, "revision": revision}
    doc = _post(client, "get", query)
    assert doc["summary"]["published"] is False
    assert [m["result"] for m in doc["document"]["members"]] == versions[::-1]
    assert [m["split"] for m in doc["document"]["members"]] == ["train", "test"]
    graph = _post(client, "graph", query)
    assert len(graph["edges"]) == 4 and len(graph["nodes"]) == 4
    assert _post(client, "search", {**_LOCAL, "kind": "dataset", "query": "reference"})[
        "records"
    ] == [doc["summary"]]
    publication = {"kind": "publish", "revision": revision}
    review = _post(client, "review", {**_LOCAL, "change": publication})
    assert {r["revision"] for r in review["review"]["records"]} == {workflow, revision, *versions}
    assert _put(client, publication)["revision"] == revision
    assert _post(client, "get", query)["summary"]["published"] is True
    _put(client, {"kind": "withdraw", "revision": revision})
    assert _post(client, "get", query)["summary"]["published"] is False


def test_invalid_dataset_request_rejected_before_registration(client):
    _put(client, _CREATE)
    bad = _dataset(_member(_KEY), _member(_KEY, "test"))
    assert (
        "Invalid project record" in _post(client, "review", {**_LOCAL, "change": bad}, 400)["error"]
    )
    assert _post(client, "search", _LOCAL)["records"] == []


def test_service_writes_require_review_of_the_same_scope_identity_and_session(
    client, monkeypatch, tmp_path
):
    """Review does not send any proposed document bytes to the service."""
    project = Team.local(tmp_path / "team")
    project.call("alice", "create", project="study")
    actor = "alice"
    proxy = Mock(identity="PRIVATE")
    proxy.call.side_effect = lambda op, **fields: project.call(actor, op, **fields)
    choose = Mock(return_value=proxy)
    monkeypatch.setattr(team_client, "connect", choose)
    dest = {**_LOCAL, "remote": True}
    body = {**dest, "change": _WORKFLOW}
    info = _post(client, "projects", {"remote": True})
    assert info["actor"] == "alice" and info["identity"] != "PRIVATE"
    review = _post(client, "review", body)
    assert review["review"]["files"] and review["review"]["identity"] == info["identity"]
    assert not any(c.kwargs for c in proxy.call.call_args_list)
    choose.assert_called_with(remote=True)
    confirmed = {**body, "approval": review["approval"]}
    other = create_app(token="local").test_client()
    _post(other, "confirm", confirmed, 400)
    _post(client, "confirm", {**confirmed, "remote": False}, 400)
    proxy.identity = "OTHER"
    _post(client, "confirm", confirmed, 400)
    assert not any(c.args[0] == "put" for c in proxy.call.call_args_list)
    proxy.identity = "PRIVATE"
    ref = _post(client, "confirm", confirmed)["revision"]
    assert proxy.call.call_args.kwargs["document"]["kind"] == "workflow"
    publication = {**dest, "change": {"kind": "publish", "revision": ref}}
    approved = _post(client, "review", publication)
    project.call("alice", "grant", project="study", user="bob", role="contributor")
    _post(client, "confirm", {**publication, "approval": approved["approval"]}, 400)
    assert not any(c.args[0] == "publish" for c in proxy.call.call_args_list)
    actor = "bob"
    assert "maintainer" in _post(client, "review", publication, 400)["error"]
    project.call("alice", "grant", project="study", user="bob", role="viewer")
    assert "write access" in _post(client, "review", body, 400)["error"]


def test_team_reader_never_falls_back_to_local_and_limits_pages(client, monkeypatch):
    error = _post(client, "projects", {"remote": True}, 400)
    assert error["exit_code"] == ConfigError.exit_code
    connection = Mock()
    connection.call.return_value = {"records": [{"key": str(i)} for i in range(26)]}
    monkeypatch.setattr(team_client, "connect", lambda remote: connection)
    page = _post(client, "search", {**_LOCAL, "offset": 25})
    assert page["more"] and len(page["records"]) == page["limit"] == 25
    connection.call.assert_called_once_with(
        "search", project="study", query="", kind=None, limit=26, offset=25
    )


@pytest.mark.parametrize(
    ("endpoint", "fields"),
    [
        ("projects", {"remote": False, "url": "PRIVATE"}),
        ("projects", {"remote": "true"}),
        ("projects?token=PRIVATE", {"remote": False}),
        ("search", {**_LOCAL, "offset": True}),
        ("search", {**_LOCAL, "query": "PRIVATE" * 40000}),
        ("get", {**_LOCAL, "revision": "../PRIVATE"}),
        ("graph", {**_LOCAL, "actor": "PRIVATE", "revision": _KEY}),
        ("review", {**_LOCAL, "change": {**_WORKFLOW, "files": ["PRIVATE"]}}),
        ("review", {**_LOCAL, "change": {"kind": "stage", "data": "PRIVATE"}}),
        ("review", {**_LOCAL, "change": {"kind": "grant", "user": "PRIVATE"}}),
        ("review", {**_LOCAL, "change": _dataset({**_member(_KEY), "ordinal": -1})}),
        ("review", {**_LOCAL, "change": _dataset(*[_member(_KEY)] * 1001)}),
        ("confirm", {**_LOCAL, "change": _CREATE, "approval": "PRIVATE"}),
    ],
)
def test_project_selector_gate_rejects_custom_services_and_uploads(
    client, monkeypatch, endpoint, fields
):
    connect = Mock(side_effect=AssertionError("unexpected connection"))
    monkeypatch.setattr(team_client, "connect", connect)
    assert client.post("/api/team/" + endpoint, json=fields).status_code == 401
    assert _post(client, endpoint, fields, 400)["exit_code"] == ConfigError.exit_code
    connect.assert_not_called()
