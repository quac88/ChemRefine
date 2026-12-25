"""End-to-end offline transfer of artifacts, workflows, results and selections."""

from __future__ import annotations

import hashlib
import json
import os
import stat
from types import SimpleNamespace
from unittest.mock import Mock

import pytest
from catalog_samples import manifest

from chemrefine import team
from chemrefine import team_bundle as bundles
from chemrefine.catalog_models import canonical
from chemrefine.errors import ChemRefineError, ConfigError
from chemrefine.team_client import Client
from chemrefine.team_objects import Payload
from chemrefine.team_records import Dataset, Edge, Member, Result, bundled_workflow


@pytest.fixture
def graph(tmp_path):
    server = team.Team.local(tmp_path / "database")
    client = Client(local=server)
    client.call("create", project="author")
    client.call("create", project="reader")
    raw = b"portable measurements"
    key = client.send("author", raw)
    payload = Payload(chunks=(key,), size=len(raw), sha256=key)
    a = team.Artifact(key="data", version="1", title="Run 1", payload=payload)
    b = team.Artifact(key="other", version="1", title="Other 2", payload=payload)
    workflow = bundled_workflow("pyscf-water").model_copy(
        update={"inputs": (Edge(target=a.revision, role="input", ordinal=0),)}
    )
    result = Result(
        manifest=manifest(),
        workflow=workflow.revision,
        parents=(Edge(target=b.revision, role="measured", ordinal=0, coefficient=-2.5),),
    )
    member = Member(result=result.revision, step=1, ordinal=0, labels=("energy_hartree",))
    dataset = Dataset(key="water", version="v1", title="ΔE (H₂O)", members=(member, member))
    for doc in [a, b, workflow, result, dataset]:
        reply = client.call("put", project="author", document=doc.model_dump(mode="json"))
        assert reply == {"created": True, "revision": doc.revision}
    return SimpleNamespace(
        server=server,
        client=client,
        root=dataset.revision,
        dataset=dataset,
        workflow=workflow,
        artifact=a,
        key=key,
        raw=raw,
        folder=tmp_path / "transfer",
    )


@pytest.fixture
def bundle(graph):
    graph.summary = bundles.export_bundle(graph.client, "author", graph.root, graph.folder)
    return graph


def test_closure_roundtrip_and_repeated_selection_without_access_changes(bundle):
    case = bundle
    assert case.summary == {
        "revision": case.root,
        "records": 5,
        "chunks": 1,
        "bytes": len(case.raw),
    }
    assert bundles.inspect_bundle(case.folder) == {
        **case.summary,
        "kind": "dataset",
        "key": "water",
        "title": "ΔE (H₂O)",
        "version": "v1",
    }
    assert {p.name for p in case.folder.iterdir()} == {"bundle.json", "records", "chunks"}
    for p in case.folder.rglob("*"):
        assert not stat.S_IMODE(p.stat().st_mode) & 0o077
    assert len(list((case.folder / "chunks").iterdir())) == 1
    assert (case.folder / "chunks" / case.key).read_bytes() == case.raw
    assert str(case.folder).encode() not in (case.folder / "bundle.json").read_bytes()
    with pytest.raises(ConfigError, match="new"):
        bundles.export_bundle(case.client, "author", case.root, case.folder)
    case.client.call("grant", project="reader", user="guest", role="viewer")
    for created in [5, 0]:
        result = bundles.import_bundle(
            case.client, "reader", case.folder, expected_revision=case.root
        )
        assert result == {**case.summary, "created": created}
    visible = case.server.call("guest", "search", project="reader")
    assert visible == {"records": []}
    received = case.client.call("graph", project="reader", revision=case.root)
    assert len(received["nodes"]) == 5 and not any(row["published"] for row in received["nodes"])
    assert (
        received["edges"]
        == case.client.call("graph", project="author", revision=case.root)["edges"]
    )
    assert case.client.fetch("reader", case.artifact.revision, 0) == case.raw


def test_interrupted_import_replays_existing_dependencies(bundle, monkeypatch):
    original = bundle.client.call

    def incomplete(action, **fields):
        if action == "put" and fields["document"]["kind"] == "dataset":
            raise ConfigError("disconnected")
        return original(action, **fields)

    with monkeypatch.context() as patch:
        patch.setattr(bundle.client, "call", incomplete)
        with pytest.raises(ConfigError, match="disconnected"):
            bundles.import_bundle(bundle.client, "reader", bundle.folder)
    assert bundles.import_bundle(bundle.client, "reader", bundle.folder)["created"] == 1


@pytest.mark.parametrize(
    "damage",
    [
        "unknown",
        "missing",
        "no-marker",
        "extra",
        "changed",
        "hardlink",
        "symlink",
        "directory",
        "large",
        "block",
        "escape",
        "redirect",
        "approval",
        "reference",
    ],
)
def test_invalid_closure_never_contacts_a_project(bundle, damage, tmp_path):
    folder = bundle.folder
    marker = folder / "bundle.json"
    record = folder / "records" / bundle.root
    chunk = folder / "chunks" / bundle.key
    revision = bundle.root
    if damage == "unknown":
        marker.write_text('{"version":"other","root":"a"}')
    elif damage == "no-marker":
        marker.unlink()
    elif damage == "missing":
        (folder / "chunks").rename(tmp_path / "absent")
    elif damage == "extra":
        (folder / "unrelated").touch()
    elif damage == "changed":
        record.write_bytes(record.read_bytes() + b" ")
    elif damage == "hardlink":
        (tmp_path / "linked").hardlink_to(chunk)
    elif damage == "symlink":
        chunk.symlink_to(chunk.rename(tmp_path / "copied"))
    elif damage == "directory":
        path = folder / "records"
        path.symlink_to(path.rename(tmp_path / "elsewhere"))
    elif damage == "large":
        marker.write_bytes(b"x" * 4097)
    elif damage == "block":
        chunk.write_bytes(b"?" * len(bundle.raw))
    elif damage == "escape":
        marker.write_bytes(canonical({"version": bundles._FORMAT, "root": "../escape"}))
    elif damage == "redirect":
        marker.write_bytes(
            canonical({"version": bundles._FORMAT, "root": bundle.artifact.revision})
        )
    elif damage == "approval":
        revision = bundle.artifact.revision
    else:
        definition = json.loads(record.read_bytes())
        definition["members"][0]["ordinal"] = 9
        raw = canonical(definition)
        revision = hashlib.sha256(raw).hexdigest()
        record.unlink()
        (folder / "records" / revision).write_bytes(raw)
        marker.write_bytes(canonical({"version": bundles._FORMAT, "root": revision}))
    client = Mock()
    with pytest.raises(ChemRefineError):
        bundles.import_bundle(client, "reader", folder, expected_revision=revision)
    assert client.mock_calls == []


def test_limits_and_changed_size_precede_import(bundle, monkeypatch):
    with monkeypatch.context() as patch:
        patch.setattr(bundles, "_MAX_METADATA", 10)
        with pytest.raises(ConfigError, match="metadata"):
            bundles.inspect_bundle(bundle.folder)
    with monkeypatch.context() as patch:
        patch.setattr(bundles, "_MAX_GRAPH", 1)
        with pytest.raises(ConfigError, match="dependencies"):
            bundles.inspect_bundle(bundle.folder)
    path = bundle.folder / "bundle.json"
    info = path.stat()
    monkeypatch.setattr(
        os,
        "fstat",
        lambda fd: SimpleNamespace(st_mode=info.st_mode, st_size=info.st_size + 1, st_nlink=1),
    )
    with pytest.raises(ConfigError):
        bundles._read(path, 4096)


def test_client_receipt_mismatch_and_post_inspection_swap(bundle, monkeypatch):
    client = Mock()
    client.send.return_value = "unexpected"
    with pytest.raises(ConfigError, match="chunk"):
        bundles.import_bundle(client, "reader", bundle.folder)
    client.send.return_value = bundle.key
    client.call.return_value = {"revision": "wrong", "created": True}
    with pytest.raises(ConfigError, match="receipt"):
        bundles.import_bundle(client, "reader", bundle.folder)
    original = bundles._inspect

    def swapped(directory):
        details = original(directory)
        (directory / "chunks" / bundle.key).write_bytes(b"different")
        return details

    monkeypatch.setattr(bundles, "_inspect", swapped)
    client.reset_mock()
    with pytest.raises(ConfigError, match="chunk"):
        bundles.import_bundle(client, "reader", bundle.folder)
    assert client.mock_calls == []


def test_nonclosure_or_failed_fetch_never_publishes_partial_export(graph, monkeypatch):
    case = graph
    with monkeypatch.context() as patch:
        original = case.client.call

        def incomplete(action, **fields):
            response = original(action, **fields)
            if action == "graph":
                response["edges"].pop()
            return response

        patch.setattr(case.client, "call", incomplete)
        with pytest.raises(ConfigError, match="graph"):
            bundles.export_bundle(case.client, "author", case.root, case.folder)
    monkeypatch.setattr(case.client, "fetch", Mock(return_value=b"bad"))
    with pytest.raises(ChemRefineError):
        bundles.export_bundle(case.client, "author", case.root, case.folder)
    assert not case.folder.exists()


def test_no_artifact_dependencies_and_portable_read_permissions(graph, tmp_path):
    source = graph.client
    workflow = bundled_workflow("pyscf-water", key="another")
    source.call("put", project="author", document=workflow.model_dump(mode="json"))
    bundles.export_bundle(source, "author", workflow.revision, graph.folder)
    for path in graph.folder.rglob("*"):
        path.chmod(0o755 if path.is_dir() else 0o644)
    assert bundles.inspect_bundle(graph.folder)["chunks"] == 0
    assert bundles.import_bundle(source, "reader", graph.folder)["created"] == 1
