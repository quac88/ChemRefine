"""Offline desktop Slurm round trips. No host access or real submission in these tests."""

from __future__ import annotations

import hashlib
import json
import os
import shlex
import subprocess
import sys
import threading
import time
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import Mock

import pytest
from pydantic import ValidationError

from chemrefine import (
    __version__,
    cluster,
    compute,
    remote,
    slurm_results,
    slurm_review,
    worker_setup,
    workflows,
)
from chemrefine import remote_wire as wire
from chemrefine.errors import ConfigError
from chemrefine.gui.app import create_app
from chemrefine.gui.slurm import Session

JOB = {
    "name": "lab",
    "cpus": 4,
    "gpus": 0,
    "memory_gb": 8,
    "minutes": 15,
    "partition": "cpu-preempt",
}
CHOICE = {"job": JOB, "water": True, "scratch": True, "directory": ""}
START = {"action": "review", "selection": CHOICE}
TABLE = b"Step,Conformer,Energy (Hartree),Energy type\n1,0,-76.27200096169338,electronic\n"


@pytest.fixture
def host(tmp_path, monkeypatch):
    """An isolated, observable worker double speaking the real wire protocol."""
    for key in ("DATA", "CONFIG", "STATE"):
        monkeypatch.setenv("XDG_" + key + "_HOME", str(tmp_path / key))
    compute.add({"name": "lab", "host": "g2", "kind": "cluster", "max_cores": 4})
    compute.add({"name": "desk", "host": "my-workstation", "kind": "ssh", "max_cores": 4})
    fake = tmp_path / "python"
    worker = fake / "worker-wheel" / f"chemrefine-{__version__}-py3-none-any.whl"
    worker.parent.mkdir(parents=True)
    worker.write_bytes(b"verified")
    manifest = tmp_path / "manifest.json"
    manifest.write_text(
        json.dumps(
            {
                "worker_sha256": hashlib.sha256(b"verified").hexdigest(),
                "version": __version__,
                "revision": "1" * 40,
            }
        )
    )
    monkeypatch.setattr(worker_setup, "sys", SimpleNamespace(prefix=str(fake)))
    state = SimpleNamespace(
        requests=[],
        status="queued",
        path=tmp_path / "job",
        manifest=manifest,
        history={"cursor": "a" * 64, "count": 0, "previous": None, "available_mb": 123456},
        accounting=None,
        version=__version__,
        parts=["cpu-preempt"],
        calls=0,
    )

    def exchange(host, command, source, response, *, timeout):
        assert host == "g2"
        args = shlex.split(command)
        assert args[:4] == ["python3", "-I", "-B", "-c"]
        if args[4] == cluster._PROBE:
            result = {
                "version": state.version,
                "partitions": state.parts,
                "worker_status": "ok",
                "worker_check_ms": 28000,
            }
            response.write(json.dumps(result).encode())
            return
        data = json.loads(args[5])
        action = data["action"]
        state.requests.append(action)
        if action == "review":
            if data["water"]:
                assert len(data["pins"]["3.12"]) == 39
            response.write(json.dumps(state.history).encode())
            return
        if action == "account":
            evidence = state.accounting
            if evidence is None:
                evidence = {
                    "job_id": "407",
                    "job_name": data["job_name"],
                    "cluster": "test",
                    "partition": "cpu-preempt",
                    "cpus": "4",
                    "state": "COMPLETED",
                    "exit": "0:0",
                    "elapsed": "00:01:21",
                }
            response.write(json.dumps(evidence).encode())
            return
        request = wire.read(source, cluster.Request)
        assert data["key"] == request.ticket.payload
        assert (
            request.action == action and data["scratch"] and data["run_id"] == request.ticket.run_id
        )
        checksum = None
        if action == "launch":
            state.calls += 1
            wire.unpack(source, state.path, request.ticket.payload)
        else:
            assert action == "recover"
            state.status = "complete"
            tree = state.path / "000000"
            (tree / "status").write_text("0")
            (tree / "success").touch()
            (tree / "outputs").mkdir(exist_ok=True)
            (tree / "outputs/steps.csv").write_bytes(TABLE)
            checksum = wire.pack(state.path)
        response.write(
            wire.line(
                cluster.Reply(
                    ticket=request.ticket, job_id="407", state=state.status, checksum=checksum
                )
            )
        )
        if checksum:
            wire.pack(state.path, response)

    monkeypatch.setattr(slurm_review, "verify_alias", Mock())
    monkeypatch.setattr(cluster, "_ssh", exchange)
    return state


def await_task(session, body):
    """Drive UI start/status requests separately, just like the desktop."""
    start = session.request(body)
    stop = time.monotonic() + 8
    while start["busy"]:
        assert time.monotonic() < stop
        time.sleep(0.01)
        start = session.request({"action": "status", "operation": start["operation"]})
    return start


def finish(session):
    """Launch and recover a single synthetic water job."""
    plan = await_task(session, START)["plan"]
    assert "approval" not in plan and plan["partitions"] == ["cpu-preempt"]
    assert plan["packages"] == 39 and plan["reference"]["title"].startswith("Water")
    assert plan["payload"] == "30cf879e341c08c0921a585d4f3a81ce5adbadf1118ec9566b57a290020cbe91"
    assert not plan["repeat"]
    request = {"action": "submit", "run_id": plan["run_id"], "confirm": True, "repeat": False}
    queued = await_task(session, request)["job"]
    assert queued["state"] == "queued"
    with pytest.raises(ConfigError, match="not active"):
        session.request(request)
    assert "Matching job" in await_task(session, START)["error"]
    done = await_task(session, {"action": "collect", "run_id": plan["run_id"]})["job"]
    assert done["state"] == "complete" and done["scratch"] and done["water"]
    return done


def test_desktop_review_follow_evidence_and_two_file_handoff(host, tmp_path, monkeypatch):
    session = Session()
    done = finish(session)
    rid = done["run_id"]
    record = {"run_id": rid, "index": 0}
    result = await_task(session, {"action": "report", **record})["report"]
    assert result["job_id"] == "407" and result["allocation_accounting"]["exit"] == "0:0"
    assert result["agrees"] and result["energy_hartree"] == -76.27200096169338
    assert result["table_sha256"] == hashlib.sha256(TABLE).hexdigest()
    assert result["preview"][0]["Energy (Hartree)"] == "-76.27200096169338"
    assert result["worker_sha256"] == hashlib.sha256(b"verified").hexdigest()
    assert result["files"] == 7 and result["desktop_revision"] == "1" * 40
    saved = await_task(session, {"action": "save", **record, "parent": str(tmp_path)})
    folder = Path(saved["saved"])
    assert sorted(p.name for p in folder.iterdir()) == ["G2-report.json", "steps.csv"]
    assert (folder / "steps.csv").read_bytes() == TABLE
    with pytest.raises(ConfigError, match="already"):
        slurm_results.export(rid, 0, str(tmp_path))
    with pytest.raises(ConfigError, match="existing"):
        slurm_results.export(rid, 0, str(tmp_path / "missing"))
    assert host.requests == ["review", "launch", "recover", "account"]
    assert host.calls == 1
    prior = await_task(session, START)["plan"]
    assert prior["repeat"] and prior["previous"] == ["407"]
    request = {"action": "submit", "run_id": prior["run_id"], "confirm": True, "repeat": False}
    assert "completed match" in await_task(session, request)["error"]
    assert host.calls == 1
    other = tmp_path / "other"
    other.mkdir()
    real_run = subprocess.run

    def receive(command, **kwargs):
        assert command[-2] == "my-workstation"
        header, body = kwargs["input"].split(b"\n", 1)
        assert [k for k, _, _ in json.loads(header)["files"]] == ["G2-report.json", "steps.csv"]
        assert b"nonce" not in body and b"api_key" not in body
        assert shlex.split(command[-1]) == ["python3", "-I", "-B", "-c", slurm_results._SEND]
        return real_run(
            [sys.executable, "-I", "-B", "-c", slurm_results._SEND],
            env={**os.environ, "HOME": str(other)},
            input=kwargs["input"],
            capture_output=True,
        )

    monkeypatch.setattr(remote, "ssh_command", lambda host, cmd: ["ssh", host, cmd])
    monkeypatch.setattr(subprocess, "run", receive)
    delivery = {
        "action": "send",
        **record,
        "name": "desk",
        "host": "my-workstation",
        "confirm": True,
    }
    assert await_task(session, delivery)["sent"].endswith(rid + "-1")
    target = other / "ChemRefine-reports" / (rid + "-1")
    assert (target / "steps.csv").read_bytes() == TABLE
    assert len(list(target.iterdir())) == 2
    assert "already exists" in await_task(session, delivery)["error"]
    assert "unchanged" in await_task(session, {**delivery, "host": "changed"})["error"]
    for status, match in ((255, "unreachable"), (0, "unconfirmed")):
        monkeypatch.setattr(
            subprocess,
            "run",
            Mock(return_value=subprocess.CompletedProcess([], status, b"private", b"timed out")),
        )
        assert match in await_task(session, delivery)["error"]
    assert host.calls == 1


def test_submission_review_is_private_expiring_and_single_use(host, tmp_path, monkeypatch):
    client = create_app(token="desktop", desktop=True).test_client()
    origin = "http://127.0.0.1:5012"

    def post(data):
        return client.post(
            "/api/compute/slurm",
            base_url=origin,
            json=data,
            headers={"Origin": origin, "X-ChemRefine-Token": "desktop"},
        )

    assert client.post("/api/compute/slurm", json=START).status_code == 401
    assert (
        client.post(
            "/api/cluster/launch", headers={"X-ChemRefine-Token": "desktop"}, json={}
        ).status_code
        == 400
    )
    assert post({"action": "unknown"}).status_code == 400
    assert post({"action": "status", "operation": ""}).get_json()["action"] == "idle"
    assert post({"action": "status", "operation": "a" * 24}).status_code == 400
    assert (
        post(
            {
                "action": "send",
                "confirm": 1,
                "name": "desk",
                "host": "desk",
                "run_id": "b" * 20,
                "index": 0,
            }
        ).status_code
        == 400
    )
    session = Session()
    gate = threading.Event()

    def hold(*_args):
        gate.wait(3)
        raise RuntimeError("private")

    original = slurm_review.prepare
    monkeypatch.setattr(slurm_review, "prepare", hold)
    try:
        session.request(START)
        with pytest.raises(ConfigError, match="in progress"):
            session.request(START)
    finally:
        gate.set()
    for thread in threading.enumerate():
        if thread.name == "slurm-desktop":
            thread.join(3)
    assert "unexpectedly" in session.request({"action": "status", "operation": ""})["error"]
    monkeypatch.setattr(slurm_review, "prepare", Mock(side_effect=OSError("private")))
    assert "file access" in await_task(session, START)["error"]
    monkeypatch.setattr(slurm_review, "prepare", original)
    summary = await_task(session, START)["plan"]
    session._until = 0
    with pytest.raises(ConfigError, match="Review"):
        session.request(
            {"action": "submit", "confirm": True, "run_id": summary["run_id"], "repeat": False}
        )
    assert host.calls == 0


def test_validated_resources_and_mutation_guards(host, monkeypatch, tmp_path):
    choice = slurm_review.Selection.model_validate(CHOICE)
    for change in ({"directory": "/unexpected"}, {"water": False}, {"job": {**JOB, "cpus": 2}}):
        with pytest.raises(ValidationError):
            slurm_review.Selection.model_validate({**CHOICE, **change})

    def prepare(**options):
        return slurm_review.prepare(choice.model_copy(update=options), lambda _: None)

    with pytest.raises(ConfigError, match="scratch"):
        prepare(scratch=False)
    host.version = "1.0.0"
    with pytest.raises(ConfigError, match="differs"):
        prepare()
    host.version = __version__
    host.parts = ["other"]
    with pytest.raises(ConfigError, match="partition"):
        prepare()
    host.parts = ["cpu-preempt"]
    host.history["available_mb"] = 0
    with pytest.raises(ConfigError, match="no free"):
        prepare()
    host.history["available_mb"] = 2048
    host.history["previous"] = "4376904"
    plan = prepare()
    assert plan.repeat and plan.summary["previous"] == ["4376904"]
    host.history["previous"] = "unexpected details"
    with pytest.raises(ConfigError, match="history"):
        prepare()
    host.history["previous"] = None
    old = host.manifest.read_text()
    host.manifest.write_text(old.replace("1" * 40, "wrong"))
    with pytest.raises(ConfigError, match="revision"):
        prepare()
    host.manifest.write_text(old)
    plan = prepare()
    with pytest.raises(ConfigError, match="Staged data"):
        cluster.launch(
            plan.job,
            str(plan.source),
            plan.approval,
            workspace=plan.workspace.model_copy(update={"payload": "c" * 64}),
        )
    monkeypatch.setattr(slurm_review.portable_files, "is_private", lambda *a, **k: False)
    with pytest.raises(ConfigError, match="private"):
        prepare()


@pytest.mark.parametrize(
    ("code", "message"),
    [(30, "scratch"), (31, "reservation"), (32, "history"), (33, "verification")],
)
def test_workspace_diagnostics_never_echo_remote_output(monkeypatch, tmp_path, code, message):
    monkeypatch.setattr(remote.shutil, "which", lambda _: str(tmp_path / "ssh"))
    monkeypatch.setattr(
        subprocess,
        "run",
        Mock(return_value=subprocess.CompletedProcess([], code, b"private", b"private")),
    )
    with pytest.raises(ConfigError, match=message) as exc:
        cluster.inspect("g2", {"action": "review"})
    assert "secret-token" not in str(exc.value)


@pytest.mark.parametrize(
    "body",
    [
        TABLE.replace(b"electronic", b"other"),
        TABLE.replace(b"-76.27200096169338", b"nan"),
        TABLE + TABLE.splitlines(keepends=True)[1],
        b"",
        b"other,no\nx,y\n",
    ],
)
def test_water_requires_a_single_finite_electronic_energy(body):
    with pytest.raises(ConfigError, match="energy table"):
        slurm_results._table(body, True)


def test_completed_history_remains_accessible_and_cannot_share_changed_data(host, monkeypatch):
    done = finish(Session())
    rid = done["run_id"]
    path = Path(done["results"])
    job = path / "000000"
    local = wire.directory("cluster-client", rid)
    receipt = json.loads((local / "run.json").read_bytes())
    # A pre-GUI receipt has neither a workspace descriptor nor the current desktop revision.
    receipt.pop("workspace")
    (local / "run.json").write_text(json.dumps(receipt))
    host.accounting = {}
    summary, _ = slurm_results.report(rid)
    assert summary["water"] and summary["desktop_revision"] is None
    assert not summary["allocation_accounting"]
    host.accounting = {"unknown": True}
    with pytest.raises(ConfigError, match="Unrecognized accounting"):
        slurm_results.report(rid)
    host.accounting = {
        "job_id": "407",
        "job_name": "wrong",
        "cluster": "g2",
        "partition": "cpu-preempt",
        "cpus": "4",
        "state": "COMPLETED",
        "exit": "0:0",
        "elapsed": "00:00:17",
    }
    with pytest.raises(ConfigError, match="does not match"):
        slurm_results.report(rid)
    with pytest.raises(ConfigError, match="Collect"):
        slurm_results.report(rid, 5)
    with pytest.raises(ConfigError, match="Restore"):
        cluster.bound_host("lab", "0" * 64)
    monkeypatch.setattr(cluster, "inspect", Mock(side_effect=ConfigError("SSH unavailable")))
    assert slurm_results.report(rid)[0]["allocation_accounting"] is None
    (job / "status").write_text("1\n")
    with pytest.raises(ConfigError, match="changed"):
        slurm_results.report(rid)

    def resign():
        receipt["checksum"] = wire.pack(path)
        (local / "run.json").write_text(json.dumps(receipt))

    resign()
    with pytest.raises(ConfigError, match="success"):
        slurm_results.report(rid)
    (job / "status").write_text("0\n")
    seed = job / "step1.xyz"
    original = seed.read_bytes()
    seed.write_bytes(b"something else")
    resign()
    with pytest.raises(ConfigError, match="geometry"):
        slurm_results.report(rid)
    seed.write_bytes(original)
    (job / "outputs/steps.csv").unlink()
    resign()
    with pytest.raises(ConfigError, match="folder"):
        slurm_results.report(rid)


def test_custom_selection_never_claims_a_reference_match(host, tmp_path, monkeypatch):
    source = tmp_path / "my study"
    workflows.copy_workflow("pyscf-water", source)
    selection = slurm_review.Selection.model_validate(
        {**CHOICE, "directory": str(source), "water": False}
    )
    review = slurm_review.prepare(selection, lambda _: None)
    assert review.summary["reference"] is None and not review.summary["packages"]
    done = cluster.recover(review.submit(False)["run_id"])
    info, _ = slurm_results.report(done["run_id"])
    assert not info["water"] and "agrees" not in info
    assert slurm_review._check_local("another", review.workspace.payload) == []
    monkeypatch.setattr(
        cluster, "recent", lambda **kw: [{**done, "state": "failed", "job_id": None}]
    )
    assert not slurm_review._check_local("lab", review.workspace.payload)
    src = slurm_review.reference_study() / "step1.xyz"
    src.write_text(src.read_text().replace("0.757200000", "0.757100000"))
    with pytest.raises(ConfigError, match="reference inputs"):
        slurm_review.prepare(slurm_review.Selection.model_validate(CHOICE), lambda _: None)


def test_browser_cannot_invoke_desktop_actions():
    c = create_app(token="client", desktop=False).test_client()
    r = c.post("/api/compute/slurm", headers={"X-ChemRefine-Token": "client"}, json=START)
    assert r.status_code == 400


def test_desktop_build_is_safe_to_display(host):
    original = json.loads(host.manifest.read_text())
    for build, expected in [("2.0.0.dev4-r3", "2.0.0.dev4-r3"), ("bad <value>", __version__)]:
        host.manifest.write_text(json.dumps({**original, "desktop_build": build}))
        assert worker_setup.desktop_build() == expected


def test_g2_alias_must_expand_exactly_before_connecting(monkeypatch, tmp_path):
    monkeypatch.setattr(remote.shutil, "which", lambda _: str(tmp_path / "ssh"))
    call = Mock(
        return_value=subprocess.CompletedProcess(
            [], 0, b"hostname ganymede2.circ.utdallas.edu\nuser private\n", b""
        )
    )
    monkeypatch.setattr(subprocess, "run", call)
    slurm_review.verify_alias("other-cluster")
    call.assert_not_called()
    slurm_review.verify_alias("g2")
    assert call.call_args.args[0][1:] == ["-G", "-T", "--", "g2"]
    call.return_value = subprocess.CompletedProcess([], 0, b"hostname g2\nuser private\n", b"")
    with pytest.raises(ConfigError, match="spelling and case") as error:
        slurm_review.verify_alias("G2")
    assert "private" not in str(error.value)
