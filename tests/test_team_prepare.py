"""Exercise offline project drafts and explicit checkout, with no network or engine jobs."""

from __future__ import annotations

import json
import os
from unittest.mock import Mock

import pytest
from catalog_samples import manifest
from typer.testing import CliRunner

from chemrefine import team_client, team_prepare, workflows
from chemrefine.catalog import Catalog, default_root
from chemrefine.errors import ConfigError
from chemrefine.team import parse_document
from chemrefine.team_records import bundled_workflow


@pytest.fixture(autouse=True)
def private(tmp_path, monkeypatch):
    monkeypatch.setenv("XDG_DATA_HOME", str(tmp_path / "data"))
    monkeypatch.setenv("HOME", str(tmp_path))
    monkeypatch.delenv("CHEMREFINE_TEAM_URL", raising=False)
    monkeypatch.delenv("CHEMREFINE_TEAM_TOKEN_FILE", raising=False)


def _call(*args, fail=False):
    reply = CliRunner().invoke(team_prepare.app, list(map(str, args)))
    if fail:
        assert reply.exit_code == ConfigError.exit_code, (reply.output, reply.exception)
        assert not reply.stdout
        return reply.stderr
    assert reply.exit_code == 0, (reply.output, reply.exception)
    assert not reply.stderr
    return json.loads(reply.stdout)


def test_draft_workflow_and_result_bind_ordered_inputs_without_opening_a_team(
    tmp_path, monkeypatch
):
    monkeypatch.setattr(team_client, "connect", Mock(side_effect=AssertionError("no service")))
    doc = _call("workflow", "--library", "pyscf-water")
    assert parse_document(doc) == bundled_workflow("pyscf-water")
    source = tmp_path / "source"
    workflows.copy_workflow("pyscf-water", source)
    args = ("--parent", "reference=" + "3" * 64, "--parent", "previous=" + "0" * 64)
    custom = _call(
        "workflow",
        "--directory",
        source,
        "--key",
        "local",
        "--version",
        "2",
        "--title",
        "Water",
        "--description",
        "single point",
        "--tag",
        "one",
        "--tag",
        "two",
        "--license",
        "MIT",
        *args,
    )
    assert custom["tags"] == ["one", "two"] and custom["description"] == "single point"
    assert custom["title"] == "Water" and custom["license"] == "MIT"
    assert [e["role"] for e in custom["inputs"]] == ["reference", "previous"]
    assert [e["ordinal"] for e in custom["inputs"]] == [0, 1]
    local = Catalog(tmp_path / "experiment")
    local.initialize()
    snapshot = manifest()
    local.ingest(snapshot)
    result = _call(
        "result",
        snapshot.revision,
        "--root",
        local.root,
        "--workflow",
        parse_document(doc).revision,
        *args,
    )
    assert result["parents"] == custom["inputs"]
    assert parse_document(result).revision != snapshot.revision
    assert "Invalid definition" in _call(
        "result", snapshot.revision, "--root", local.root, "--parent", "broken", fail=True
    )
    dataset = tmp_path / "members.json"
    dataset.write_text(
        json.dumps(
            {
                "key": "train",
                "version": "1",
                "title": "Water",
                "members": [{"result": parse_document(result).revision, "step": 1, "ordinal": 0}],
            }
        )
    )
    assert _call("dataset", dataset)["members"][0]["split"] == "unspecified"


def test_real_local_pipeline_of_definitions_uses_exact_team_pins(tmp_path):
    client = team_client.connect()
    client.call("create", project="lab")

    def put(data):
        stored = client.call("put", project="lab", document=data)
        assert stored["created"]
        return stored["revision"]

    wf = _call("workflow", "--library", "pyscf-water")
    flow = put(wf)
    catalog = Catalog(default_root())
    catalog.initialize()
    snapshot = manifest()
    catalog.ingest(snapshot)
    result = put(_call("result", snapshot.revision, "--workflow", flow))
    assert result != snapshot.revision
    data = tmp_path / "records.json"
    member = {
        "result": result,
        "ordinal": 0,
        "step": 1,
        "split": "train",
        "labels": ["energy_hartree"],
    }
    data.write_text(
        json.dumps(
            {"key": "energies", "version": "1", "title": "Training", "members": [member, member]}
        )
    )
    draft = _call("dataset", data)
    dataset = put(draft)
    assert client.call("get", project="lab", revision=dataset)["document"] == draft
    directory = tmp_path / "checkout"
    assert _call("checkout", "lab", flow, directory) == {
        "revision": flow,
        "files": len(wf["files"]),
    }
    assert (directory / "input.yaml").read_text() == workflows.files("pyscf-water")["input.yaml"]
    assert "workflow revision" in _call(
        "checkout", "lab", result, tmp_path / "not-workflow", fail=True
    )
    assert not (tmp_path / "not-workflow").exists()


def test_checkout_verifies_requested_revision_and_explicit_remote(tmp_path, monkeypatch):
    workflow = bundled_workflow("first-run")
    connection = Mock()
    monkeypatch.setattr(team_client, "connect", connection)
    answer = connection.return_value.call
    answer.return_value = {"document": workflow.model_dump(mode="json")}
    target = tmp_path / "workflow"
    assert "Invalid definition" in _call("checkout", "lab", "bad", target, fail=True)
    connection.assert_not_called()
    assert "workflow revision" in _call("checkout", "lab", "1" * 64, target, "--remote", fail=True)
    connection.assert_called_once_with(remote=True)
    assert not target.exists()
    assert (
        _call("checkout", "lab", workflow.revision, target, "--remote")["revision"]
        == workflow.revision
    )
    answer.assert_called_with("get", project="lab", revision=workflow.revision)
    answer.return_value = {}
    assert _call("checkout", "lab", "2" * 64, tmp_path / "malformed", fail=True)


def test_arguments_and_invalid_drafts_do_not_echo_contents(tmp_path):
    assert "Choose" in _call("workflow", fail=True)
    assert "Choose" in _call(
        "workflow", "--library", "pyscf-water", "--directory", tmp_path, fail=True
    )
    assert "Choose" in _call("workflow", "--directory", tmp_path, fail=True)
    bad = tmp_path / "secret.json"
    for text in ('{"members":[],"token":"do-not-print"}', '{"kind":"dataset","kind":"workflow"}'):
        bad.write_text(text)
        assert "do-not-print" not in _call("dataset", bad, fail=True)
    pipe = tmp_path / "pipe"
    os.mkfifo(pipe)
    assert "regular JSON" in _call("dataset", pipe, fail=True)
    assert "Invalid definition" in _call("dataset", tmp_path / "missing", fail=True)


def test_dataset_changing_while_reading(tmp_path, monkeypatch):
    path = tmp_path / "members.json"
    path.write_text("{}")
    original = os.fdopen

    def enlarge(*args, **kwargs):
        path.write_text("[]\n")
        return original(*args, **kwargs)

    monkeypatch.setattr(team_prepare.os, "fdopen", enlarge)
    assert "changed" in _call("dataset", path, fail=True)
