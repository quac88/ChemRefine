"""Inspect native reviews and support reports with isolated inputs and no real runner."""

from __future__ import annotations

import hashlib
import json
from pathlib import Path
from unittest.mock import Mock

import pytest
from test_cluster_builder import _run

from chemrefine import agent_tools, compute, desktop_updates, paths, portable_files, workflows
from chemrefine.errors import ConfigError
from chemrefine.gui import diagnostics as d
from chemrefine.gui import trust
from chemrefine.gui.app import create_app


@pytest.fixture
def post(tmp_path, monkeypatch):
    for area in ("CONFIG", "DATA", "STATE"):
        monkeypatch.setenv("XDG_" + area + "_HOME", str(tmp_path / area))
    monkeypatch.setenv("HOME", str(tmp_path))
    client = create_app(token="session", desktop=True).test_client()
    site = "http://127.0.0.1:4511"

    def send(body, route="/api/compute/diagnostics", status=200, origin=site):
        reply = client.post(
            route,
            json=body,
            base_url=site,
            headers={"X-ChemRefine-Token": "session", "Origin": origin},
        )
        assert reply.status_code == status and reply.cache_control.no_store, reply.text
        return reply.get_json()

    return send


def test_report_contains_only_fixed_fields(post, tmp_path, monkeypatch):
    marker = "PRIVATE-hidden-secret"
    app = desktop_updates.Desktop(
        edition="main",
        target="macos-arm64",
        build="2.0.0.dev4-r5",
        revision="1" * 40,
        public_key="b" * 64,
    )
    monkeypatch.setattr(desktop_updates, "identity", lambda: app)
    monkeypatch.setattr(
        d.jobs,
        "overview",
        lambda: {
            "rows": [{"title": marker, "attention": True}],
            "warnings": [marker],
            "sources": [marker],
        },
    )
    monkeypatch.setattr(
        d.environments,
        "inventory",
        lambda: {
            "packages": [
                {"state": "Installed", "previous": [marker]},
                {"state": "Check installation"},
            ],
            "executables": [{"path": marker}],
        },
    )
    monkeypatch.setattr(
        compute,
        "inventory",
        lambda: {
            "targets": [{"kind": "cluster", "host": marker}],
            "clouds": [{"key": marker}],
            "services": [marker],
        },
    )
    monkeypatch.setattr(
        d.metadata,
        "version",
        Mock(
            side_effect=[
                "1.2.3+" + marker,
                marker,
                d.metadata.PackageNotFoundError(marker),
                *(["3.2"] * 4),
            ]
        ),
    )
    root = paths.state_home() / "worker-setup"
    root.mkdir(parents=True)
    (root / "junk").mkdir()
    for i, payload in enumerate(
        (
            "bad",
            "{}",
            '{"events":[]}',
            json.dumps({"events": [{"stage": marker}]}),
            json.dumps({"events": [{"stage": "verifying", "message": marker}]}),
            " " * 2**20 + "x",
        )
    ):
        path = root / (str(i) * 24 + ".json")
        path.write_text(payload)
        path.chmod(0o600)
    post({"action": "preview"}, status=400, origin="https://elsewhere.test")
    preview = post({"action": "preview"})
    text = preview["preview"]
    assert marker not in text and str(tmp_path) not in text and app.public_key not in text
    view = json.loads(text)
    assert view["jobs"] == {"attention": 1, "total": 1, "warnings": 1}
    assert view["connections"]["cluster"] == 1 and view["engines"]["needs_review"] == 1
    assert view["worker_setups"] == {"unreadable": 5, "verifying": 1}
    assert view["dependencies"]["ase"] == "1.2.3" and view["dependencies"]["numpy"] == "absent"
    assert view["dependencies"]["flask"] == "unknown"
    request = {
        "action": "save",
        "ticket": preview["ticket"],
        "confirm": True,
        "folder": str(tmp_path),
    }
    for change in (
        {"confirm": False},
        {"folder": "."},
        {"folder": ""},
        {"ticket": "wrong"},
        {"file": "x"},
    ):
        post({**request, **change}, status=400)
    monkeypatch.setattr(d, "report", Mock(side_effect=AssertionError))
    saved = Path(post(request)["saved"])
    assert saved.parent == tmp_path and portable_files.is_private(saved)
    assert saved.read_bytes() == text.encode()
    assert hashlib.sha256(saved.read_bytes()).hexdigest() == preview["sha256"]
    post(request, status=400)


def test_corrupt_installations_are_not_leaked(post, monkeypatch, tmp_path):
    problem = Mock(side_effect=ConfigError("PRIVATE-SECRET"))
    monkeypatch.setattr(compute, "inventory", problem)
    monkeypatch.setattr(desktop_updates, "identity", problem)
    assert "PRIVATE" not in post({"action": "preview"})["preview"]
    report = d.report()
    assert report["desktop"] == "manifest unavailable" and report["connections"] == "unavailable"
    assert report["host"]["os"] in {"Linux", "Windows", "macOS", "other"}
    assert report["jobs"]["total"] == 0
    first = post({"action": "preview"})
    request = {
        "action": "save",
        "ticket": first["ticket"],
        "confirm": True,
        "folder": str(tmp_path),
    }
    with monkeypatch.context() as m:
        m.setattr(d.time, "monotonic", lambda: 1e12)
        post(request, status=400)
    session = d.Session()
    ticket = session.handle({"action": "preview"})["ticket"]
    existing = tmp_path / "ChemRefine-support-fixed.json"
    existing.write_text("preserve")
    monkeypatch.setattr(d.secrets, "token_hex", lambda *_: "fixed")
    with pytest.raises(d.ChemRefineError):
        session.handle({**request, "ticket": ticket})
    assert existing.read_text() == "preserve"


def test_every_launch_is_bound_to_the_target_and_executable_files(post, tmp_path, monkeypatch):
    launch = Mock(return_value={"pid": 4})
    monkeypatch.setattr(agent_tools, "start_run", launch)
    inputs = workflows.water_inputs()
    for name, contents in inputs.items():
        p = tmp_path / name
        p.parent.mkdir(parents=True, exist_ok=True)
        p.write_text(contents)
    request = {"config_path": str(tmp_path / "input.yaml"), "compute_profile": "here"}

    def preview():
        info = post(request, "/api/run-review")
        assert info["dispatch"] == "local" and info["steps"] == 1
        assert {i["file"] for i in info["files"]} == {
            Path(n).name for n in inputs if n != "input.yaml"
        }
        assert not any(i["missing"] for i in info["files"])
        return {**request, "approval": info["ticket"]}

    for file, initial in inputs.items():
        approved = preview()
        (tmp_path / file).write_text(initial + "\n")
        assert "changed" in post(approved, "/api/run", 400)["error"]
        (tmp_path / file).write_text(initial)
        post(approved, "/api/run", 400)
    post({**preview(), "action": "resume"}, "/api/run", 400)
    old = preview()
    with monkeypatch.context() as m:
        m.setattr(trust.time, "monotonic", lambda: 1e12)
        post(old, "/api/run", 400)
    launch.assert_not_called()
    assert post(preview(), "/api/run") == {"pid": 4}
    launch.assert_called_once()


def test_credential_literal_never_returned_in_a_review(post, tmp_path, monkeypatch):
    p = tmp_path / "input.yaml"
    request = {"config_path": str(p)}
    p.write_text('api_key: "PRIVATE-example-value"\n')
    refusal = post(request, "/api/run-review", 400)
    assert "credential" in refusal["error"] and "PRIVATE" not in str(refusal)
    p.write_text("steps: [{step: 1,engine: fake,options: {model_path: model.xyz}}]")
    options = post(request, "/api/run-review")
    assert any(t["kind"] == "option" for t in options["files"])
    (tmp_path / "geometries").mkdir()
    (tmp_path / "geometries" / "1.xyz").write_text("1\n\nHe 0 0 0\n")
    p.write_text("input: geometries\n" + p.read_text())
    assert any(f["file"] == "1.xyz" for f in post(request, "/api/run-review")["files"])
    (tmp_path / "model.xyz").mkdir()
    assert "regular" in post(request, "/api/run-review", 400)["error"]
    monkeypatch.setattr(trust.io, "file_there", Mock(side_effect=OSError("PRIVATE")))
    assert "PRIVATE" not in str(post(request, "/api/run-review", 400))
    site = create_app(token="demo").test_client()
    assert (
        site.post(
            "/api/run-review", json=request, headers={"X-ChemRefine-Token": "demo"}
        ).status_code
        == 400
    )


def test_native_preview_is_not_an_export_or_launch():
    result = _run("""
      b.privateRequest=async(route,body)=>{
        calls.push([route,body.action]);
        return body.action==="preview"?{preview:"{}",ticket:"grant"}:{saved:"test.json"};
      };
      b.support.destination="/tmp";
      await b.supportReport();await b.supportReport(true);
      const before=calls.length;
      allow=true;await b.supportReport(true);
      b.savedPath="demo.yaml";b.supports=()=>true;b.roleRunBlocked=()=>false;
      b.actionSpec=()=>({blurb:"start"});
      b.api=async(method,url,body)=>{
        calls.push([url,body.approval||""]);
        return url.endsWith("review")?{steps:1,files:[],digest:"digest",ticket:"ticket"}:null;
      };
      allow=false;await b.launch("run");
      allow=true;await b.launch("run");
      send({before,calls,prompts,message:b.support.notice});
    """)
    assert result["before"] == 1 and "test.json" in result["message"]
    assert result["calls"] == [
        ["diagnostics", "preview"],
        ["diagnostics", "save"],
        ["/api/run-review", ""],
        ["/api/run-review", ""],
        ["/api/run", "ticket"],
    ]
    assert "trusted workflow" in result["prompts"][-1]
