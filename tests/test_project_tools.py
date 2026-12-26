"""Desktop-only connections, owner authority, recovery and read-only reproduction."""

from pathlib import Path
from unittest.mock import Mock

import pytest
from catalog_samples import manifest

from chemrefine import project_backup, team_client
from chemrefine import team_connection as connection
from chemrefine import team_records as records
from chemrefine.errors import ConfigError
from chemrefine.gui import project_tools as tools
from chemrefine.gui.app import create_app

URL = "https://projects.example.invalid"
PRIVATE = "PRIVATETOKEN" + "a" * 44


@pytest.fixture
def state(monkeypatch, tmp_path):
    for key in ("STATE", "DATA", "CONFIG"):
        monkeypatch.setenv("XDG_" + key + "_HOME", str(tmp_path / key))
    for key in ("CHEMREFINE_TEAM_URL", "CHEMREFINE_TEAM_TOKEN_FILE"):
        monkeypatch.delenv(key, raising=False)
    client = create_app(token="session", desktop=True).test_client()
    origin = "http://127.0.0.1:46200"

    def post(endpoint, payload, status=200):
        result = client.post(
            "/api/" + endpoint,
            base_url=origin,
            json=payload,
            headers={"Origin": origin, "X-ChemRefine-Token": "session"},
        )
        assert result.status_code == status, result.data
        assert result.cache_control.no_store and PRIVATE not in result.text
        return result.get_json()

    return post


def test_team_secret_saved_only_in_vault_and_link_is_not_redirectable(state, monkeypatch, tmp_path):
    save, read, delete = Mock(), Mock(), Mock()
    monkeypatch.setattr(connection.credential_store, "save", save)
    monkeypatch.setattr(connection.credential_store, "get", read)
    monkeypatch.setattr(connection.credential_store, "delete", delete)
    endpoint = "compute/team-link"
    args = {"action": "link", "origin": URL, "confirm": True, "token": PRIVATE}
    assert state(endpoint, {"action": "status"}) == {"origin": "", "managed": False}
    for change in (
        {"confirm": False},
        {"origin": "http://not-private"},
        {"token": "bad"},
        {"extra": "data"},
    ):
        state(endpoint, {**args, **change}, 400)
    check = Mock(return_value={})
    monkeypatch.setattr(team_client.Client, "call", check)
    state(endpoint, args, 400)
    check.return_value = {"actor": "operator", "projects": []}
    with monkeypatch.context() as m:
        m.setattr(connection.wire, "save", Mock(side_effect=ConfigError("failed")))
        state(endpoint, args, 400)
        delete.assert_called_once()
    with monkeypatch.context() as m:
        m.setattr(connection.io, "absent", Mock(side_effect=[True, False]))
        state(endpoint, args, 400)
    result = state(endpoint, args)
    assert result["origin"] == URL and result["linked"]
    assert all(PRIVATE.encode() not in p.read_bytes() for p in tmp_path.rglob("*.json"))
    assert save.call_args.args[-1] == PRIVATE
    state(endpoint, args, 400)
    read.return_value = None
    state("team/projects", {"remote": True}, 400)
    read.return_value = PRIVATE
    assert state("team/projects", {"remote": True})["actor"] == "operator"
    forget = {"action": "forget", "origin": URL, "confirm": True}
    state(endpoint, {**forget, "origin": URL + ".test"}, 400)
    state(endpoint, forget)
    assert delete.call_count == 2
    with pytest.raises(ConfigError):
        connection.desktop_client()
    monkeypatch.setenv("CHEMREFINE_TEAM_URL", URL)
    assert state(endpoint, {"action": "status"})["managed"]
    state(endpoint, args, 400)


def test_owner_reviews_bind_member_and_quota_to_the_snapshot(state, tmp_path, monkeypatch):
    service = project_backup.operator(False)
    service.call("local", "create", project="lab")
    base = {"remote": False, "project": "lab"}

    def review(change, status=200):
        return state("team/review", {**base, "change": change}, status)

    def confirm(change, previous, status=200):
        return state(
            "team/confirm", {**base, "change": change, "approval": previous["approval"]}, status
        )

    grant = {"kind": "grant", "user": "ben", "role": "viewer"}
    data = review(grant)
    confirm({**grant, "role": "maintainer"}, data, 400)
    confirm(grant, data)
    confirm(grant, data, 400)
    for change in (
        {"kind": "revoke", "user": "no-user"},
        {"kind": "grant", "user": "local"},
        {"kind": "grant", "user": "empty"},
    ):
        review(change, 400)
    undo = {"kind": "revoke", "user": "ben"}
    confirm(undo, review(undo))
    limit = {"kind": "limit", "size": 1024 * 1024}
    confirm(limit, review(limit))
    assert state("team/management", base)["limit"] == 1024 * 1024
    with monkeypatch.context() as m:
        m.setattr(connection, "desktop_client", lambda: team_client.connect())
        assert "backups" not in state("team/management", {**base, "remote": True})
    service.call(
        "local",
        "put",
        project="lab",
        document=records.bundled_workflow("pyscf-water").model_dump(mode="json"),
    )
    review({"kind": "limit", "size": 1}, 400)
    with monkeypatch.context() as m:
        m.setattr(
            team_client.Client,
            "call",
            Mock(
                return_value={
                    "actor": "local",
                    "projects": [{"role": "maintainer", "project": "lab"}],
                }
            ),
        )
        review(grant, 400)
    t = "compute/project-tools"
    state(t, {"action": "retention", "project": "lab", "keep": 3}, 400)
    assert state(t, {"action": "retention", "project": "lab", "keep": 3, "confirm": True})["copies"]
    state(t, {"action": "backup", "project": "lab", "folder": "", "confirm": True}, 400)
    exported = state(
        t, {"action": "backup", "project": "lab", "folder": str(tmp_path), "confirm": True}
    )
    assert (
        state(t, {"action": "verify", "project": "lab", "folder": exported["folder"]})["digest"]
        == exported["digest"]
    )
    args = {"action": "restore", "project": "lab", "folder": exported["folder"], "confirm": True}
    state(t, args, 400)
    assert (
        state(t, {**args, "target": "fresh", "digest": exported["digest"]})["restored"] == "fresh"
    )


def test_reproduction_is_a_copy_and_never_a_run(state, tmp_path, monkeypatch):
    service = project_backup.operator(False)
    service.call("local", "create", project="lab")
    flow = records.bundled_workflow("pyscf-water")
    new = flow.model_copy(update={"version": "3"})
    linked = records.Result(manifest=manifest(), workflow=flow.revision)
    for doc in (flow, new, linked):
        service.call("local", "put", project="lab", document=doc.model_dump(mode="json"))
    t = "compute/project-tools"
    request = {"project": "lab", "revision": linked.revision, "remote": False}
    preview = state(t, {**request, "action": "files"})
    assert preview["workflow"] == flow.revision
    attempt = {**request, "action": "checkout", "folder": str(tmp_path), "approve": flow.revision}
    state(t, attempt, 400)
    saved = state(t, {**attempt, "confirm": True})
    assert Path(saved["path"]).is_file() and not Path(saved["path"]).with_name("outputs").exists()
    state(t, {**attempt, "confirm": True}, 400)
    comparison = {**request, "action": "compare", "other": new.revision}
    state(t, comparison, 400)
    state(t, {**comparison, "revision": new.revision}, 400)
    assert state(t, {**comparison, "revision": flow.revision})["changed"] == ["version"]
    service.call(
        "local",
        "put",
        project="lab",
        document=records.Result(manifest=manifest("e" * 32)).model_dump(mode="json"),
    )
    orphan = records.Result(manifest=manifest("d" * 32))
    service.call("local", "put", project="lab", document=orphan.model_dump(mode="json"))
    state(t, {**request, "action": "files", "revision": orphan.revision}, 400)
    assert (
        "workflow"
        in state(t, {**request, "action": "compare", "other": orphan.revision})["changed"]
    )
    with pytest.raises(ConfigError):
        tools.handle({"action": "invalid"})
    with monkeypatch.context() as m:
        client = Mock()
        client.call.return_value = {"document": new.model_dump(mode="json")}
        m.setattr(connection, "desktop_client", lambda: client)
        state(t, {**request, "action": "files", "remote": True}, 400)
