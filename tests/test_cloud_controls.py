"""Qualify all six providers using isolated launch, status, transfer and release fixtures."""

from __future__ import annotations

import json
import subprocess
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path
from unittest.mock import Mock

import pytest
import yaml
from typer.testing import CliRunner

from chemrefine import cloud_commands, cloud_provider, cloud_run, compute
from chemrefine import cloud_controls as controls
from chemrefine import remote_wire as wire
from chemrefine.errors import ConfigError
from chemrefine.gui.app import create_app


@pytest.fixture
def home(tmp_path, monkeypatch):
    for area in ("CONFIG", "DATA", "STATE"):
        monkeypatch.setenv("XDG_" + area + "_HOME", str(tmp_path / area))
    monkeypatch.setenv("HOME", str(tmp_path))
    monkeypatch.setattr(cloud_provider.shutil, "which", lambda name: str(tmp_path / name))
    monkeypatch.setattr(
        cloud_run.subprocess, "run", Mock(side_effect=AssertionError("unexpected provider access"))
    )
    monkeypatch.setattr(cloud_run, "_spawn", Mock())
    return tmp_path


def profile(provider="aws", **overrides):
    data = {
        "provider": provider,
        "name": "demo",
        "kind": "elastic",
        "cpus": 4,
        "memory_gb": 8,
        "region": "test-east",
        "max_workers": 2,
        "max_minutes": 15,
        "hourly_usd": 2.0,
        "budget_usd": 10.0,
    }
    if provider == "runpod":
        data.update(accelerator="A100", gpus=1, image_id="lab/reference:1")
    data.update(overrides)
    compute.add(data)
    return compute.get_cloud(data["name"])


def launch(plan):
    return cloud_run.launch("demo", plan["directory"], 1, plan["approval"])


@pytest.mark.parametrize("provider", ["aws", "runpod", "gcp", "azure", "do", "oci"])
@pytest.mark.parametrize("lost_ack", [False, True])
def test_provider_matrix(home, monkeypatch, provider, lost_ack):
    target = profile(provider)
    commands = []
    active: dict[str, dict[str, str]] = {}

    def command(argv, **kwargs):
        commands.append(list(argv))
        if argv[0] == "rsync":
            folder = Path(argv[-1]) / "000000"
            folder.mkdir()
            (folder / "status").write_text("0\n")
            (folder / "success").touch()
            (folder / "step1.xyz").write_bytes(
                (kwargs["cwd"] / "inputs-000/000000/step1.xyz").read_bytes()
            )
            (folder / "outputs").mkdir()
            (folder / "outputs/steps.csv").write_text(
                "Step,Energy type,Energy (Hartree)\n1,electronic,-76.272000961693\n"
            )
            data = b""
        elif argv[1] == "--version":
            data = b"skypilot, version 0.15.0"
        elif argv[1] == "check":
            assert argv[2] == provider
            data = json.dumps(
                {"default": {cloud_provider._PROVIDER_NAMES[provider]: ["compute"]}}
            ).encode()
        elif argv[1] == "status":
            data = json.dumps(list(active.values())).encode()
        elif argv[1] == "launch":
            assert not active and "--down" in argv and "--detach-run" in argv
            spec = yaml.safe_load((kwargs["cwd"] / argv[-1]).read_text())
            assert spec["resources"]["infra"] == provider + "/test-east"
            assert spec["resources"]["max_hourly_cost"] == 2 and spec["api_server_access"] is False
            cluster = argv[argv.index("-c") + 1]
            active[cluster] = {
                "workspace": "default",
                "name": cluster,
                "status": "UP",
                "cluster_hash": "synthetic",
            }
            if lost_ack:
                raise subprocess.TimeoutExpired("sky", 10)
            data = b""
        elif argv[1] == "logs":
            data = b""
        else:
            assert argv[1] == "down" and list(active) == [argv[-1]]
            del active[argv[-1]]
            data = b""
        return subprocess.CompletedProcess(argv, 0, stdout=data)

    monkeypatch.setattr(cloud_run.subprocess, "run", command)
    plan = controls.control({"action": "reference", "name": "demo"})
    assert not commands and plan["reference"] and plan["estimated_usd"] == 0.84
    row = launch(plan)
    assert row["reference"]
    cloud_run.supervise(row["run_id"], cleanup=False)
    if lost_ack:
        assert controls.inventory(target)["observed"][0]["state"] == "matched"
        assert controls.assess()["alerts"]
        cloud_run.supervise(row["run_id"], cleanup=False, recovery=True)
    assert not active and controls.inventory(target)["observed"] == []
    answer = controls.control({"action": "verify", "id": row["run_id"]})
    assert answer["passed"] and answer["released"] and answer["provider"] == provider
    assert sum(a[1] == "launch" for a in commands) == 1
    assert sum(a[1] == "down" for a in commands) == 1
    assert controls.assess()["open_workers"] == 0
    assert controls.assess()["month_usd"] == 0.84
    folder = Path(row["results"]) / "000"
    table = folder / "000000/outputs/steps.csv"
    table.write_text("Step,Energy type,Energy (Hartree)\n1,wrong,123\n")
    with pytest.raises(ConfigError, match="changed"):
        controls.control({"action": "verify", "id": row["run_id"]})
    with pytest.raises(ConfigError, match="energy"):
        controls.measurement(folder)
    (folder / "000000/step1.xyz").write_text("changed")
    with pytest.raises(ConfigError, match="geometry"):
        controls.measurement(folder)
    table.unlink()
    with pytest.raises(ConfigError, match="missing"):
        (folder.parent.parent / "result-000.sha256").unlink()
        controls.control({"action": "verify", "id": row["run_id"]})


def test_concurrent_admission_is_atomic_and_holds_unknown_work(home, monkeypatch):
    target = profile()
    monkeypatch.setattr(cloud_provider, "check_cloud", Mock())
    controls.save_limits({"workers": 1, "open_usd": 1.0, "month_usd": 1.0, "require_alert": True})
    denied = controls.prepare("demo")
    with pytest.raises(ConfigError, match="billing"):
        launch(denied)
    assert controls.control({"action": "alert", "name": "demo", "confirm": True})["current"]
    with pytest.raises(ConfigError, match="approval"):
        launch(denied)
    plans = [controls.prepare("demo") for _ in range(6)]

    def submit(plan):
        try:
            return launch(plan)
        except ConfigError:
            return None

    with ThreadPoolExecutor(max_workers=6) as pool:
        admitted = list(filter(None, pool.map(submit, plans)))
    (winner,) = admitted
    assert cloud_run._spawn.call_count == 1
    state = controls.assess(target, 1, 0.84)
    assert (
        len(state["blocked"]) == 3 and state["open_workers"] == 1 and state["reserved_usd"] == 0.84
    )
    assert controls.assess()["alerts"]
    with pytest.raises(ConfigError):
        controls.verify_run(winner)
    with pytest.raises(ConfigError):
        controls.verify_run({**winner, "reference": False})
    item = winner["workers"][0]
    monkeypatch.setattr(
        cloud_provider,
        "list_workers",
        lambda _: {item["cluster"]: "unknown", "cr-" + "9" * 20 + "-005": "orphan"},
    )
    assert {
        x["state"] for x in controls.control({"action": "inventory", "name": "demo"})["observed"]
    } == {"identity_unconfirmed", "untracked"}
    monkeypatch.setattr(cloud_provider, "list_workers", lambda _: {})
    assert controls.inventory(target)["observed"][0]["state"] == "not_visible"
    monkeypatch.setattr(
        controls,
        "_runs",
        lambda: [{**winner, "workers": [{**item, "state": "complete"}], "created": 0}],
    )
    assert controls.assess()["month_usd"] == 0
    monkeypatch.setattr(cloud_provider, "list_workers", lambda _: {item["cluster"]: "same"})
    monkeypatch.setattr(
        controls,
        "_runs",
        lambda: [{**winner, "workers": [{**item, "identity": "same", "state": "complete"}]}],
    )
    assert controls.inventory(target)["observed"][0]["state"] == "still_visible"
    assert (
        controls.inventory(target.model_copy(update={"provider": "do"}))["observed"][0]["state"]
        == "untracked"
    )


def test_offline_guards_and_bad_replies(home, monkeypatch):
    target = profile()
    probe = Mock()
    monkeypatch.setattr(cloud_provider, "_probe", probe)
    monkeypatch.setattr(cloud_provider, "sky_executable", lambda: "/test/sky")
    worker = {"name": "cr-" + "a" * 20 + "-012", "cluster_hash": "hash", "workspace": "default"}
    probe.return_value = json.dumps(
        [{**worker, "workspace": "private"}, {**worker, "name": "other"}, worker]
    ).encode()
    assert cloud_provider.list_workers("do") == {worker["name"]: "hash"}
    raw: object
    for raw in ([worker, worker], {}, [{**worker, "cluster_hash": ""}]):
        probe.return_value = json.dumps(raw).encode()
        with pytest.raises(ConfigError):
            cloud_provider.list_workers("runpod")
    with pytest.raises(ConfigError):
        cloud_provider.list_workers("unexpected")
    with pytest.raises(ConfigError):
        controls.control({"action": "launch", "name": "demo"})
    with pytest.raises(ConfigError):
        controls.control({"action": "save", "confirm": False})
    with pytest.raises(ConfigError):
        controls.save_limits({"workers": True})
    with pytest.raises(ConfigError):
        controls.prepare(profile(name="small", cpus=2).name)
    plan = controls.prepare("demo")
    (Path(plan["directory"]) / "newfile.xyz").write_text("1\nmoved\nH 0 0 0\n")
    assert not controls.reference(Path(plan["directory"]), ["wrong"])
    (Path(plan["directory"]) / "step1.xyz").write_text("1\nmoved\nH 0 0 0\n")
    assert not controls.reference(Path(plan["directory"]), plan["files"])
    with pytest.raises(ConfigError):
        controls.prepare("demo")
    with pytest.raises(ConfigError, match="missing"):
        monkeypatch.setattr(cloud_run, "status", Mock(side_effect=FileNotFoundError))
        controls.control({"action": "verify", "id": "a" * 20})
    with monkeypatch.context() as m:
        m.setattr(
            controls,
            "_runs",
            lambda: [{"estimated_usd": -1, "profile": target.model_dump(), "created": 0}],
        )
        with pytest.raises(ConfigError, match="damaged"):
            controls.assess()
    with monkeypatch.context() as m:
        m.setattr(
            "chemrefine.tofu.status",
            lambda _: {"name": "demo", "phase": "ready", "workers": 1, "confirm_state": "hidden"},
        )
        assert controls.control({"name": "demo", "action": "tofu"}) == {
            "name": "demo",
            "phase": "ready",
            "workers": 1,
        }
    assert controls.control({"action": "limits"})["open_workers"] == 0


def test_billing_inventory_privacy_and_commands(home, monkeypatch):
    profile()
    query = Mock()
    monkeypatch.setattr(cloud_provider, "_probe", query)
    account = b'{"Account":"012345678912"}'
    query.side_effect = [
        account,
        b'{"Budgets":[{"BudgetType":"ALARM"},{"BudgetType":"COST","BudgetName":"private"}]}',
        b'{"Notifications":[{"private":"hidden"}]}',
    ]
    assert controls.control({"action": "budgets", "name": "demo"}) == {
        "cost_budgets": 1,
        "notifications": 1,
    }
    for values in (
        [b"{}"],
        [b'{"Account":"bad"}'],
        [account, b'{"Budgets":false}'],
        [account, b'{"Budgets":[{"BudgetType":"COST","BudgetName":""}]}'],
        [
            account,
            b'{"Budgets":[{"BudgetType":"COST","BudgetName":"ok"}]}',
            b'{"Notifications":false}',
        ],
        [b" " * (4 * 1024**2 + 1)],
    ):
        query.side_effect = values
        with pytest.raises(ConfigError):
            cloud_provider.aws_notifications()
    query.side_effect = [
        account,
        json.dumps({"Budgets": [{"BudgetType": "COST", "BudgetName": "private"}] * 11}).encode(),
        *[b'{"Notifications":[]}'] * 10,
    ]
    with pytest.raises(ConfigError, match="ten cost"):
        cloud_provider.aws_notifications()
    monkeypatch.setattr(cloud_provider.shutil, "which", lambda _: None)
    with pytest.raises(ConfigError, match="CLI"):
        cloud_provider.aws_notifications()
    cli = CliRunner()
    assert cli.invoke(cloud_commands.app, ["limits", "2", "10", "100", "--confirm"]).exit_code == 0
    assert cli.invoke(cloud_commands.app, ["safety", "--profile", "demo"]).exit_code == 0
    monkeypatch.setattr(cloud_provider, "list_workers", lambda provider: {})
    assert cli.invoke(cloud_commands.app, ["inventory", "--profile", "demo"]).exit_code == 0
    client = create_app(token="secret", desktop=True).test_client()
    origin = "http://127.0.0.1:17314"
    r = client.post(
        "/api/compute/cloud-controls",
        base_url=origin,
        json={"action": "profile", "name": "demo"},
        headers={"X-ChemRefine-Token": "secret", "Origin": origin},
    )
    assert r.status_code == 200 and r.get_json()["policy"]["workers"] == 2


def test_revised_policy_during_staging_aborts_before_new_spend(home, monkeypatch):
    profile()
    monkeypatch.setattr(cloud_provider, "check_cloud", Mock())
    proposal = controls.prepare("demo")
    emit = cloud_run.cloud_worker.write_task

    def changed(*args):
        emit(*args)
        controls.save_limits({"workers": 1})

    monkeypatch.setattr(cloud_run.cloud_worker, "write_task", changed)
    with pytest.raises(ConfigError, match="settings changed"):
        launch(proposal)
    cloud_run._spawn.assert_not_called()
    with pytest.raises(ConfigError):
        controls.control({"name": "demo", "action": "save", "extra": True})
    folder = Path(proposal["directory"])
    (folder / "step1.xyz").write_text((folder / "step1.xyz").read_text().replace("water", "other"))
    with pytest.raises(ConfigError, match="reference inputs changed"):
        controls.prepare("demo")


def test_changed_cloud_snapshot_blocks_cleanup(home, monkeypatch):
    target = profile()
    monkeypatch.setattr(cloud_provider, "check_cloud", Mock())
    row = launch(controls.prepare("demo"))
    root = cloud_run.receipt_root() / row["run_id"]
    worker = cloud_run._Worker(
        root, 0, target, "/fake", identity="legit", collected_state="complete", result_dir="000"
    )
    results = root / "results" / "000"
    results.mkdir(parents=True, mode=0o700)
    job = results / "000000"
    job.mkdir()
    (job / "success").touch()
    (job / "status").write_bytes(b"0\n")
    (root / "result-000.sha256").write_text(wire.pack(results))
    (job / "changed").write_bytes(b"modified")
    assert worker._reattach() == "recovery_required"


def test_reservation_and_result_sidecars_are_required_for_new_launches(home, monkeypatch):
    target = profile()
    monkeypatch.setattr(cloud_provider, "check_cloud", Mock())
    run = launch(controls.prepare("demo"))
    base = cloud_run.receipt_root() / run["run_id"]
    file = base / "run.json"
    original = file.read_bytes()
    proof = base / "reservation.sha256"
    assert proof.is_file() and run["reserved"]
    assert controls.assess()["open_workers"] == 1
    file.write_text(json.dumps({**json.loads(original), "estimated_usd": 0.01}))
    with pytest.raises(ConfigError, match="reservation"):
        controls.assess()
    file.unlink()
    with pytest.raises(ConfigError, match="missing"):
        controls.assess()
    file.write_bytes(original)
    proof.unlink()
    with pytest.raises(ConfigError, match="reservation"):
        controls.assess()
    legacy = json.loads(original)
    del legacy["reserved"]
    file.write_text(json.dumps(legacy))
    assert controls.assess()["open_workers"] == 1
    worker = cloud_run._Worker(
        base,
        0,
        target,
        "/fake",
        identity="ok",
        result_dir="000",
        collected_state="complete",
        evidence="0" * 64,
    )
    worker.submitted_at = 1
    worker.save("collected")
    receipt = base / "worker-000.json"
    data = json.loads(receipt.read_bytes())
    assert data["result_sha256"] == worker.evidence
    receipt.write_text(json.dumps({**data, "submitted_at": "unknown"}))
    with pytest.raises(ConfigError, match="submission time"):
        controls.assess()
    folder = base / "results" / "000"
    folder.mkdir(mode=0o700, parents=True)
    (folder / "000000").mkdir()
    (folder / "000000" / "status").write_text("0\n")
    (folder / "000000" / "success").touch()
    assert worker._reattach() == "recovery_required"
    (base / "result-000.sha256").write_text(wire.pack(folder))
    assert worker._reattach() == "recovery_required"
    worker.evidence = wire.pack(folder)
    assert worker._reattach() == "complete"
    stage = folder / "000000"
    (stage / "outputs").mkdir()
    (stage / "step1.xyz").write_bytes(
        (Path(run["results"]).parent / "inputs-000/000000/step1.xyz").read_bytes()
    )
    for bad in (
        "Step,Step,Energy type,Energy (Hartree)\n0,1,electronic,-1\n",
        "Step,Energy type,Energy (Hartree)\n1,electronic,-1,-2\n",
    ):
        (stage / "outputs/steps.csv").write_text(bad)
        with pytest.raises(ConfigError, match="energy"):
            controls.measurement(folder)
