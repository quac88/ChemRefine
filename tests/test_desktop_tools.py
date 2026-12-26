"""Verify desktop-only actions, reconnect without replay and persist opt-in update preferences."""

from __future__ import annotations

import threading
import time
from unittest.mock import Mock

import pytest
from test_cluster_builder import _run

from chemrefine import desktop_updates as u
from chemrefine.errors import ConfigError
from chemrefine.gui import maintenance as m
from chemrefine.gui.app import create_app


@pytest.fixture
def desk(tmp_path, monkeypatch):
    for area in ("CONFIG", "STATE", "DATA"):
        monkeypatch.setenv("XDG_" + area + "_HOME", str(tmp_path / area))
    app = u.Desktop(edition="main", target="windows-x86_64", build="2.0.0", revision="b" * 40)
    monkeypatch.setattr(u, "identity", lambda: app)
    monkeypatch.setattr(m.environments, "inventory", lambda: {"local": True})
    monkeypatch.setattr(m.qualification, "suites", lambda: [])
    monkeypatch.setattr(u, "_response", Mock(side_effect=AssertionError("network")))
    return app


def test_actions_require_the_native_private_session_and_confirmation(desk, monkeypatch):
    origin = "http://127.0.0.1:35867"
    headers = {"Origin": origin, "X-ChemRefine-Token": "session"}
    url = "/api/compute/tools"
    for native in (False, True):
        client = create_app(token="session", desktop=native).test_client()
        assert client.post(url, json={"action": "status"}).status_code == 401
        res = client.post(url, base_url=origin, headers=headers, json={"action": "status"})
        assert res.status_code == (200 if native else 400)
    for data in (
        {"action": "open", "confirm": True, "file": "malicious"},
        {"action": "install", "extra": "unknown"},
        {"action": "delete", "confirm": True},
        {"action": "check", "host": "elsewhere"},
    ):
        assert client.post(url, base_url=origin, headers=headers, json=data).status_code == 400
    assert not u._response.called
    started = threading.Event()
    release = threading.Event()

    def task(action, extra, key, progress):
        progress("Importing")
        started.set()
        assert release.wait(6)
        return {"message": "Done"}

    monkeypatch.setattr(m.environments, "manage", task)
    session = m.Session()
    req = {"action": "verify", "confirm": True, "extra": "example"}
    first = session.request(req)
    try:
        assert first["busy"] and started.wait(5)
        with pytest.raises(ConfigError, match="already"):
            session.request(req)
        view = session.request({"action": "status"})
        assert view["operation"] == first["operation"] and view["message"] == "Importing"
    finally:
        release.set()
    for thread in threading.enumerate():
        if thread.name == "desktop-tools":
            thread.join(5)
    assert session.request({"action": "status"})["message"] == "Done"


def test_read_only_preferences_skip_offline_and_repeat_checks(desk, monkeypatch):
    session = m.Session()
    assert not session.automatic()
    obj = {"action": "settings", "mode": "notify", "channel": "preview", "confirm": True}
    assert session.request(obj)["preferences"]["mode"] == "notify"
    with monkeypatch.context() as mm:
        start = Mock()
        mm.setattr(session, "request", start)
        assert session.automatic()
        start.assert_called_once_with({"action": "check"})
        u.configure(desk, u.Preferences(channel="preview", checked=int(time.time()), mode="notify"))
        assert session.automatic() and start.call_count == 1
    monkeypatch.setattr(u, "discover", lambda *a: [])
    session._execute({"action": "check"})
    assert "No newer" in session.request({"action": "status"})["message"]
    assert u.settings(desk).checked > 0
    monkeypatch.setattr(u, "settings", Mock(side_effect=ConfigError("bad")))
    assert not session.automatic()


def test_automatic_staging_backs_up_existing_package_first(desk, monkeypatch):
    artifact = u.Artifact(size=10, sha256="1" * 64)
    step = u.Offer(channel="preview", artifact=artifact, build="2.1.0", revision="a" * 40)
    current = step.model_copy(update={"build": desk.build, "revision": desk.revision})
    previous = step.model_copy(update={"build": "1.8.0", "revision": "c" * 40})
    session = m.Session()
    calls = []
    monkeypatch.setattr(u, "stage", lambda app, offer, progress: calls.append(offer))
    monkeypatch.setattr(u, "discover", lambda *a: [step, current, previous])
    assert "Update available" in session._perform({"action": "check"}) and not calls
    u.configure(desk, u.Preferences(channel="preview", mode="download"))
    session._execute({"action": "check"})
    assert calls == [current, step]
    body = {
        "action": "download",
        "revision": previous.revision,
        "sha256": artifact.sha256,
        "confirm": True,
    }
    session._execute(body)
    assert calls == [current, step, previous]
    session._offers = [step]
    with pytest.raises(ConfigError, match="rollback"):
        session._stage(desk, step)
    session._execute(body)
    assert "changed" in session.request({"action": "status"})["error"]
    monkeypatch.setattr(u, "discover", Mock(side_effect=OSError("private detail")))
    session._execute({"action": "check"})
    assert "private detail" not in session.request({"action": "status"})["error"]


def test_installer_handoff_fails_closed_on_active_work(desk, monkeypatch):
    app = desk.model_copy(update={"channel": "stable"})
    item = u.Offer(
        channel="stable",
        build="2.0.1",
        revision="a" * 40,
        artifact=u.Artifact(size=3, sha256="1" * 64),
    )
    monkeypatch.setattr(u, "identity", lambda: app)
    monkeypatch.setattr(u, "cached", lambda *a: [item])
    launch = Mock()
    monkeypatch.setattr(u, "open_installer", launch)
    session = m.Session()
    body = {
        "action": "open",
        "revision": item.revision,
        "sha256": item.artifact.sha256,
        "confirm": True,
    }
    for state in ({"warnings": ["unknown"]}, {"warnings": [], "rows": [{"active": True}]}):
        monkeypatch.setattr(m.jobs, "overview", Mock(return_value=state))
        with pytest.raises(ConfigError, match="active"):
            session._perform(body)
    launch.assert_not_called()
    monkeypatch.setattr(m.jobs, "overview", lambda: {"warnings": [], "rows": []})
    assert "Opened" in session._perform(body)
    launch.assert_called_once_with(app, item)
    for result in (True, False):
        monkeypatch.setattr(m.qualification, "run", Mock(return_value={"passed": result}))
        session._execute({"action": "validate", "extra": "core"})
        assert session.request({"action": "status"})["report"]["passed"] is result


def test_ui_local_and_update_approvals():
    out = _run("""
      b.page='tools';b.tools.inventory={local:true,packages:[]};b.tools.identity={channel:'preview'};
      b.toolTask=body=>calls.push(body);
      const row={extra:'science',pinned:true};
      const file={downloaded:false,revision:'known',sha256:'digest',name:'tested',build:'2.1.0'};
      b.engineAction(row,'install');b.updateAction(file);b.runQualification({id:'science',ready:true});
      allow=true;b.engineAction(row,'verify');b.engineAction(row,'restore','original');
      b.runQualification({id:'core',ready:true});b.updateAction(file);
      b.updateAction({...file,downloaded:true});b.setUpdateMode();
      send({calls,prompts});
    """)
    assert [c["action"] for c in out["calls"]] == [
        "verify",
        "restore",
        "validate",
        "download",
        "open",
        "settings",
    ]
    assert all(c["confirm"] for c in out["calls"])
    assert all("url" not in c and "path" not in c for c in out["calls"])
    assert "show the installer folder" in out["prompts"][-1]


def test_explicit_check_reports_current_and_stale_cached_open_is_refused(desk, monkeypatch):
    current = u.Offer(
        channel="preview",
        build=desk.build,
        revision=desk.revision,
        artifact=u.Artifact(size=1, sha256="1" * 64),
    )
    monkeypatch.setattr(u, "discover", lambda *a: [current])
    session = m.Session()
    session.request({"action": "check"})
    for thread in threading.enumerate():
        if thread.name == "desktop-tools":
            thread.join(5)
    assert "No newer" in session.request({"action": "status"})["message"]
    monkeypatch.setattr(u, "cached", lambda *a: [current])
    with pytest.raises(ConfigError, match="expired"):
        session._perform(
            {"action": "open", "revision": "d" * 40, "sha256": current.artifact.sha256}
        )
    launch = Mock()
    monkeypatch.setattr(u, "open_installer", launch)
    session._perform(
        {"action": "open", "revision": current.revision, "sha256": current.artifact.sha256}
    )
    launch.assert_called_once_with(desk, current)


def test_all_local_checks_install_only_reviewed_missing_cpu_packages(desk, monkeypatch):
    suites = [
        {"id": "core", "title": "Contracts", "ready": True},
        {"id": "installed", "title": "Here", "ready": True},
        {"id": "missing", "title": "Optional", "ready": False},
    ]
    monkeypatch.setattr(m.qualification, "suites", lambda: suites)
    packages = Mock()
    monkeypatch.setattr(m.environments, "manage", packages)
    run = Mock(side_effect=lambda name, progress: {"passed": True, "suite": name, "cases": []})
    monkeypatch.setattr(m.qualification, "run", run)
    session = m.Session()
    body = {
        "action": "check-local",
        "suites": ["core", "installed", "missing"],
        "install": ["missing"],
        "confirm": True,
    }
    with pytest.raises(ConfigError, match="review"):
        session._perform({**body, "install": ["not-approved"]})
    with pytest.raises(ConfigError, match="review"):
        session._perform({**body, "suites": ["installed"]})
    with pytest.raises(ConfigError):
        session.request({**body, "extra": "unrelated"})
    with pytest.raises(ConfigError):
        session.request({**body, "confirm": False})
    with monkeypatch.context() as patch:
        patch.setattr(m.environments, "inventory", lambda: {"local": False})
        with pytest.raises(ConfigError, match="review"):
            session._perform(body)
    packages.assert_not_called()
    run.assert_not_called()
    session.request(body)
    for thread in threading.enumerate():
        if thread.name == "desktop-tools":
            thread.join(5)
    status = session.request({"action": "status"})
    assert not status["busy"] and not status.get("error")
    assert [r["suite"] for r in status["reports"]] == body["suites"]
    assert packages.call_count == 1 and packages.call_args.args[:3] == ("install", "missing", "")
    assert run.call_count == 3
    suites[-1]["ready"] = True
    with pytest.raises(ConfigError, match="review"):
        session._perform(body)
    run.side_effect = lambda name, progress: {"passed": False, "suite": name}
    session._execute({**body, "install": []})
    stopped = session.request({"action": "status"})
    assert "needs review" in stopped["message"] and len(stopped["reports"]) == 1
    assert packages.call_count == 1 and run.call_count == 4


def test_local_suites_preview_names_sources_and_respect_cancellation():
    data = _run("""
      b.page="tools"; b.tools.suites=[
        {id:"core",count:8,ready:true},{id:"a",count:16,ready:false},{id:"b",count:3,ready:true}];
      const inventory={packages:[{extra:"a",pinned:true},{extra:"b",pinned:false}],local:true};
      b.tools.inventory=inventory;
      b.toolTask=body=>calls.push(body);
      b.runLocalChecks();
      allow=true;
      b.runLocalChecks();
      b.tools.suites[1].ready=true;b.tools.suites[2].ready=false;
      b.runLocalChecks();
      b.tools.suites[2].ready=true;
      b.runLocalChecks();
      inventory.local=false;b.runLocalChecks();
      b.tools.reports=[{cases:[{passed:true},{passed:false}]},{cases:[{passed:true}]}];
      send({prompts,calls,total:b.checkedTotal()});
    """)
    assert len(data["calls"]) == 3 and [r["install"] for r in data["calls"]] == [["a"], ["b"], []]
    assert data["calls"][0]["suites"] == ["core", "a", "b"]
    assert all(r["action"] == "check-local" and r["confirm"] for r in data["calls"])
    assert "verified wheel" in data["prompts"][0] and "PyPI" in data["prompts"][2]
    assert data["total"] == 2 and "27 checks" in data["prompts"][3]
