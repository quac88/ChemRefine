"""Pool controller tests. Use real staged workflows with local child and provider fakes."""

from __future__ import annotations

import fcntl
import os
import subprocess
import sys
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import Mock

import pytest
import yaml

from chemrefine import cloud_plan, cloud_run, compute, pool, pool_store, remote, slurm
from chemrefine.errors import ConfigError, WriteRefusedError

_TARGETS = {
    "desk": {"kind": "local", "max_cores": 2},
    "campus": {"kind": "slurm", "max_cores": 4},
    "one": {"kind": "ssh", "host": "private1", "max_cores": 2},
    "two": {"kind": "ssh", "host": "private2", "max_cores": 2},
    "vm": {"kind": "cloud", "host": "private3", "max_cores": 2},
    "elastic": {
        "kind": "elastic",
        "provider": "aws",
        "region": "us-east-1",
        "cpus": 2,
        "memory_gb": 4,
        "max_workers": 2,
        "max_minutes": 30,
        "hourly_usd": 1.0,
        "budget_usd": 5.0,
        "image_id": "ami-ready",
    },
}


@pytest.fixture(autouse=True)
def isolated(tmp_path, monkeypatch):
    monkeypatch.setenv("HOME", str(tmp_path))
    monkeypatch.setenv("XDG_CONFIG_HOME", str(tmp_path / "config"))
    monkeypatch.setenv("XDG_STATE_HOME", str(tmp_path / "state"))
    monkeypatch.setattr(os, "sched_getaffinity", lambda pid: {0, 1, 2, 3})
    monkeypatch.setattr(pool.cloud_provider, "sky_environment", lambda p: {})
    monkeypatch.setattr(slurm, "sbatch_available", lambda **kw: True)
    monkeypatch.setattr(slurm, "scheduler_reachable", lambda: True)
    for module, actions in (
        (subprocess, ("Popen", "run")),
        (remote, ("launch", "wait")),
        (cloud_run, ("launch", "recover")),
    ):
        for action in actions:
            monkeypatch.setattr(module, action, Mock(side_effect=AssertionError("live call")))


@pytest.fixture
def batch(tmp_path, monkeypatch):
    """Use real profile resolution, approval, staging and child ticket generation."""
    source = tmp_path / "examples"
    for letter in "ab":
        folder = source / letter
        folder.mkdir(parents=True)
        (folder / "input.yaml").write_text(
            "input: seed.xyz\nmax_cores: 10\nsteps: [{step: 1, engine: fake}]\n"
        )
        (folder / "seed.xyz").write_text(f"1\n{letter}\nH 0 0 0\n")
    spawn = Mock()
    monkeypatch.setattr(pool, "_spawn", spawn)

    def plan(*names, minutes=10):
        for name in names:
            compute.add({"name": name, **_TARGETS[name]})
        pool_store.save(
            pool_store.parse(
                {
                    "name": "team",
                    "members": [{"profile": n, "minutes": 1} for n in names],
                    "policy": {
                        "max_cpus": 12,
                        "max_workers": 2,
                        "allow_cloud": True,
                        "deadline_minutes": minutes,
                        "budget_usd": 10,
                    },
                }
            )
        )
        return pool.preview("team", str(source))

    def launch(*names, minutes=10):
        review = plan(*names, minutes=minutes)
        key = review["approval"][:20]
        receipt = pool.launch("team", str(source), None, review["approval"])
        spawn.assert_called_once_with(key, False)
        assert receipt["run_id"] == key and receipt["state"] == "pending"
        return key, Path(receipt["results"])

    return SimpleNamespace(source=source, spawn=spawn, plan=plan, launch=launch)


@pytest.mark.parametrize("recovery", [True, False])
def test_spawn_uses_only_opaque_id_and_fixed_program(monkeypatch, recovery):
    start = Mock()
    monkeypatch.setattr(subprocess, "Popen", start)
    key = "a" * 20
    pool._spawn(key, recovery)
    argv = start.call_args.args[0]
    assert argv[:3] == [sys.executable, "-P", "-c"]
    assert argv[4:] == [key, "recover" if recovery else "launch"]
    assert start.call_args.kwargs == {
        "start_new_session": True,
        "stdin": subprocess.DEVNULL,
        "stderr": subprocess.DEVNULL,
        "stdout": subprocess.DEVNULL,
    }
    start.side_effect = OSError("PRIVATE")
    with pytest.raises(ConfigError, match=key) as error:
        pool._spawn(key, recovery)
    assert "PRIVATE" not in str(error.value)


def test_single_use_ticket_and_controller_lock_guard_against_duplicates(batch):
    assert pool.recent() == []
    plan = batch.plan("desk")
    approve = plan["approval"]
    args = ("team", str(batch.source), None)
    with pytest.raises(ConfigError, match="Approval"):
        pool.launch(*args, "bad")
    ticket = pool.launch(*args, approve)
    key = ticket["run_id"]
    root = Path(ticket["results"])
    assert pool.recent() == [ticket]
    with pytest.raises(ConfigError, match="already used"):
        pool.launch(*args, approve)
    with (root / "controller.lock").open("a") as held:
        fcntl.flock(held, fcntl.LOCK_EX)
        pool.supervise(key, False)
    assert not (root / "started").exists()
    assert pool.stop(key)["stopping"]
    pool.supervise(key, False)
    with pytest.raises(WriteRefusedError):
        pool.supervise(key, False)
    assert pool.status(key)["state"] == "cancelled"
    assert pool.recover(key) == pool.stop(key)
    batch.spawn.assert_called_once_with(key, False)


@pytest.mark.parametrize("profile, dispatch", [("desk", "local"), ("campus", "slurm")])
def test_direct_driver_runs_the_reviewed_folders_once(batch, monkeypatch, profile, dispatch):
    key, path = batch.launch(profile)
    calls = []

    def run(argv, **kwargs):
        folder = kwargs["cwd"]
        assert argv == [
            sys.executable,
            "-P",
            "-m",
            "chemrefine",
            "run",
            "--compute",
            profile,
            "--",
            "input.yaml",
        ]
        config = yaml.safe_load((folder / "input.yaml").read_bytes())
        assert config["dispatch"] == dispatch and config["max_gpus"] == 0
        assert config["max_cores"] == _TARGETS[profile]["max_cores"]
        calls.append(folder)
        return SimpleNamespace(returncode=0)

    monkeypatch.setattr(subprocess, "run", run)
    monkeypatch.setattr(
        pool, "history", lambda config: {"pending": [], "runs": [{"status": "completed"}]}
    )
    pool.supervise(key, False)
    assert calls == [path / "group-000" / f"{i:06d}" for i in range(2)]
    assert all((job / "driver.log").is_file() for job in calls)
    assert pool.status(key)["groups"][0]["finished"] == 2
    assert pool.status(key)["state"] == "complete"
    pool.supervise(key, True)
    assert len(calls) == 2
    assert not pool.stop(key)["stopping"]


@pytest.mark.parametrize(
    "evidence",
    [
        {"pending": [{"id": "missing"}], "runs": [{"status": "completed"}]},
        {"pending": [], "runs": []},
        {"pending": [], "runs": [{"status": "running"}]},
    ],
)
def test_direct_crash_recovery_observes_but_never_resubmits(batch, monkeypatch, evidence):
    key, path = batch.launch("desk")
    driver = Mock(return_value=SimpleNamespace(returncode=0))
    monkeypatch.setattr(subprocess, "run", driver)
    observed = Mock(return_value=evidence)
    monkeypatch.setattr(pool, "history", observed)
    pool.supervise(key, False)
    assert pool.status(key)["state"] == "recovery_required"
    assert not (path / "group-000/000001/driver.log").exists()
    assert pool.recover(key)["state"] == "recovery_required"
    batch.spawn.assert_called_with(key, True)
    observed.return_value = {"pending": [], "runs": [{"status": "failed"}]}
    pool.supervise(key, True)
    assert pool.status(key)["state"] == "failed"
    driver.assert_called_once()


def test_fresh_controller_rechecks_each_direct_binding_and_stops_on_request(batch, monkeypatch):
    key, _ = batch.launch("desk")

    def finish_one(*args):
        assert pool.stop(key)["state"] == "running"
        return "complete"

    driver = Mock(side_effect=finish_one)
    monkeypatch.setattr(pool, "_run_direct", driver)
    pool.supervise(key, False)
    driver.assert_called_once()
    group = pool.status(key)["groups"][0]
    assert group["state"] == "cancelled" and group["finished"] == 1


@pytest.mark.parametrize("change", ["before", "during", "input"])
def test_staging_or_binding_drift_cannot_launch_the_changed_work(batch, monkeypatch, change):
    key, root = batch.launch("desk")

    def retarget():
        compute.remove("desk")
        compute.add({"name": "desk", "kind": "local", "max_cores": 1})

    def mutate(job, profile):
        if change == "during":
            retarget()
        else:
            (root / "group-000/000001/seed.xyz").write_text("unapproved")
        return "complete"

    driver = Mock(side_effect=mutate)
    monkeypatch.setattr(pool, "_run_direct", driver)
    if change == "before":
        retarget()
    pool.supervise(key, False)
    assert pool.status(key)["state"] == "failed"
    assert driver.call_count == (0 if change == "before" else 1)


def test_repeated_shapes_are_staged_once_and_split_before_remote_launch(batch, monkeypatch):
    stage = Mock(wraps=cloud_plan.transport_stage)
    monkeypatch.setattr(cloud_plan, "transport_stage", stage)
    key, root = batch.launch("one", "two", minutes=1)
    stage.assert_called_once()
    plan = pool._record(root)
    starts = Mock()
    waits = Mock()
    monkeypatch.setattr(remote, "launch", starts)
    monkeypatch.setattr(remote, "wait", waits)
    monkeypatch.setattr(remote, "status", lambda child: {"state": "complete", "results": child})
    pool.supervise(key, False)
    result = pool.status(key)
    assert result["state"] == "complete" and result["sources"] == ["a", "b"]
    assert not list(root.glob("snapshot-*"))
    assert starts.call_count == waits.call_count == 2
    for i, assignment in enumerate(plan["assignments"]):
        folder = root / f"group-{i:03d}"
        assert [p.name for p in folder.iterdir()] == [f"{i:06d}"]
        starts.assert_any_call(assignment["profile"], str(folder), assignment["approval"])
        waits.assert_any_call(assignment["approval"][:20])
        assert result["groups"][i]["results"] == assignment["approval"][:20]


def test_lost_remote_acknowledgement_does_not_duplicate_a_launch(batch, monkeypatch):
    key, _ = batch.launch("vm")
    child = pool.status(key)["groups"][0]["child_id"]

    def interrupted(*args):
        during = pool.status(key)
        assert during["state"] == "running"
        assert during["groups"][0]["state"] == "submitting"
        raise ConfigError("lost")

    launch = Mock(side_effect=interrupted)
    wait = Mock()
    state = Mock(side_effect=ConfigError("missing"))
    monkeypatch.setattr(remote, "launch", launch)
    monkeypatch.setattr(remote, "wait", wait)
    monkeypatch.setattr(remote, "status", state)
    pool.supervise(key, False)
    assert pool.status(key)["state"] == "recovery_required"
    pool.supervise(key, True)
    wait.assert_called_once_with(child)
    assert pool.status(key)["state"] == "recovery_required"
    state.side_effect = None
    for worker, expected in (
        ("unknown", "recovery_required"),
        ("running", "running"),
        ("complete", "complete"),
    ):
        state.return_value = {"state": worker, "results": "retrieved"}
        assert pool.status(key)["state"] == expected
    assert pool.status(key)["groups"][0]["finished"] == 2
    launch.assert_called_once()


def test_cloud_controller_uses_committed_ids_and_status_evidence(batch, monkeypatch):
    key, root = batch.launch("elastic")
    assignment = pool._record(root)["assignments"][0]
    approval = assignment["approval"]
    launched, recovered, observed = Mock(), Mock(), Mock()
    monkeypatch.setattr(cloud_run, "launch", launched)
    monkeypatch.setattr(cloud_run, "recover", recovered)
    monkeypatch.setattr(cloud_run, "status", observed)
    pool.supervise(key, False)
    launched.assert_called_once_with(
        "elastic", str(root / "group-000"), assignment["workers"], approval
    )
    for child, state in (
        ("running", "running"),
        ("transfer_failed", "recovery_required"),
        ("cleanup_required", "recovery_required"),
        ("refused", "failed"),
        ("complete", "complete"),
    ):
        observed.return_value = {"workers": [{"state": child}], "results": "cloud-tree"}
        assert pool.status(key)["state"] == state
    group = pool.status(key)["groups"][0]
    assert group["finished"] == 2 and group["sources"] == ["a", "b"]
    observed.return_value["workers"] = [{"state": "running"}, {"state": "complete"}]
    assert pool.status(key)["groups"][0]["finished"] == 1
    observed.return_value["workers"][0] = {"state": "failed", "collected_state": "failed"}
    assert pool.status(key)["groups"][0]["finished"] == 2
    pool.supervise(key, True)
    recovered.assert_called_once_with(approval[:20])
    launched.assert_called_once()
    observed.assert_called_with(approval[:20])


def test_recovery_before_the_first_submission_cancels_pending_work(batch):
    key, _ = batch.launch("one")
    pool.supervise(key, True)
    assert pool.status(key)["state"] == "cancelled"


def test_conflicting_or_corrupt_state_cannot_be_recovered(batch):
    key, root = batch.launch("desk")
    group = root / "group-000.json"
    original = pool_store.read(group)
    changes: tuple[dict[str, object], ...] = (
        {"child_id": "unrelated"},
        {"state": []},
        {"jobs": 7},
        {"profile": "unexpected"},
    )
    for change in changes:
        pool_store.write(group, {**original, **change})
        with pytest.raises(ConfigError, match="Conflicting"):
            pool.recover(key)
    plan = pool_store.read(root / "run.json")
    pool_store.write(root / "run.json", {**plan, "run_id": "changed"})
    with pytest.raises(ConfigError, match="Invalid pool"):
        pool.supervise(key, True)
    batch.spawn.assert_called_once_with(key, False)


def test_staging_detects_profile_change_before_any_controller_start(batch, monkeypatch):
    review = batch.plan("desk")
    original = cloud_plan.transport_stage

    def stage(*args):
        original(*args)
        compute.remove("desk")
        compute.add({"kind": "local", "name": "desk", "max_cores": 1})

    monkeypatch.setattr(cloud_plan, "transport_stage", stage)
    with pytest.raises(ConfigError, match="resource changed"):
        pool.launch("team", str(batch.source), None, review["approval"])
    batch.spawn.assert_not_called()


def test_unavailable_slurm_cannot_fall_back_to_local(batch, monkeypatch):
    monkeypatch.setattr(slurm, "scheduler_reachable", lambda: False)
    with pytest.raises(ConfigError, match="squeue"):
        batch.plan("campus")
