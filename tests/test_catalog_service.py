"""Project isolation, peer authentication, protocol bounds and catalog transfer integrity."""

from __future__ import annotations

import json
import os
import socket
import sqlite3
import stat
import tempfile
import threading
from concurrent.futures import ThreadPoolExecutor
from contextlib import contextmanager
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import Mock

import pytest
from catalog_samples import manifest

from chemrefine import catalog_service as service
from chemrefine.catalog import Catalog
from chemrefine.errors import CacheError, ChemRefineError, ConfigError

pytestmark = pytest.mark.skipif(not hasattr(socket, "SO_PEERCRED"), reason="Linux socket service")
_SELF = os.geteuid() if hasattr(os, "geteuid") else -1
_OTHER = 1204 if _SELF != 1204 else 1205


@pytest.fixture
def project(tmp_path, monkeypatch):
    monkeypatch.setattr(service, "default_root", lambda: tmp_path / "private")
    root = tmp_path / "published"
    db = Catalog(root)
    db.initialize()
    db.ingest(manifest())
    return root


@pytest.fixture
def endpoint():
    """Avoid exceeding the Unix path length under long CI checkout names."""
    with tempfile.TemporaryDirectory() as tmp:
        yield Path(tmp) / "catalog.sock"


@contextmanager
def _running(project, endpoint, uids=()):
    with service.listener(project, endpoint, uids) as server:
        thread = threading.Thread(target=server.serve_forever, kwargs={"poll_interval": 0.01})
        thread.start()
        try:
            yield server
        finally:
            server.shutdown()
            thread.join(timeout=3)


def _raw(endpoint, data):
    with socket.socket(socket.AF_UNIX, socket.SOCK_STREAM) as conn:
        conn.settimeout(2)
        conn.connect(str(endpoint))
        conn.sendall(data)
        conn.shutdown(socket.SHUT_WR)
        return conn.recv(1024)


def test_service_only_exposes_the_project_and_preserves_local_identity(project, endpoint):
    local = Catalog(service.default_root())
    local.initialize()
    unpublished = manifest("c" * 32, "Restricted")
    local.ingest(unpublished)
    public = manifest()
    with _running(project, endpoint, [_SELF, _OTHER]):
        assert stat.S_IMODE(endpoint.stat().st_mode) == 0o660
        assert service.search(endpoint, "Restricted") == []
        assert service.search(endpoint, "Example", evidence="cache", engine="pyscf") == [
            public.summary()
        ]
        assert service.search(endpoint, limit=1, offset=1) == []
        assert service.get(endpoint, public.revision) == public
        with pytest.raises(ConfigError, match="refused"):
            service.get(endpoint, unpublished.revision)
        with pytest.raises(ConfigError, match="refused"):
            service.pull(endpoint, unpublished.revision, local)
        assert service.pull(endpoint, public.revision, local) == {
            "revision": public.revision,
            "created": True,
        }
        assert not service.pull(endpoint, public.revision, local)["created"]
        assert local.get(public.revision) == public
        with ThreadPoolExecutor(max_workers=5) as clients:
            rows = list(clients.map(lambda _: service.search(endpoint), range(12)))
        assert rows == [[public.summary()]] * 12
    assert not endpoint.exists()
    assert Catalog(project).verify()["runs"] == 1
    assert local.verify()["runs"] == 2


def test_nonmember_cannot_access_records_even_with_a_spoofed_uid(project, endpoint, monkeypatch):
    with _running(project, endpoint, [_OTHER]) as server:
        forbidden = Mock(side_effect=AssertionError("unauthorized query"))
        monkeypatch.setattr(server.db, "search", forbidden)
        with pytest.raises(ConfigError):
            service.search(endpoint)
        forbidden.assert_not_called()
    with _running(project, endpoint):
        raw = json.dumps({"version": "catalog/1", "action": "search", "uid": _SELF}).encode()
        assert _raw(endpoint, raw) == b"-"


@pytest.mark.parametrize(
    "data",
    [
        b'{"version":"catalog/1","action":"search","action":"fetch"}',
        b'{"version":"catalog/1","action":"search","root":"/other"}',
        b'{"version":"catalog/1","action":"search","limit":true}',
        b'{"version":"catalog/1","action":"search","limit":101}',
        b'{"version":"catalog/1","action":"search","offset":-1}',
        b'{"version":"catalog/1","action":"fetch","revision":"../private"}',
        b'{"version":"catalog/1","action":"import","bundle":"payload"}',
        b'{"version":"catalog/1","action":"reindex"}',
        b'{"version":"catalog/1","action":"search"}{}',
        b'{"version":"catalog/2","action":"search"}',
        b'{"action":"search"}',
        b"\xff",
    ],
)
def test_protocol_rejects_ambiguous_selectors_before_lookup(project, endpoint, data, monkeypatch):
    with _running(project, endpoint):
        forbidden = Mock(side_effect=AssertionError("invalid request reached catalog"))
        for method in ["search", "get", "bundle"]:
            monkeypatch.setattr(Catalog, method, forbidden)
        assert _raw(endpoint, data) == b"-"
        forbidden.assert_not_called()


def test_service_does_not_publish_backend_failures_or_oversize_replies(
    project, endpoint, monkeypatch
):
    with _running(project, endpoint):
        monkeypatch.setattr(Catalog, "search", Mock(side_effect=RuntimeError("/private/password")))
        with pytest.raises(ConfigError) as error:
            service.search(endpoint)
        assert "private" not in str(error.value)
        monkeypatch.setattr(service, "MAX_BUNDLE_BYTES", 16)
        with pytest.raises(ConfigError, match="refused"):
            service.get(endpoint, manifest().revision)


def test_pull_refuses_wrong_revision_before_importing(project, endpoint, monkeypatch):
    local = Catalog(service.default_root())
    local.initialize()
    substitute = manifest("b" * 32, "Different")
    with _running(project, endpoint):
        wrong = Catalog(project).bundle(manifest().revision)
        monkeypatch.setattr(Catalog, "get", Mock(return_value=substitute))
        with pytest.raises(ConfigError, match="mismatch"):
            service.get(endpoint, manifest().revision)
        monkeypatch.setattr(Catalog, "bundle", Mock(return_value=wrong))
        with pytest.raises(ChemRefineError):
            service.pull(endpoint, "e" * 64, local)
    assert local.search() == []


def test_service_requires_protected_paths_and_dedicated_catalog(project, endpoint):
    private = service.default_root()
    Catalog(private).initialize()
    linked = private.parent / "redirect"
    linked.symlink_to(private)
    for root in [private, linked]:
        with pytest.raises(ConfigError, match="separate"), service.listener(root, endpoint):
            pytest.fail("private catalog exposed")
    for bad in [True, -1, 65534, 2**32 - 1]:
        with pytest.raises(ConfigError, match="UID"), service.listener(project, endpoint, [bad]):
            pytest.fail("invalid uid accepted")
    endpoint.parent.chmod(0o777)
    with pytest.raises(ConfigError, match="protected"), service.listener(project, endpoint):
        pytest.fail("unprotected socket")
    endpoint.parent.chmod(0o700)
    endpoint.write_text("keep")
    with pytest.raises(ConfigError, match="Cannot serve"), service.listener(project, endpoint):
        pytest.fail("existing socket entry replaced")
    assert endpoint.read_text() == "keep"
    endpoint.unlink()
    with service.listener(project, endpoint):
        endpoint.unlink()
        endpoint.write_text("replacement")
    assert endpoint.read_text() == "replacement"


def test_corrupt_summary_prevents_publication(project, endpoint):
    db = sqlite3.connect(project / "index.sqlite3")
    with db:
        db.execute("UPDATE runs SET summary=?", (json.dumps({"secret": "private path"}),))
    db.close()
    with pytest.raises(CacheError), service.listener(project, endpoint):
        pytest.fail("project with modified search data admitted")
    assert not endpoint.exists()


def test_client_refuses_unverified_service_and_unsafe_queries(project, endpoint, monkeypatch):
    with pytest.raises(ConfigError, match="unavailable"):
        service.search(endpoint)
    with pytest.raises(ConfigError, match="protected"):
        service.search(project)
    for query in ["../path", "x" * 129, "bad\tvalue"]:
        with pytest.raises(ConfigError, match="Invalid catalog"):
            service.search(endpoint, query)
    with _running(project, endpoint):
        monkeypatch.setattr(service, "_peer", lambda _: _OTHER)
        with pytest.raises(ConfigError, match="identity mismatch"):
            service.search(endpoint)
    monkeypatch.delattr(socket, "SO_PEERCRED")
    with pytest.raises(ConfigError, match="Linux"):
        service.search(endpoint)


def test_client_checks_search_and_manifest_types(endpoint, monkeypatch):
    for reply in [
        b"{}",
        b'{"runs":["bad"]}',
        b'{"runs":[{"revision":"bad"}]}',
        b'{"runs":"all"}',
        b'{"runs":[{},{}]}',
    ]:
        monkeypatch.setattr(service, "_request", Mock(return_value=reply))
        with pytest.raises(ConfigError, match="Malformed catalog search"):
            service.search(endpoint, limit=1)
    with pytest.raises(ConfigError, match="Malformed catalog manifest"):
        service.get(endpoint, manifest().revision)


def test_frames_have_absolute_size_and_time_bounds(monkeypatch):
    a, b = socket.socketpair()
    with a, b:
        a.sendall(b"xxxx")
        with pytest.raises(ConfigError, match="transfer limit"):
            service._receive(b, 3, 5)
    connection = Mock()
    connection.recv.return_value = b"x"
    monkeypatch.setattr(
        service, "time", SimpleNamespace(monotonic=Mock(side_effect=[1.0, 2.0, 8.0]))
    )
    with pytest.raises(TimeoutError):
        service._receive(connection, 256, 5)
    connection.recv.assert_called_once()


def test_disconnected_reader_releases_capacity(project, endpoint):
    with service.listener(project, endpoint) as server:
        # The closed peer prevents the server from sending a refusal.
        client, peer = socket.socketpair()
        client.close()
        server.slots.acquire()
        server.process_request_thread(peer, None)
        assert peer.fileno() == -1
        assert all(server.slots.acquire(blocking=False) for _ in range(4))
