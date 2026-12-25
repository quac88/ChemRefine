"""The local GUI previews saved runs and accepts only its own reviewed revisions."""

from __future__ import annotations

import subprocess
from unittest.mock import Mock

import pytest
from catalog_samples import manifest

from chemrefine import workflows
from chemrefine.errors import ConfigError
from chemrefine.gui import catalog
from chemrefine.gui.app import create_app

_AUTH = {"X-ChemRefine-Token": "local"}
_PATH = "/api/catalog/"
_SELECTORS = {"config_path": "~/study/input.yaml", "producer": "lab-a", "label": "Water"}
_DIGEST = "3" * 64


@pytest.fixture
def client(monkeypatch, tmp_path):
    """Use private local paths and reject every attempt to launch work."""
    monkeypatch.setenv("HOME", str(tmp_path))
    monkeypatch.setenv("XDG_STATE_HOME", str(tmp_path / "state"))
    monkeypatch.setenv("XDG_CONFIG_HOME", str(tmp_path / "config"))
    workflows.copy_workflow("pyscf-water", tmp_path / "study")
    root = tmp_path / "catalog"
    monkeypatch.setattr(catalog, "default_root", lambda: root)
    forbidden = Mock(side_effect=AssertionError("unexpected job, SDK or subprocess"))
    monkeypatch.setattr(subprocess, "Popen", forbidden)
    monkeypatch.setattr(subprocess, "run", forbidden)
    yield create_app(token="local").test_client()
    forbidden.assert_not_called()


@pytest.fixture
def inspector(monkeypatch):
    preview = Mock(return_value=manifest(label="Water", producer="lab-a"))
    monkeypatch.setattr(catalog, "capture", preview)
    return preview


def _post(client, operation, fields, code=200):
    response = client.post(_PATH + operation, json=fields, headers=_AUTH)
    assert response.status_code == code, response.text
    assert response.cache_control.no_store
    assert "PRIVATE" not in response.text
    return response.get_json()


def _review(client):
    preview = _post(client, "preview", _SELECTORS)
    return {
        **_SELECTORS,
        "revision": preview["summary"]["revision"],
        "approval": preview["approval"],
    }


def test_session_gate_guards_every_operation(client, inspector):
    for name in ("search", "detail", "preview", "archive", "verify"):
        assert client.post(_PATH + name, json=_SELECTORS).status_code == 401
        assert client.get(_PATH + name, headers=_AUTH).status_code == 405
    inspector.assert_not_called()


def test_archive_once_then_search_inspect_and_verify(client, inspector, tmp_path):
    empty = _post(client, "search", {})
    assert empty == {"initialized": False, "rows": [], "more": False, "limit": 25}
    review = _review(client)
    assert inspector.call_args.args[0].output_dir == tmp_path / "study/outputs"
    assert inspector.call_args.args[1:] == ("lab-a", "Water")
    assert not catalog.default_root().exists()
    result = inspector.return_value
    assert review["revision"] == result.revision
    assert review["approval"] != review["revision"]
    saved = _post(client, "archive", review)
    assert saved["created"] is True and saved["revision"] == result.revision
    assert _post(client, "archive", review)["created"] is False
    assert inspector.call_count == 3
    query = {"query": "Water", "engine": "pyscf", "evidence": "cache", "offset": 0}
    assert _post(client, "search", query)["rows"] == [result.summary()]
    assert _post(client, "search", {**query, "offset": 1})["rows"] == []
    assert _post(client, "search", {**query, "evidence": "scientific"})["rows"] == []
    assert _post(client, "search", {**query, "engine": "other"})["rows"] == []
    assert _post(client, "search", {**query, "query": "Unknown"})["rows"] == []
    detail = _post(client, "detail", {"revision": result.revision})
    assert detail["summary"] == result.summary()
    assert detail["manifest"] == result.model_dump(mode="json")
    assert _post(client, "verify", {})["runs"] == 1


def test_pagination_queries_one_extra_record_and_returns_only_the_page(client, monkeypatch):
    db = Mock()
    db.initialized.return_value = True
    db.search.return_value = [{"revision": f"{i:064x}"} for i in range(26)]
    monkeypatch.setattr(catalog, "Catalog", lambda path: db)
    page = _post(client, "search", {"offset": 25})
    db.search.assert_called_once_with("", engine=None, evidence=None, offset=25, limit=26)
    assert page["rows"] == db.search.return_value[:25] and page["more"] is True


def test_changed_inputs_origin_or_gui_session_cannot_reuse_review(client, inspector):
    review = _review(client)
    for update in (
        {"config_path": "~/another.yml"},
        {"producer": "lab-b"},
        {"label": "Other"},
        {"revision": _DIGEST},
        {"approval": _DIGEST},
    ):
        refusal = _post(client, "archive", {**review, **update}, 400)
        assert "review" in refusal["error"]
    other = create_app(token="local").test_client()
    assert "review" in _post(other, "archive", review, 400)["error"]
    assert inspector.call_count == 1
    inspector.return_value = manifest(label="Water", producer="lab-a", run_id="b" * 32)
    assert "changed" in _post(client, "archive", review, 400)["error"]
    inspector.side_effect = ConfigError("Run has outstanding submissions.")
    assert "outstanding" in _post(client, "archive", review, 400)["error"]
    assert not catalog.default_root().exists()


@pytest.mark.parametrize(
    ("name", "fields"),
    [
        ("search", {"url": "PRIVATE"}),
        ("search", {"offset": True}),
        ("search", {"offset": -1}),
        ("search", {"query": "PRIVATE" * 4000}),
        ("search", {"engine": "../../PRIVATE"}),
        ("search", {"evidence": "unverified"}),
        ("search?db=PRIVATE", {}),
        ("verify", {"root": "/PRIVATE"}),
        ("detail", {"revision": "../PRIVATE"}),
        ("preview", {**_SELECTORS, "label": " PRIVATE"}),
        ("preview", {**_SELECTORS, "label": "PRIVATE\nrecord"}),
        ("preview", {**_SELECTORS, "label": "PRIVATE/record"}),
        ("preview", {**_SELECTORS, "config_path": "PRIVATE\0"}),
        ("preview", {**_SELECTORS, "producer": "PRIVATE/path"}),
        ("preview", {**_SELECTORS, "socket": "PRIVATE"}),
        ("archive", {**_SELECTORS, "revision": _DIGEST}),
        ("archive", {**_SELECTORS, "revision": _DIGEST, "approval": "PRIVATE"}),
    ],
)
def test_invalid_fields_never_trigger_capture_or_writes(client, inspector, name, fields):
    assert _post(client, name, fields, 400)["exit_code"] == ConfigError.exit_code
    inspector.assert_not_called()
    assert not catalog.default_root().exists()


def test_duplicate_selectors_are_refused(client, inspector):
    reply = client.post(_PATH + "preview", headers=_AUTH, data=b'{"label":"old","label":"PRIVATE"}')
    assert reply.status_code == 400 and "PRIVATE" not in reply.text
    inspector.assert_not_called()


def test_invalid_workflow_is_private_and_never_reaches_capture(client, inspector, tmp_path):
    (tmp_path / "study/input.yaml").write_text("charge: PRIVATE\nsteps: []\n")
    error = _post(client, "preview", _SELECTORS, 400)
    assert "saved workflow" in error["error"]
    inspector.assert_not_called()
    assert not catalog.default_root().exists()
