"""Exercise one scientific workflow from the editor through replay, storage and retrieval."""

from __future__ import annotations

import json
from copy import deepcopy
from unittest.mock import Mock

import pytest
import yaml
from catalog_samples import manifest
from pydantic import ValidationError
from test_gui_assets import _run_component_in_node
from test_scientific_workflow import case as case
from typer.testing import CliRunner

from chemrefine import cli, role_actions, role_bridge, roles, scientific, workflows
from chemrefine.catalog import Catalog, default_root
from chemrefine.catalog_capture import capture
from chemrefine.catalog_models import ResultManifest, digest
from chemrefine.config import Config, load_config
from chemrefine.errors import ConfigError
from chemrefine.gui.app import create_app

_AUTH = {"X-ChemRefine-Token": "user-session"}
_PROJECT = {"remote": False, "project": "role-study"}


@pytest.fixture
def client(tmp_path, monkeypatch):
    """Keep all stores private to this test, and catch any unintended execution."""
    for name in ("HOME", "USERPROFILE"):
        monkeypatch.setenv(name, str(tmp_path))
    for name in ("CONFIG", "DATA", "STATE"):
        monkeypatch.setenv(f"XDG_{name}_HOME", str(tmp_path / name))
    forbidden = Mock(side_effect=AssertionError("planning cannot submit or contact a provider"))
    monkeypatch.setattr(cli, "execute", forbidden)
    monkeypatch.setattr("http.client.HTTPSConnection", forbidden)
    yield create_app(token="user-session", desktop=True).test_client()
    forbidden.assert_not_called()


def _post(client, route, body, status=200):
    response = client.post(f"/api/{route}", headers=_AUTH, json=body)
    assert response.status_code == status, response.text[:500]
    assert response.cache_control.no_store
    return response.get_json()


def _command(*args, status=0):
    result = CliRunner().invoke(cli.app, ["roles", *map(str, args)])
    assert result.exit_code == status, (result.output[:500], result.exception)
    return result


def _water():
    return yaml.safe_load(workflows.files("pyscf-water")["input.yaml"])


def _freeze(client, change):
    body = {**_PROJECT, "change": change}
    receipt = _post(client, "team/review", body)
    return _post(client, "team/confirm", {**body, "approval": receipt["approval"]})


def test_installed_catalog_is_identical_in_the_cli_gui_and_schema(client):
    assert "roles" in cli.SUBCOMMANDS
    assert client.get("/api/roles/catalog").status_code == 401
    library = client.get("/api/workflows", headers=_AUTH).get_json()["workflows"]
    assert next(r["roles"] for r in library if r["id"] == "pyscf-water") == ["T05", "T28"]
    directory = client.get("/api/roles/catalog", headers=_AUTH)
    assert directory.status_code == 200 and directory.cache_control.no_store
    data = directory.get_json()
    boot = client.get("/api/bootstrap", headers=_AUTH).get_json()
    assert data == boot["schema"]["roles"] == json.loads(_command("catalog").stdout)
    assert len(data["records"]) == 40 and len(data["roles"]) == 61
    assert len(data["handoffs"]) == 245 and len(data["cases"]) == 64
    assert set(data["actions"]) == {
        r["id"] for r in data["roles"] if r["mode"] in ("review", "report")
    }


def test_each_local_action_roundtrips_through_the_desktop_wire_format(client):
    """Replay evidence after JSON serialization, including lists and numeric types."""
    directory = client.get("/api/roles/catalog", headers=_AUTH).get_json()
    outputs = {r["id"]: {p["record"] for p in r["outputs"]} for r in directory["roles"]}
    for code, sample in directory["actions"].items():
        body = {"inputs": sample["inputs"], "settings": sample["settings"]}
        proof = _post(client, "roles/evaluate", {"role": code, **body})
        assert proof["role"] == code
        assert proof["outputs"] and set(proof["outputs"]) <= outputs[code]
        role_actions.validate_evidence(code, proof)
        cfg = _water()
        plan = roles.infer(cfg)
        plan["nodes"].insert(0, {"role": code, "id": "local", "evidence": proof, **body})
        response = _post(client, "roles/compile", {"config": {**cfg, "role_plan": plan}})
        assert response["ready"] and response["config"]["steps"] == cfg["steps"]
        assert Config.model_validate(response["config"]).role_plan == plan


def test_role_editor_applies_controls_and_reopens_an_identical_file(client, tmp_path):
    config = _water()
    config["steps"][0].pop("sample")
    inferred = _post(client, "roles/preview", {"config": config})
    assert inferred["ready"] and "config" not in inferred
    assert "role_plan" not in config
    plan = inferred["plan"]
    plan["nodes"].append({"id": "filter", "role": "T28", "step": 1, "settings": {"count": 2}})
    plan["links"].append({"source": "step1", "target": "filter", "record": "D03"})
    config["role_plan"] = plan
    source = tmp_path / "draft.yaml"
    source.write_text(yaml.safe_dump(config), encoding="utf-8")
    compiled = _post(client, "roles/compile", {"config": config})
    assert compiled["ready"] and compiled["links"][0]["status"] == "ready"
    assert compiled["config"]["steps"][0]["sample"] == {"method": "min", "count": 2}
    assert compiled["config"]["role_plan"] == plan
    assert yaml.safe_load(_command("compile", source).stdout) == compiled["config"]
    assert json.loads(_command("review", source).stdout) == _post(
        client, "roles/preview", {"config": config}
    )
    # Saving a reproducible configuration keeps both the plan and its execution fields.
    path = workflows.copy_workflow("pyscf-water", tmp_path / "Study Å")
    text = _post(client, "yaml", {"config": compiled["config"]})["yaml_text"]
    _post(client, "save", {"path": str(path), "yaml_text": text})
    reopened = client.get("/api/load", query_string={"path": str(path)}, headers=_AUTH)
    fresh = _post(client, "parse", {"yaml_text": reopened.get_json()["yaml_text"]})["config"]
    assert fresh == compiled["config"]
    assert _post(client, "roles/compile", {"config": fresh})["config"] == fresh
    assert _post(client, "validate", {"yaml_text": text, "base_dir": str(path.parent)})["ok"]
    assert load_config(path).role_plan == plan


def test_unresolved_plans_remain_editable_but_cannot_validate_or_run(client, tmp_path):
    path = tmp_path / "draft.yaml"
    malformed: object
    for malformed in ("unbound", {}, []):
        config = {**_water(), "role_plan": malformed}
        with pytest.raises(ValidationError, match="versioned scientific role plan"):
            Config.model_validate(config)
        _post(client, "roles/preview", {"config": config}, 400)
    config = {**_water(), "role_plan": {"version": 1, "nodes": [{"id": "open", "role": ""}]}}
    text = _post(client, "yaml", {"config": config})["yaml_text"]
    _post(client, "save", {"path": str(path), "yaml_text": text})
    assert yaml.safe_load(path.read_text(encoding="utf-8")) == config
    assert not _post(client, "validate", {"yaml_text": text})["ok"]
    refused = json.loads(_command("review", path, status=2).stdout)
    assert refused["issues"] and not refused["ready"]
    _post(client, "roles/compile", {"config": config}, 400)
    assert _command("compile", path, status=2).stdout == ""
    with pytest.raises(ConfigError):
        load_config(path)
    run = CliRunner().invoke(cli.app, ["run", str(path)])
    assert run.exit_code == ConfigError.exit_code
    assert not (tmp_path / "outputs").exists()


@pytest.mark.parametrize("content", ["[unclosed", "- a\n- b\n", "unknown: true\n"])
def test_cli_reports_invalid_inputs_with_no_partial_output(content, tmp_path):
    source = tmp_path / "invalid.yaml"
    source.write_text(content, encoding="utf-8")
    answer = _command("evaluate", "T50", source, status=2)
    assert answer.stdout == "" and "ConfigError" in answer.stderr


def test_unsafe_requests_and_incomplete_inputs_are_not_evaluated(client, monkeypatch):
    for path in ("preview", "compile", "evaluate"):
        assert client.post(f"/api/roles/{path}", json={}).status_code == 401
        _post(client, f"roles/{path}", {}, 400)
    _post(client, "roles/preview?config=unexpected", {"config": _water()}, 400)
    _post(client, "roles/preview", {"config": "a" * (4 * 1024 * 1024)}, 400)
    _post(client, "roles/preview", {"config": []}, 400)
    reply = client.post("/api/roles/compile", data=b'{"config":{},"config":{}}', headers=_AUTH)
    assert reply.status_code == 400
    monkeypatch.setattr(roles, "review", Mock(side_effect=ValueError("private provider text")))
    reply = _post(client, "roles/preview", {"config": _water()}, 400)
    assert "private" not in reply["error"]


def test_local_evidence_replays_on_reopen_and_detects_tampering(client, tmp_path):
    sample = role_actions.examples()["T50"]
    body = {"inputs": sample["inputs"], "settings": sample["settings"]}
    proof = _post(client, "roles/evaluate", {"role": "T50", **body})
    assert proof["outputs"]["D34"]["decision"] == "unresolved"
    source = tmp_path / "evidence.yaml"
    source.write_text(yaml.safe_dump(body), encoding="utf-8")
    assert json.loads(_command("evaluate", "T50", source).stdout) == proof
    config = _water()
    plan = roles.infer(config)
    node = {"role": "T50", "id": "proposal", "evidence": proof, **body}
    plan["nodes"].insert(0, node)
    config["role_plan"] = plan
    path = tmp_path / "input.yaml"
    path.write_text(yaml.safe_dump(config), encoding="utf-8")
    assert load_config(path).role_plan == plan
    node["evidence"]["outputs"]["D34"]["decision"] = "accept"
    rejected = _post(client, "roles/preview", {"config": config})
    assert not rejected["ready"] and rejected["nodes"][0]["issues"]
    _post(client, "roles/compile", {"config": config}, 400)


def test_local_actions_refuse_unknown_unbounded_or_incomplete_evidence(client):
    action = {"role": "T50", "inputs": {"D13": {"method": "example"}}, "settings": {}}
    malformed: list[dict[str, object]] = [
        {},
        {"role": None},
        {"role": "T99"},
        {"inputs": []},
        {"settings": "untrusted"},
        {"inputs": {}},
        {"inputs": {"D13": {}}},
        {"inputs": {"D13": "a" * 1048576}},
    ]
    for patch in malformed:
        _post(client, "roles/evaluate", {**action, **patch}, 400)


def test_yaml_nonfinite_number_cannot_produce_a_scientific_evidence_revision(tmp_path):
    path = tmp_path / "measurement.yaml"
    path.write_text("inputs: {D13: {threshold: .nan}}\nsettings: {}\n", encoding="utf-8")
    refusal = _command("evaluate", "T50", path, status=2)
    assert refusal.stdout == "" and "Check required records" in refusal.stderr


def test_freeze_working_folder_binds_exact_reviewed_input_and_keeps_graph(client, tmp_path):
    _freeze(client, {"kind": "create"})
    path = workflows.copy_workflow("pyscf-water", tmp_path / "study")
    data = yaml.safe_load(path.read_text(encoding="utf-8"))
    plan = roles.infer(data)
    plan["nodes"].append({"id": "relative", "role": "T31", "step": 1})
    data["role_plan"] = plan
    path.write_text(yaml.safe_dump(data), encoding="utf-8")
    (path.parent / "notes.txt").write_text("private", encoding="utf-8")
    change = {"kind": "working", "key": "water", "version": "1", "title": "Water"}
    _post(client, "team/review", {**_PROJECT, "change": {**change, "path": str(path.parent)}}, 400)
    body = {**_PROJECT, "change": {**change, "path": str(path)}}
    proposal = _post(client, "team/review", body)
    assert "input.yaml" in proposal["review"]["files"]
    assert "notes.txt" not in proposal["review"]["files"]
    path.write_text(path.read_text(encoding="utf-8") + "# revised\n", encoding="utf-8")
    _post(client, "team/confirm", {**body, "approval": proposal["approval"]}, 400)
    assert _post(client, "team/search", _PROJECT)["records"] == []
    receipt = _freeze(client, body["change"])
    revision = receipt["revision"]
    row = _post(client, "team/get", {**_PROJECT, "revision": revision})
    assert row["roles"] == ["T05", "T28", "T31"]
    assert row["summary"]["revision"] == revision
    content = {obj["path"]: obj["text"] for obj in row["document"]["files"]}
    assert yaml.safe_load(content["input.yaml"])["role_plan"] == plan
    assert "roles" not in row["document"]


def test_archival_includes_plan_identity_and_projects_preserve_legacy_results(client, case):
    original, submitter = case
    step = original.steps[0].model_copy(update={"operation": "sp"})
    plan = {
        "version": 1,
        "nodes": [
            {"id": "labels", "role": "T09", "step": 1},
            {"id": "relative", "role": "T31", "step": 1},
        ],
    }
    config = Config.model_validate(original.model_copy(update={"steps": [step], "role_plan": plan}))
    scientific.run(config)
    submitted = submitter.submissions()
    observed = capture(config, "lab", "Force labels")
    assert observed.steps[0].roles == ("T09", "T31")
    assert observed.plan_revision == digest(plan)
    assert ResultManifest.model_validate_json(observed.model_dump_json()) == observed
    assert config.role_plan is not None
    changed = deepcopy(config.role_plan)
    changed["nodes"][0]["id"] = "another-step"
    with pytest.raises(ConfigError, match="matching this configuration"):
        capture(config.model_copy(update={"role_plan": changed}), "lab", "Force labels")
    legacy = manifest()
    raw = legacy.model_dump(mode="json")
    assert "plan_revision" not in raw and "roles" not in raw["steps"][0]
    db = Catalog(default_root())
    db.initialize()
    _freeze(client, {"kind": "create"})
    for stored, expected in ((legacy, ["T05"]), (observed, ["T09", "T31"])):
        db.ingest(stored)
        detail = _post(client, "catalog/detail", {"revision": stored.revision})
        assert detail["roles"] == expected and detail["stage_roles"] == [expected]
        receipt = _freeze(client, {"kind": "result", "revision": stored.revision})
        record = _post(client, "team/get", {**_PROJECT, "revision": receipt["revision"]})
        assert record["roles"] == expected and record["stage_roles"] == [expected]
        assert record["document"]["manifest"] == stored.model_dump(mode="json")
    assert submitter.submissions() == submitted
    assert role_bridge.metadata({"kind": "dataset"}) == {"roles": []}


def _browser(data):
    """Emulate JSON.stringify from the editor, which turns 1.0 into 1 and -0 into 0."""
    literal = json.dumps(json.dumps(data))
    return json.loads(
        _run_component_in_node(f"console.log(JSON.stringify(JSON.parse({literal})));")
    )


def test_cli_and_browser_evidence_share_revisions_across_number_spellings(client, tmp_path):
    samples = role_actions.examples()
    browser = _browser(samples)
    proofs = {}
    for code, sample in samples.items():
        cli_result = role_actions.evaluate(code, sample["inputs"], sample["settings"])
        body = {
            "role": code,
            "inputs": browser[code]["inputs"],
            "settings": browser[code]["settings"],
        }
        proofs[code] = _post(client, "roles/evaluate", body)
        assert proofs[code]["revision"] == cli_result["revision"], code
    encoded = _browser(proofs)
    for code, proof in encoded.items():
        role_actions.validate_evidence(code, proof)
    # Send one whole endpoint chain through the JSON -> YAML -> JSON path.
    config = _water()
    plan = roles.infer(config)
    nodes = [
        {"id": code, "role": code, "evidence": encoded[code]}
        for code in ("T56", "T57", "T58", "T59", "T60", "T61")
    ]
    plan["nodes"][:0] = nodes
    plan["links"] = [
        {"source": a, "target": b, "record": record}
        for a, b, record in (
            ("T56", "T57", "D38"),
            ("T57", "T58", "D32"),
            ("T58", "T59", "D38"),
            ("T59", "T60", "D14"),
            ("T60", "T61", "D39"),
        )
    ]
    config["role_plan"] = plan
    text = _post(client, "yaml", {"config": config})
    parsed = _post(client, "parse", text)
    assert _post(client, "roles/compile", parsed)["ready"]
    path = workflows.copy_workflow("pyscf-water", tmp_path / "study")
    _post(client, "save", {"path": str(path), **text})
    assert load_config(path).role_plan == plan
    _freeze(client, {"kind": "create"})
    saved = _freeze(
        client,
        {
            "kind": "working",
            "key": "endpoints",
            "version": "1",
            "title": "Mapping review",
            "path": str(path),
        },
    )
    archived = _post(client, "team/get", {**_PROJECT, "revision": saved["revision"]})
    assert archived["roles"] == ["T56", "T57", "T58", "T59", "T60", "T61", "T05", "T28"]
    inputs = next(f["text"] for f in archived["document"]["files"] if f["path"] == "input.yaml")
    assert Config.model_validate(yaml.safe_load(inputs)).role_plan == plan


def test_replaying_evidence_never_turns_a_boolean_decision_into_an_integer(client):
    sample = role_actions.examples()["T50"]
    proof = role_actions.evaluate("T50", sample["inputs"], sample["settings"])
    result = proof["outputs"]["D35"]["pairs"][0]
    assert isinstance(result["contact"], bool)
    result["contact"] = int(result["contact"])
    with pytest.raises(ConfigError):
        role_actions.validate_evidence("T50", proof)
    cfg = _water()
    cfg["role_plan"] = roles.infer(cfg)
    cfg["role_plan"]["nodes"].insert(0, {"role": "T50", "id": "proposal", "evidence": proof})
    _post(client, "roles/compile", {"config": cfg}, 400)


def test_scientific_revision_equivalence_is_numeric_and_type_safe():
    from chemrefine.role_numbers import portable_digest

    assert portable_digest([-0.0, 1.0, {"value": 0.75}]) == portable_digest([0, 1, {"value": 0.75}])
    assert portable_digest([0, 1]) != portable_digest([False, True])
    assert portable_digest({"v": 1.0000001}) != portable_digest({"v": 1})
    assert portable_digest([1, 2]) != portable_digest([2, 1])
