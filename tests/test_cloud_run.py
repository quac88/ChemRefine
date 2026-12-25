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
        rows=[{"name": worker.name, "workspace": "default", "cluster_hash": _IDENTITY, **overrides}]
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
        {"cluster": f"cr-{path.name}-{i:03d}", "state": "pending", "identity": None}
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
def test_lost_or_failed_launch_still_records_new_identity_then_releases(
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
    assert stored["identity"] == _IDENTITY and stored["state"] == "failed"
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
        "down",
        "status",
    ]
    with pytest.raises(WriteRefusedError):
        run.supervise(worker.path.name, cleanup=False)
    assert sum(argv[1] == "launch" for argv in commands) == 1


@pytest.mark.parametrize(
    ("code", "transfer", "outcome"),
    [
        (0, 0, "failed"),
        (100, 0, "failed"),
        (103, 0, "failed"),
        (101, 0, "failed"),
        (0, 23, "transfer_failed"),
    ],
)
def test_monitor_requires_success_markers_and_collection_even_on_timeout(
    worker, fake, code, transfer, outcome
):
    fake.clock.side_effect = [0, 10_000]
    fake.command.side_effect = [_reply(code), _reply(transfer)]
    assert worker.monitor() == outcome
    assert [args[0] for args in _commands(fake)] == [_SKY, "rsync"]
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
        (0, [], "failed"),
        (0, [0], "failed"),
        (0, [0, 1], "failed"),
        (0, [0, 2], "complete"),
        (1, [0, 2], "failed"),
        (1, [1], "complete"),
    ],
)
def test_monitor_uses_recorded_assignment_when_local_inputs_disappear(
    fake, index, markers, expected
):
    path = run._home() / _start(count=2)["run_id"]
    (path / f"inputs-{index:03d}").rename(path / "moved-inputs")
    for n in markers:
        dest = path / "results" / f"{index:03d}" / f"{n:06d}"
        dest.mkdir(parents=True)
        (dest / "success").touch()
    fake.command.side_effect = [_reply(), _reply()]
    assert run._Worker(path, index, _PROFILE, _SKY).monitor() == expected


@pytest.mark.parametrize("patch", [{"count": 0}, {"count": True}, {"sources": []}, {"sources": {}}])
def test_monitor_cannot_succeed_without_a_valid_assignment(worker, fake, patch):
    path = worker.path / "run.json"
    path.write_text(json.dumps({**json.loads(path.read_text()), **patch}))
    fake.command.side_effect = [_reply(), _reply()]
    assert worker.monitor() == "failed"


def test_prepared_image_required_before_contacting_cloud(fake):
    fake.plan.return_value["image_required"] = True
    with pytest.raises(ConfigError, match="prepared worker image"):
        _start()
    fake.check.assert_not_called()
    fake.spawn.assert_not_called()
