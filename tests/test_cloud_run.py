"""Cloud supervision with temporary journals, simulated provider replies and no live services."""

from __future__ import annotations

import fcntl
import json
import os
import stat
import subprocess
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import Mock

import pytest

from chemrefine import cloud_run as run
from chemrefine.compute import CloudProfile
from chemrefine.errors import ConfigError, WriteRefusedError

_PROFILE = CloudProfile(
    name="team",
    kind="elastic",
    provider="aws",
    region="us-east-1",
    cpus=2,
    memory_gb=8,
    max_workers=3,
    max_minutes=10,
    hourly_usd=1.5,
    budget_usd=20,
)
_SKY = "/mock/sky"
_SOURCE = "~/simulation"
_IDENTITY = "first-cluster-hash"


@pytest.fixture(autouse=True)
def fake(tmp_path, monkeypatch):
    """Hide real paths, commands, credentials and time delays even on refusal paths."""
    monkeypatch.setenv("HOME", str(tmp_path))
    monkeypatch.setenv("XDG_STATE_HOME", str(tmp_path / "state"))
    fake = Mock()
    fake.sky.return_value = _SKY
    fake.env.return_value = {"AWS_PROFILE": "test"}
    fake.which.side_effect = lambda name: f"/mock/{name}"
    fake.command.side_effect = AssertionError("unexpected worker activity")
    fake.clock.return_value = 0
    monkeypatch.setattr(
        run, "time", SimpleNamespace(monotonic=fake.clock, sleep=fake.sleep, time=lambda: 1234)
    )
    monkeypatch.setattr(run.cloud_provider, "sky_executable", fake.sky)
    monkeypatch.setattr(run.cloud_provider, "sky_environment", fake.env)
    monkeypatch.setattr(run.cloud_provider, "check_cloud", fake.check)
    monkeypatch.setattr(run.shutil, "which", fake.which)
    monkeypatch.setattr(run.subprocess, "Popen", fake.spawn)
    monkeypatch.setattr(run.subprocess, "run", fake.command)
    monkeypatch.setattr(run, "get_cloud", Mock(return_value=_PROFILE))
    fake.plan.return_value = {
        "digest": "a" * 64,
        "image_required": False,
        "sources": ["first", "second", "third"],
        "workflows": 3,
        "files": 12,
        "estimated_usd": 1.5,
    }
    monkeypatch.setattr(run.cloud_plan, "plan", fake.plan)

    def stage(profile, source, workers, destination, digest):
        assert digest == fake.plan.return_value["digest"]
        for index in range(3):
            job = destination / f"{index:06d}"
            job.mkdir()
            (job / "input.yaml").write_text("test input")

    fake.stage.side_effect = stage
    monkeypatch.setattr(run.cloud_plan, "stage", fake.stage)
    monkeypatch.setattr(run.cloud_worker, "write_task", fake.write_task)
    return fake


def _start(count=1):
    plan = run.preview("team", _SOURCE, count)
    return run.launch("team", _SOURCE, count, plan["approval"])


@pytest.fixture
def worker():
    path = run._home() / _start()["run_id"]
    return run._Worker(path, 0, _PROFILE, _SKY)


def _reply(code=0, rows=None):
    return subprocess.CompletedProcess(
        [], code, stdout=json.dumps(rows).encode(), stderr=b"PRIVATE"
    )


def _found(worker, **overrides):
    return _reply(
        rows=[
            {
                "name": worker.name,
                "workspace": "default",
                "status": "UP",
                "cluster_hash": _IDENTITY,
                **overrides,
            }
        ]
    )


def _read(worker):
    return run.status(worker.path.name)["workers"][worker.index]


def _commands(fake):
    return [tuple(c.args[0]) for c in fake.command.call_args_list]


def test_review_is_offline_and_approval_changes_with_inputs_source_or_account(tmp_path, fake):
    plan = run.preview("team", _SOURCE, 2)
    assert plan["directory"] == str(tmp_path / "simulation")
    assert plan["profile"] == _PROFILE.model_dump()
    assert plan["approval"] != plan["digest"] and len(plan["approval"]) == 64
    assert plan["approval"] != run.preview("team", _SOURCE, 2)["approval"]
    assert not run._home().exists()
    for invalid in ("invalid", plan["digest"]):
        with pytest.raises(ConfigError, match="approval"):
            run.launch("team", _SOURCE, 2, invalid)
    with pytest.raises(ConfigError, match="approval"):
        run.launch("team", "~/other", 2, plan["approval"])
    fake.plan.return_value["digest"] = "d" * 64
    with pytest.raises(ConfigError, match="approval"):
        run.launch("team", _SOURCE, 2, plan["approval"])
    fake.plan.return_value["digest"] = plan["digest"]
    fake.env.return_value = {"AWS_PROFILE": "other-account"}
    with pytest.raises(ConfigError, match="approval"):
        run.launch("team", _SOURCE, 2, plan["approval"])
    fake.check.assert_not_called()
    fake.command.assert_not_called()
    fake.spawn.assert_not_called()
    assert run.recent() == []


def test_reviewed_batches_are_staged_once_and_detached_without_secrets(fake):
    args = ("team", _SOURCE, 2)
    approval = run.preview(*args)["approval"]
    info = run.launch(*args, approval)
    fake.check.assert_called_once_with(_PROFILE)
    path = run._home() / info["run_id"]
    assert path.name == approval[:20]
    assert stat.S_IMODE(path.stat().st_mode) == 0o700
    assert [
        sorted(p.name for p in d.iterdir() if p.is_dir())
        for d in (path / "inputs-000", path / "inputs-001")
    ] == [["000000", "000002"], ["000001"]]
    assert not list((path / "staged").iterdir())
    assert "approval" not in info and not info["stopping"]
    assert info["workers"] == [
        {
            "cluster": f"cr-{path.name}-{i:03d}",
            "state": "pending",
            "identity": None,
            "submitted_at": None,
            "result_dir": None,
            "collected_state": None,
            "updated_at": 1234,
        }
        for i in range(2)
    ]
    assert fake.write_task.call_count == 2
    argv = fake.spawn.call_args.args[0]
    assert argv[-2:] == [path.name, "launch"] and approval not in repr(argv)
    assert fake.spawn.call_args.kwargs["start_new_session"] is True
    assert fake.spawn.call_args.kwargs["stdin"] == subprocess.DEVNULL
    with pytest.raises(ConfigError, match="already used"):
        run.launch(*args, approval)
    fake.spawn.assert_called_once()
    fake.stage.assert_called_once()
    assert run.recent() == [info]
    cancelled = run.down(path.name)
    assert cancelled["stopping"] and (path / "stop").is_file()
    assert fake.spawn.call_args.args[0][-2:] == [path.name, "down"]


@pytest.mark.parametrize("tool", ["ssh", "rsync"])
def test_missing_transfer_tool_refuses_before_credentials(fake, tool):
    fake.which.side_effect = lambda name: None if name == tool else name
    with pytest.raises(ConfigError, match="rsync"):
        _start()
    fake.check.assert_not_called()
    fake.spawn.assert_not_called()


def test_no_launch_on_provider_or_staging_failure(fake):
    fake.check.side_effect = ConfigError("No access")
    with pytest.raises(ConfigError, match="No access"):
        _start()
    assert not run._home().exists()
    fake.check.side_effect = None
    fake.stage.side_effect = ConfigError("Input changed")
    with pytest.raises(ConfigError, match="Input changed"):
        _start()
    fake.spawn.assert_not_called()
    assert run.recent() == []


def test_spawn_failure_preserves_recoverable_journal(fake):
    fake.spawn.side_effect = OSError("PRIVATE")
    with pytest.raises(ConfigError, match="supervisor") as refusal:
        _start()
    assert "PRIVATE" not in str(refusal.value)
    assert run.recent()[0]["workers"][0]["state"] == "pending"
    fake.command.assert_not_called()


def test_recent_uses_absolute_private_state_and_ignores_incomplete_or_unknown_runs(
    tmp_path, monkeypatch
):
    monkeypatch.setenv("XDG_STATE_HOME", "relative")
    assert run._home() == tmp_path / ".local/state/chemrefine/cloud"
    with pytest.raises(ConfigError, match="Invalid cloud run ID"):
        run.status("../unsafe")
    with pytest.raises(ConfigError, match="Unknown or inaccessible"):
        run.down("f" * 20)
    first, second = _start(), _start()
    root = run._home()
    (root / "irrelevant").mkdir()
    (root / ("0" * 20)).mkdir()
    (root / "other").touch()
    os.utime(root / first["run_id"], (1, 1))
    assert run.recent() == [second, first]
    (root / first["run_id"]).chmod(0o755)
    with pytest.raises(ConfigError, match="private"):
        run.status(first["run_id"])


@pytest.mark.parametrize("raw", ["PRIVATE", "[]", '{"count":true}', '{"count":0}', '{"count":257}'])
def test_invalid_records_do_not_leak_or_trigger_subprocesses(worker, raw, fake):
    (worker.path / "run.json").write_text(raw)
    with pytest.raises(ConfigError) as refusal:
        run.status(worker.path.name)
    assert "PRIVATE" not in str(refusal.value)
    fake.command.assert_not_called()


@pytest.mark.parametrize(
    "bad",
    [
        "nonzero",
        "malformed",
        "ambiguous",
        "missing",
        "wrong-name",
        "wrong-workspace",
        "changed-hash",
        "empty-hash",
        "invalid-hash",
    ],
)
def test_cleanup_fails_closed_on_identity_disagreement(worker, fake, bad):
    worker.identity = _IDENTITY
    worker.save("running")
    responses = {
        "nonzero": _reply(code=1),
        "malformed": _reply(rows={}),
        "ambiguous": _reply(rows=[{}, {}]),
        "missing": _reply(rows=[None]),
        "wrong-name": _found(worker, name="another-cluster"),
        "wrong-workspace": _found(worker, workspace="other"),
        "changed-hash": _found(worker, cluster_hash="second-cluster"),
        "empty-hash": _found(worker, cluster_hash=""),
        "invalid-hash": _found(worker, cluster_hash=5),
    }
    fake.command.side_effect = [responses[bad]]
    run.supervise(worker.path.name, cleanup=True)
    assert _read(worker)["state"] == "cleanup_required"
    assert [argv[1] for argv in _commands(fake)] == ["status"]


@pytest.mark.parametrize(
    ("previous", "expected"),
    [
        ("pending", "cancelled"),
        ("launching", "cleanup_required"),
        ("submitted", "cleanup_required"),
        ("complete", "complete"),
        ("cancelled", "cancelled"),
    ],
)
def test_stale_supervisor_cannot_relaunch_or_delete_by_name_alone(worker, fake, previous, expected):
    worker.save(previous)
    run.supervise(worker.path.name, cleanup=True)
    assert _read(worker)["state"] == expected
    fake.command.assert_not_called()


def test_crash_recovery_uses_saved_identity_and_verifies_disappearance(worker, fake):
    worker.identity = _IDENTITY
    worker.save("running")
    # Simulate the driver dying and 'sky down' reporting success without deleting anything.
    fake.command.side_effect = [_found(worker), _reply(), _found(worker)]
    run.supervise(worker.path.name, cleanup=True)
    assert _read(worker)["state"] == "cleanup_required"
    assert _commands(fake)[1] == (_SKY, "down", "--yes", worker.name)
    fake.command.reset_mock()
    fake.command.side_effect = [_reply(rows=[])]
    run.supervise(worker.path.name, cleanup=True)
    assert _read(worker)["state"] == "cancelled"
    assert [argv[1] for argv in _commands(fake)] == ["status"]


def test_launch_collision_and_stop_request_block_admission(worker, fake):
    fake.command.side_effect = [_found(worker)]
    worker.execute(cleanup=False)
    assert _read(worker)["state"] == "refused"
    commands = _commands(fake)
    assert [argv[1] for argv in commands] == ["status"]
    worker.save("pending")
    run.down(worker.path.name)
    worker.execute(cleanup=False)
    assert _read(worker)["state"] == "cancelled"
    assert _commands(fake) == commands


@pytest.mark.parametrize(
    "launch_response", [_reply(code=1), subprocess.TimeoutExpired("PRIVATE", 1800)]
)
def test_lost_launch_receipt_keeps_the_identified_worker_until_explicit_cleanup(
    worker, fake, launch_response
):
    fake.command.side_effect = [
        _reply(rows=[]),
        launch_response,
        _found(worker),
        _found(worker),
        _reply(),
        _reply(rows=[]),
    ]
    worker.execute(cleanup=False)
    stored = _read(worker)
    assert stored["identity"] == _IDENTITY and stored["state"] == "recovery_required"
    assert [argv[1] for argv in _commands(fake)] == ["status", "launch", "status"]
    run.supervise(worker.path.name, cleanup=True)
    assert _read(worker)["state"] == "cancelled"
    assert [argv[1] for argv in _commands(fake)] == [
        "status",
        "launch",
        "status",
        "status",
        "down",
        "status",
    ]
    assert "PRIVATE" not in str(stored)


def test_unknown_launch_result_requests_cleanup_without_sending_down(worker, fake):
    fake.command.side_effect = [_reply(rows=[]), _reply(), _reply(rows=[])]
    worker.execute(cleanup=False)
    assert _read(worker)["state"] == "cleanup_required"
    assert [argv[1] for argv in _commands(fake)] == ["status", "launch", "status"]


def test_successful_lifecycle_retries_unknown_status_checks_every_job_then_cleans_up(worker, fake):
    commands = []

    def simulate(argv, **options):
        commands.append(argv)
        assert options["cwd"] == worker.path and options["env"] == fake.env.return_value
        assert options["stdin"] == options["stderr"] == subprocess.DEVNULL
        assert options["timeout"] > 0
        if argv[0] == "rsync":
            assert _read(worker)["state"] == "collecting"
            assert "--exclude=*" in argv and "--partial" in argv
            assert argv[-2] == f"{worker.name}:sky_workdir/"
            for job in (worker.path / "inputs-000").iterdir():
                if job.is_dir():
                    dest = Path(argv[-1]) / job.name
                    dest.mkdir()
                    (dest / "status").write_text("0\n")
                    (dest / "success").touch()
            return _reply()
        assert argv[0] == _SKY
        if argv[1] == "status":
            assert options["stdout"] == subprocess.PIPE
            return (
                _reply(rows=[])
                if len(commands) == 1 or commands[-2][1] == "down"
                else _found(worker)
            )
        if argv[1] == "launch":
            assert _read(worker)["state"] == "launching"
            assert "--down" in argv and "--detach-run" in argv
            assert argv[argv.index("--workspace") + 1] == "default"
            assert argv[argv.index("-c") + 1] == worker.name
        elif argv[1] == "logs":
            assert _read(worker)["state"] == "running"
            return _reply(next(codes))
        else:
            assert argv == (_SKY, "down", "--yes", worker.name)
            assert _read(worker)["identity"] == _IDENTITY
        return _reply()

    codes = iter([101, 102, 1, 0])
    (worker.path / "inputs-000" / "worker.sh").touch()
    fake.command.side_effect = simulate
    run.supervise(worker.path.name, cleanup=False)
    assert _read(worker)["state"] == "complete"
    assert fake.sleep.call_count == 3
    assert [argv[1] for argv in commands if argv[0] == _SKY] == [
        "status",
        "launch",
        "status",
        "logs",
        "logs",
        "logs",
        "logs",
        "status",
        "status",
        "down",
        "status",
    ]
    with pytest.raises(WriteRefusedError):
        run.supervise(worker.path.name, cleanup=False)
    assert sum(argv[1] == "launch" for argv in commands) == 1


@pytest.mark.parametrize("code", [0, 100, 103])
@pytest.mark.parametrize("transfer", [0, 23])
def test_monitor_retains_unknown_results_or_failed_transfer(worker, fake, code, transfer):
    worker.identity = _IDENTITY
    fake.command.side_effect = [_reply(code), _found(worker), _reply(transfer)]
    assert worker.monitor() == "transfer_failed"
    assert [args[0] for args in _commands(fake)] == [_SKY, _SKY, "rsync"]
    fake.sleep.assert_not_called()


def test_monitor_never_collects_or_releases_an_unconfirmed_job_on_timeout(worker, fake):
    fake.clock.side_effect = [0, 10_000]
    fake.command.side_effect = [_reply(101)]
    assert worker.monitor() == "recovery_required"
    fake.command.assert_called_once()
    fake.sleep.assert_not_called()


def test_monitor_honors_stop_request(worker, fake):
    (worker.path / "stop").touch()
    assert worker.monitor() == "cancelled"
    fake.command.assert_not_called()


def test_controller_lock_prevents_concurrent_launch_or_cleanup(worker, fake):
    with (worker.path / "controller.lock").open("a") as held:
        fcntl.flock(held, fcntl.LOCK_EX)
        run.supervise(worker.path.name, cleanup=False)
        run.supervise(worker.path.name, cleanup=True)
    fake.sky.assert_not_called()
    fake.command.assert_not_called()
    assert _read(worker)["state"] == "pending"


def test_sky_startup_failure_distinguishes_pending_live_and_completed_workers(fake):
    info = _start(count=3)
    path = run._home() / info["run_id"]
    run._Worker(path, 1, _PROFILE, _SKY, _IDENTITY).save("running")
    run._Worker(path, 2, _PROFILE, _SKY).save("complete")
    fake.sky.side_effect = ConfigError("PRIVATE")
    run.supervise(path.name, cleanup=False)
    snapshot = run.status(path.name)
    assert [w["state"] for w in snapshot["workers"]] == ["failed", "cleanup_required", "complete"]
    assert snapshot["workers"][1]["identity"] == _IDENTITY
    assert "PRIVATE" not in str(snapshot)
    fake.command.assert_not_called()


@pytest.mark.parametrize(
    ("index", "markers", "expected"),
    [
        (0, [], "transfer_failed"),
        (0, [0], "transfer_failed"),
        (0, [0, 1], "transfer_failed"),
        (0, [0, 2], "complete"),
        (1, [0, 2], "transfer_failed"),
        (1, [1], "complete"),
    ],
)
def test_monitor_uses_recorded_assignment_when_local_inputs_disappear(
    fake, index, markers, expected
):
    path = run._home() / _start(count=2)["run_id"]
    (path / f"inputs-{index:03d}").rename(path / "moved-inputs")
    worker = run._Worker(path, index, _PROFILE, _SKY, _IDENTITY)

    def simulate(argv, **options):
        if argv[0] == "rsync":
            assert [a for a in argv if a.startswith("--include")] == [
                f"--include=/{n:06d}/***" for n in range(index, 3, 2)
            ]
            for n in markers:
                dest = Path(argv[-1]) / f"{n:06d}"
                dest.mkdir()
                (dest / "status").write_text("0\n")
                (dest / "success").touch()
        return _found(worker)

    fake.command.side_effect = simulate
    assert worker.monitor() == expected


@pytest.mark.parametrize("patch", [{"count": 0}, {"count": True}, {"sources": []}, {"sources": {}}])
def test_monitor_cannot_succeed_without_a_valid_assignment(worker, fake, patch):
    path = worker.path / "run.json"
    path.write_text(json.dumps({**json.loads(path.read_text()), **patch}))
    worker.identity = _IDENTITY
    fake.command.side_effect = [_reply(), _found(worker)]
    assert worker.monitor() == "transfer_failed"


def test_prepared_image_required_before_contacting_cloud(fake):
    fake.plan.return_value["image_required"] = True
    with pytest.raises(ConfigError, match="prepared worker image"):
        _start()
    fake.check.assert_not_called()
    fake.spawn.assert_not_called()


def _store_results(root, *, code=0):
    """Simulate a transfer of one complete status per assigned job."""
    for n in range(3):
        folder = root / f"{n:06d}"
        folder.mkdir()
        (folder / "status").write_text(f"{code}\n")
        if code == 0:
            (folder / "success").touch()


def test_failed_transfer_keeps_worker_and_retry_publishes_to_fresh_location(worker, fake):
    root = worker.path / "results"
    old = root / "000"
    old.mkdir(parents=True)
    (old / "prior-data").write_text("preserve")
    active = True
    attempts = []

    def simulate(argv, **options):
        nonlocal active
        if argv[0] == "rsync":
            stage = Path(argv[-1])
            attempts.append(stage)
            assert stage.parent == root and stage.name.startswith(".transfer-000-")
            assert stat.S_IMODE(stage.stat().st_mode) == 0o700
            if len(attempts) == 1:
                (stage / "partial").write_text("partial")
                return _reply(23)
            _store_results(stage)
            return _reply()
        assert argv[0] == _SKY
        if argv[1] == "status":
            return _found(worker) if active else _reply(rows=[])
        if argv[1] == "down":
            # Publication and its outcome are durable before any deletion attempt.
            assert _read(worker)["state"] == "collected"
            active = False
            return _reply()
        assert argv[1] == "logs"
        return _reply()

    worker.identity = _IDENTITY
    worker.submitted_at = 900
    worker.save("running")
    fake.command.side_effect = simulate
    run_id = worker.path.name
    fake.spawn.reset_mock()
    fake.check.reset_mock()
    assert run.recover(run_id)["workers"][0]["state"] == "running"
    assert fake.spawn.call_args.args[0][-2:] == [run_id, "recover"]
    run.supervise(run_id, cleanup=False, recovery=True)
    first = _read(worker)
    assert active and first["state"] == "transfer_failed"
    assert first["submitted_at"] == 900 and first["updated_at"] == 1234
    assert first["result_dir"] is None
    assert (attempts[0] / "partial").read_text() == "partial"
    assert not (worker.path / "started").exists()
    run.supervise(run_id, cleanup=False, recovery=True)
    final = _read(worker)
    assert not active and final["state"] == "complete"
    assert len(attempts) == 2 and attempts[0] != attempts[1]
    assert final["result_dir"].startswith("000-")
    assert (root / final["result_dir"] / "000000" / "success").is_file()
    assert (old / "prior-data").read_text() == "preserve"
    assert (attempts[0] / "partial").is_file()
    assert run.recover(run_id) == run.down(run_id) == run.status(run_id)
    assert not (worker.path / "stop").exists()
    fake.spawn.assert_called_once()
    fake.check.assert_not_called()


def test_interrupted_controller_after_verified_collection_only_retries_cleanup(worker, fake):
    worker.identity = _IDENTITY
    worker.collected_state = "complete"
    worker.result_dir = "000"
    worker.save("collected")
    root = worker.path / "results" / "000"
    root.mkdir(parents=True, mode=0o700)
    _store_results(root)
    fake.command.side_effect = [_found(worker), _reply(), _found(worker)]
    run.supervise(worker.path.name, cleanup=False, recovery=True)
    assert _read(worker)["state"] == "cleanup_required"
    assert _read(worker)["collected_state"] == "complete"
    fake.command.side_effect = [_reply(rows=[])]
    run.supervise(worker.path.name, cleanup=False, recovery=True)
    assert _read(worker)["state"] == "complete"
    assert [argv[1] for argv in _commands(fake)] == ["status", "down", "status", "status"]


@pytest.mark.parametrize("damage", ["path", "root-link", "bad-status", "bad-outcome"])
def test_unverifiable_published_results_never_authorize_deletion(worker, fake, damage):
    worker.identity = _IDENTITY
    worker.collected_state = "invalid" if damage == "bad-outcome" else "complete"
    worker.result_dir = "../other" if damage == "path" else "000"
    worker.save("collected")
    root = worker.path / "results"
    if damage == "root-link":
        root.symlink_to(worker.path)
    elif damage == "bad-status":
        (root / "000").mkdir(parents=True, mode=0o700)
        _store_results(root / "000", code=1)
    run.supervise(worker.path.name, cleanup=False, recovery=True)
    assert _read(worker)["state"] == "recovery_required"
    fake.command.assert_not_called()


@pytest.mark.parametrize("state", ["submitted", "running", "collecting", "transfer_failed"])
@pytest.mark.parametrize(
    "failure", ["changed", "missing", "stopped", "unknown", "late", "logs", "no-id"]
)
def test_reconnect_never_guesses_identity_or_restarts_or_resets_deadline(
    worker, fake, state, failure
):
    worker.identity = None if failure == "no-id" else _IDENTITY
    worker.submitted_at = 1
    worker.save(state)
    replies = {
        "changed": [_found(worker, cluster_hash="other")],
        "missing": [_reply(rows=[])],
        "stopped": [_found(worker, status="STOPPED")],
        "unknown": [_found(worker), _reply(102)],
        "late": [_found(worker), _reply(101)],
        "logs": [_found(worker), subprocess.TimeoutExpired("logs", 30)],
        "no-id": [],
    }
    fake.command.side_effect = replies[failure]
    run.supervise(worker.path.name, cleanup=False, recovery=True)
    expected = "cleanup_required" if failure == "no-id" else "recovery_required"
    assert _read(worker)["state"] == expected
    assert all(argv[1] in ("status", "logs") for argv in _commands(fake))
    fake.sleep.assert_not_called()


def test_recovery_cancels_unsubmitted_workers_and_never_assumes_an_approval(worker, fake):
    run.supervise(worker.path.name, cleanup=False, recovery=True)
    assert _read(worker)["state"] == "cancelled"
    assert not (worker.path / "started").exists()
    fake.command.assert_not_called()


def test_lost_connection_while_collecting_and_explicit_down(worker, fake):
    worker.identity = _IDENTITY
    worker.save("collecting")
    fake.command.side_effect = [_found(worker), _reply(0), _reply(rows=[])]
    run.supervise(worker.path.name, cleanup=False, recovery=True)
    assert _read(worker)["state"] == "recovery_required"
    run.down(worker.path.name)
    with pytest.raises(ConfigError, match="stopping"):
        run.recover(worker.path.name)
    fake.command.side_effect = [_found(worker), _reply(), _reply(rows=[])]
    run.supervise(worker.path.name, cleanup=True)
    assert _read(worker)["state"] == "cancelled"
    assert _commands(fake)[-2] == (_SKY, "down", "--yes", worker.name)


@pytest.mark.parametrize(
    "patch",
    [
        {"cluster": "other"},
        {"state": "unknown"},
        {"state": None},
        {"identity": _IDENTITY},
        {"state": "running", "identity": 123},
    ],
)
def test_journal_conflicts_block_before_spawning_or_contacting_provider(worker, fake, patch):
    record = _read(worker)
    run._state(worker.path, 0).write_text(json.dumps({**record, **patch}))
    fake.spawn.reset_mock()
    for action in (run.recover, run.down):
        with pytest.raises(ConfigError, match="Conflicting"):
            action(worker.path.name)
    fake.spawn.assert_not_called()
    fake.command.assert_not_called()


@pytest.mark.parametrize(
    "failure", ["directory", "status", "exit-code", "success", "timeout", "source"]
)
def test_unsafe_or_partial_download_never_replaces_local_evidence(worker, fake, failure):
    worker.identity = _IDENTITY
    worker.save("submitted")
    root = worker.path / "results"
    if failure == "source":
        root.symlink_to(worker.path)

    def simulate(argv, **options):
        if argv[0] == "rsync":
            if failure == "timeout":
                raise subprocess.TimeoutExpired("rsync", 480)
            target = Path(argv[-1]) / "000000"
            if failure == "directory":
                target.symlink_to(worker.path)
            else:
                target.mkdir()
                code = {"status": "12345", "exit-code": "999\n"}.get(failure, "0\n")
                (target / "status").write_text(code)
                (target / "success").write_text("bad")
            return _reply()
        assert argv[1] in ("status", "logs")
        return _found(worker)

    fake.command.side_effect = simulate
    run.supervise(worker.path.name, cleanup=False, recovery=True)
    assert _read(worker)["state"] == "transfer_failed"
    assert not (root / "000").exists()


def test_explicit_stop_arriving_while_waiting_for_admission(worker, fake, monkeypatch):
    class Stopped:
        def __enter__(self):
            (worker.path / "stop").touch()

        def __exit__(self, *args):
            pass

    monkeypatch.setattr(run, "_LAUNCHES", Stopped())
    worker.execute(cleanup=False)
    assert _read(worker)["state"] == "cancelled"
    fake.command.assert_not_called()


def test_explicit_stop_arriving_during_transfer_failure(worker, fake):
    worker.identity = _IDENTITY
    worker.save("running")

    def request_stop(argv, **options):
        if argv[1] == "logs":
            (worker.path / "stop").touch()
            raise OSError
        if argv[1] == "down":
            return _reply()
        return _found(worker) if fake.command.call_count < 5 else _reply(rows=[])

    fake.command.side_effect = request_stop
    worker.execute(cleanup=False, recovery=True)
    assert _read(worker)["state"] == "cancelled"


def test_unreadable_submission_timestamp_never_permits_replaying_work(worker, fake):
    worker.identity = _IDENTITY
    worker.save("running")
    record = worker.path / "run.json"
    record.write_text(json.dumps({**json.loads(record.read_text()), "created": "PRIVATE"}))
    fake.command.side_effect = [_found(worker)]
    worker.execute(cleanup=False, recovery=True)
    assert _read(worker)["state"] == "recovery_required"
    assert [a[1] for a in _commands(fake)] == ["status"]


def test_initial_transfer_failure_retains_remote_work_until_explicit_down(worker, fake):
    fake.command.side_effect = [
        _reply(rows=[]),
        _reply(),
        _found(worker),
        _reply(0),
        _found(worker),
        _reply(23),
    ]
    run.supervise(worker.path.name, cleanup=False)
    current = _read(worker)
    assert current["state"] == "transfer_failed"
    assert current["identity"] == _IDENTITY and current["collected_state"] is None
    assert current["submitted_at"] == current["updated_at"] == 1234
    commands = _commands(fake)
    launch = commands[1]
    assert launch[1] == "launch" and "--down" in launch and launch[launch.index("-i") + 1] == "10"
    assert all(argv[1] != "down" for argv in commands)
    assert run.down(worker.path.name)["stopping"]
    fake.command.side_effect = [_found(worker), _reply(), _reply(rows=[])]
    run.supervise(worker.path.name, cleanup=True)
    assert _read(worker)["state"] == "cancelled"
    assert _commands(fake)[-2] == (_SKY, "down", "--yes", worker.name)


@pytest.mark.parametrize(("job_status", "wrapper_code"), [(1, 100), (1, 0), (0, 103)])
def test_collected_failures_are_published_without_reporting_success(
    worker, fake, job_status, wrapper_code
):
    worker.identity = _IDENTITY
    worker.save("transfer_failed")
    replies = iter(
        [
            _found(worker),
            _reply(wrapper_code),
            _found(worker),
            _found(worker),
            _reply(),
            _reply(rows=[]),
        ]
    )

    def simulate(argv, **options):
        if argv[0] == "rsync":
            _store_results(Path(argv[-1]), code=job_status)
            return _reply()
        return next(replies)

    fake.command.side_effect = simulate
    run.supervise(worker.path.name, cleanup=False, recovery=True)
    current = _read(worker)
    assert current["state"] == current["collected_state"] == "failed"
    assert (worker.path / "results" / current["result_dir"] / "000000" / "status").is_file()
    assert _commands(fake)[-2] == (_SKY, "down", "--yes", worker.name)
