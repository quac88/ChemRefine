"""Check disposable loopback team authentication, credential rotation and transport bounds."""

from __future__ import annotations

import hashlib
import json
import os
import stat
import sys
import threading
from contextlib import contextmanager
from types import SimpleNamespace
from unittest.mock import Mock

import pytest
from werkzeug.serving import WSGIRequestHandler, make_server

from chemrefine import team_client, team_server
from chemrefine.errors import ConfigError, WriteRefusedError
from chemrefine.team import Artifact, Team
from chemrefine.team_objects import Payload


@pytest.fixture(autouse=True)
def isolated(tmp_path, monkeypatch):
    monkeypatch.setenv("HOME", str(tmp_path))
    monkeypatch.setenv("XDG_DATA_HOME", str(tmp_path))
    for name in ("DSN", "BUCKET", "PREFIX", "URL", "TOKEN_FILE"):
        monkeypatch.delenv("CHEMREFINE_TEAM_" + name, raising=False)


@pytest.fixture
def auth(tmp_path):
    token = tmp_path / "personal"
    fingerprint = team_server.generate_key(token)
    secret = token.read_text().strip()
    assert fingerprint == hashlib.sha256(secret.encode()).hexdigest()
    assert stat.S_IMODE(token.stat().st_mode) == 0o600
    registry = tmp_path / "users.json"
    registry.write_text(json.dumps({"alice": fingerprint}))
    registry.chmod(0o600)
    app = team_server.create_app(Team.local(tmp_path / "lab-db"), registry)
    return app, registry, token, secret


@contextmanager
def _loopback(app):
    class RequestHandler(WSGIRequestHandler):
        timeout = 3

    server = make_server("127.0.0.1", 0, app, request_handler=RequestHandler)
    thread = threading.Thread(target=server.serve_forever, kwargs={"poll_interval": 0.01})
    thread.start()
    try:
        yield f"http://127.0.0.1:{server.server_port}"
    finally:
        server.shutdown()
        thread.join(timeout=5)
        server.server_close()
        assert not thread.is_alive()


def test_loopback_transfer_auth_and_live_rotation(auth, tmp_path, monkeypatch, caplog):
    app, registry, token, secret = auth
    with _loopback(app) as url:
        monkeypatch.setenv("CHEMREFINE_TEAM_TOKEN_FILE", str(token))
        monkeypatch.setenv("CHEMREFINE_TEAM_URL", url)
        alice = team_client.connect(remote=True)
        assert alice.call("projects") == {"actor": "alice", "projects": []}
        assert alice.call("create", project="team")["role"] == "owner"
        raw = b"small test payload"
        digest = alice.send("team", raw)
        payload = Payload(size=len(raw), sha256=digest, chunks=(digest,))
        record = Artifact(key="trial", version="1", title="Example", payload=payload)
        result = alice.call("put", project="team", document=record.model_dump(mode="json"))
        assert result["revision"] == record.revision
        assert alice.fetch("team", record.revision, 0) == raw
        # An identity supplied by the client cannot replace the authenticated actor.
        with pytest.raises(ConfigError):
            alice.call("projects", actor="other")
        other = tmp_path / "replacement"
        registry.write_text(json.dumps({"bob": team_server.generate_key(other)}))
        with pytest.raises(ConfigError) as err:
            alice.call("projects")
        assert secret not in str(err.value)
        monkeypatch.setenv("CHEMREFINE_TEAM_TOKEN_FILE", str(other))
        bob = team_client.connect(remote=True)
        assert bob.identity != alice.identity
        assert bob.call("projects") == {"actor": "bob", "projects": []}
        with pytest.raises(ConfigError):
            bob.fetch("team", record.revision, 0)
        assert team_client.connect().call("projects") == {"actor": "local", "projects": []}
    assert secret not in caplog.text and other.read_text().strip() not in caplog.text


def test_registry_requires_one_matching_fingerprint_and_unique_actor(auth):
    app, registry, token, secret = auth
    original = registry.read_text()
    with pytest.raises(WriteRefusedError):
        team_server.generate_key(token)
    assert token.read_text().strip() == secret
    client = app.test_client()
    body = {"version": 1, "action": "projects"}
    for header in ("", "Basic invalid", "Bearer short", "Bearer " + "x" * 43):
        response = client.post("/v1/team", json=body, headers={"Authorization": header})
        assert response.status_code == 401
        assert response.cache_control.no_store
        assert response.get_json() == {"error": "Authorization required."}
    headers = {"Authorization": f"Bearer {secret}"}
    pin = json.loads(original)["alice"]
    for contents in (
        json.dumps({"alice": pin, "bob": pin}),
        json.dumps({"../bad": pin, "alice": 23, "chris": "★"}),
        '{"alice":"x","alice":"y"}',
        "[]",
    ):
        registry.write_text(contents)
        response = client.post("/v1/team", json=body, headers=headers)
        assert response.status_code == 401
        assert secret not in response.get_data(as_text=True)
    registry.write_text(original)
    registry.chmod(0o644)
    assert client.post("/v1/team", json=body, headers=headers).status_code == 401


def test_server_rejects_missing_fields_wrong_protocol_and_extra_parameters(auth):
    app, _, _, secret = auth
    client = app.test_client()
    headers = {"Authorization": f"Bearer {secret}"}
    assert client.get("/v1/team", headers=headers).status_code == 405
    assert client.post("/v1/team", data="{}", headers=headers).status_code == 400
    assert client.post("/v1/team?actor=x", json={}, headers=headers).status_code == 400
    for invalid in (
        {},
        {"version": True},
        {"version": 2},
        {"version": 1},
        {"version": 1, "actor": "bob", "action": "projects"},
    ):
        response = client.post("/v1/team", json=invalid, headers=headers)
        assert response.status_code == 400 and response.cache_control.no_store
    response = client.post(
        "/v1/team",
        data='{"version":1,"action":"projects","action":"create"}',
        content_type="application/json",
        headers=headers,
    )
    assert response.status_code in (200, 400) and "error" in response.get_json()
    # Nothing is created by an action lacking required fields.
    response = client.post("/v1/team", json={"version": 1, "action": "create"}, headers=headers)
    assert "error" in response.get_json()
    response = client.post("/v1/team", json={"version": 1, "action": "projects"}, headers=headers)
    assert response.get_json() == {"actor": "alice", "projects": []}


@pytest.mark.parametrize(("error", "status"), [(RuntimeError, 503), (ConfigError, 200)])
def test_server_never_discloses_backend_exceptions(auth, error, status):
    _, registry, _, secret = auth
    team = Mock()
    team.call.side_effect = error("internal database: " + secret)
    client = team_server.create_app(team, registry).test_client()
    response = client.post(
        "/v1/team",
        json={"version": 1, "action": "projects"},
        headers={"Authorization": f"Bearer {secret}"},
    )
    assert response.status_code == status and response.cache_control.no_store
    assert secret not in response.get_data(as_text=True)


def test_credentials_and_connection_configuration_are_private(tmp_path, monkeypatch):
    with pytest.raises(ConfigError):
        team_client.connect(remote=True)
    monkeypatch.setenv("CHEMREFINE_TEAM_URL", "https://example.invalid")
    monkeypatch.setenv("CHEMREFINE_TEAM_TOKEN_FILE", "relative")
    with pytest.raises(ConfigError):
        team_client.connect(remote=True)
    path = tmp_path / "token"
    monkeypatch.setenv("CHEMREFINE_TEAM_TOKEN_FILE", str(path))
    for data in (b"short", b"\xe2\x98\x83"):
        path.write_bytes(data)
        path.chmod(0o600)
        with pytest.raises(ConfigError, match="token"):
            team_client.connect(remote=True)
    link = tmp_path / "symlink"
    link.symlink_to(path)
    pipe = tmp_path / "fifo"
    os.mkfifo(pipe)
    extra = tmp_path / "hardlink"
    extra.hardlink_to(path)
    for bad in (link, path, extra, pipe):
        with pytest.raises(ConfigError, match="private"):
            team_client.private_file(bad)
    extra.unlink()
    with path.open("wb") as file:
        file.truncate(1048577)
    with pytest.raises(ConfigError):
        team_client.private_file(path)


@pytest.mark.parametrize(
    "url",
    [
        "https://name@example.invalid",
        "https://example.invalid/path",
        "https://example.invalid?q=1",
        "https://example.invalid/#x",
        "https:///",
        "http://example.invalid",
        "file:///tmp/private",
        "https://example.invalid:invalid",
    ],
)
def test_no_remote_cleartext_or_ambiguous_origins(monkeypatch, url):
    blocked = Mock(side_effect=AssertionError("no network"))
    monkeypatch.setattr(team_client.http.client, "HTTPConnection", blocked)
    monkeypatch.setattr(team_client.http.client, "HTTPSConnection", blocked)
    with pytest.raises(ConfigError):
        team_client.Client(url=url, token="a" * 43).call("projects")
    blocked.assert_not_called()


def test_https_header_size_bounds_bad_replies_and_no_redirects(monkeypatch):
    token = "a" * 43
    client = team_client.Client(url="https://example.invalid", token=token)
    connection = Mock()
    monkeypatch.setattr(team_client.http.client, "HTTPSConnection", connection)
    transport = connection.return_value
    response = transport.getresponse.return_value
    response.status = 307
    with pytest.raises(ConfigError, match="refused"):
        client.call("projects")
    connection.assert_called_once_with("example.invalid", None, timeout=180)
    transport.request.assert_called_once()
    sent = transport.request.call_args
    assert sent.args == ("POST", "/v1/team")
    assert sent.kwargs["headers"]["Authorization"] == "Bearer " + token
    assert token.encode() not in sent.kwargs["body"]
    response.read.assert_not_called()
    response.close.assert_called_once()
    transport.close.assert_called_once()
    response.status = 200
    for data in (
        b"[]",
        b'{"result":1,"result":2}',
        b"not JSON",
        b'{"error":"' + token.encode() + b'"}',
    ):
        response.read.return_value = data
        with pytest.raises(ConfigError) as error:
            client.call("projects")
        assert token not in str(error.value)
    monkeypatch.setattr(team_client, "MAX_REQUEST", 80)
    response.read.return_value = b"o" * 81
    with pytest.raises(ConfigError):
        client.call("projects")
    with pytest.raises(ConfigError, match="large"):
        client.call("put", project="team", document={"data": "x" * 80})
    transport.request.side_effect = OSError(token)
    with pytest.raises(ConfigError) as err:
        client.call("projects")
    assert token not in str(err.value)


def test_bad_chunk_receipts_and_payloads_are_handled(monkeypatch):
    client = team_client.Client(url="https://example.invalid", token="t" * 43)
    call = Mock()
    monkeypatch.setattr(client, "call", call)
    for document in ({"digest": "wrong"}, {}, {"digest": None}):
        call.return_value = document
        with pytest.raises(ConfigError):
            client.send("lab", b"sample")
    for document in ({"data": "not valid base64"}, {}, {"data": None}):
        call.return_value = document
        with pytest.raises(ConfigError):
            client.fetch("lab", "1" * 64, 0)


def test_coordinator_configuration_stays_on_loopback(auth, monkeypatch):
    _, registry, _, secret = auth
    monkeypatch.setitem(sys.modules, "waitress", None)
    with pytest.raises(ConfigError, match="extra"):
        team_server.serve(registry, 8080)
    start = Mock()
    monkeypatch.setitem(sys.modules, "waitress", SimpleNamespace(serve=start))
    with pytest.raises(ConfigError, match="Configure"):
        team_server.serve(registry, 8080)
    start.assert_not_called()
    store = Mock()
    database = Mock()
    monkeypatch.setattr(team_server, "Database", database)
    monkeypatch.setattr(team_server, "S3Objects", store)
    monkeypatch.setenv("CHEMREFINE_TEAM_DSN", "postgresql://private-test")
    monkeypatch.setenv("CHEMREFINE_TEAM_BUCKET", "private-test")
    team_server.serve(registry, 8080)
    store.assert_called_once_with("private-test", prefix="chemrefine")
    database.assert_called_once_with(dsn="postgresql://private-test")
    start.assert_called_once()
    settings = start.call_args.kwargs
    assert settings["host"] == "127.0.0.1" and settings["port"] == 8080
    assert (
        settings["expose_tracebacks"] is False
        and settings["max_request_body_size"] == team_server.MAX_REQUEST
    )
    assert secret not in str(start.call_args)
