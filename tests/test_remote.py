"""Exercise the complete SSH protocol with an in-process transport and fake engine jobs."""

from __future__ import annotations

import io
import json
import os
import runpy
import subprocess
import sys
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import Mock

import pytest
import yaml
from typer.testing import CliRunner

from chemrefine import compute, remote, remote_commands, remote_worker
from chemrefine import remote_wire as wire
from chemrefine.errors import ConfigError, WriteRefusedError


@pytest.fixture
def source(tmp_path, monkeypatch):
    """Keep private profile and run state under the fixture, disable all live calls."""
    monkeypatch.setenv("HOME", str(tmp_path))
    monkeypatch.setenv("XDG_CONFIG_HOME", str(tmp_path / "config"))
    monkeypatch.setenv("XDG_STATE_HOME", str(tmp_path / "state"))
    monkeypatch.setattr(subprocess, "run", Mock(side_effect=AssertionError("external call")))
    monkeypatch.setattr(subprocess, "Popen", Mock(side_effect=AssertionError("external call")))
    compute.add(
        {"kind": "ssh", "name": "lab", "host": "PRIVATE-host", "max_cores": 2, "max_gpus": 0}
    )
    for name in ("a", "b"):
        folder = tmp_path / "source" / name
        folder.mkdir(parents=True)
        (folder / "input.yaml").write_text(
            "input: seed.xyz\nmax_cores: 8\nsteps: [{step: 1, engine: fake}]\n"
        )
        (folder / "seed.xyz").write_text("1\nHydrogen\nH 0 0 0\n")
    return str(tmp_path / "source")


def _serve(request, response, *, main=False):
    previous = os.umask(0o077)
    try:
        with pytest.MonkeyPatch.context() as patch:
            patch.setattr(sys, "stdin", SimpleNamespace(buffer=request))
            patch.setattr(sys, "stdout", SimpleNamespace(buffer=response))
            if main:
                runpy.run_path(remote_worker.__file__, run_name="__main__")
            else:
                remote_worker.serve()
    finally:
        os.umask(previous)


@pytest.fixture
def link(source, monkeypatch):
    """Run the real endpoint over files. Hold the inherited lock instead of spawning."""
    started = []
    messages = []
    locks = []

    def spawn(argv, **kwargs):
        assert argv[:3] == [sys.executable, "-I", "-c"]
        assert kwargs["start_new_session"]
        assert kwargs["stdin"] == kwargs["stdout"] == kwargs["stderr"] == subprocess.DEVNULL
        started.append(kwargs["cwd"])
        locks.append(os.dup(kwargs["pass_fds"][0]))

    def transport(host, request, response):
        assert host == "PRIVATE-host"
        messages.append(wire.read(request, wire.Request))
        request.seek(0)
        _serve(request, response, main=not started)

    def finish(codes=(0, 0), evidence=None):
        remaining = iter(codes)

        def run(argv, **kwargs):
            assert argv == [
                sys.executable,
                "-I",
                "-m",
                "chemrefine",
                "run",
                "input.yaml",
                "--compute",
                "here",
            ]
            job = kwargs["cwd"]
            staged = yaml.safe_load((job / "input.yaml").read_text())
            assert (staged["dispatch"], staged["max_cores"], staged["max_gpus"]) == ("local", 2, 0)
            out = job / "outputs"
            out.mkdir()
            (out / "result.bin").write_bytes(bytes(range(256)))
            kwargs["stdout"].write(b"calculation\n")
            return SimpleNamespace(returncode=next(remaining))

        with pytest.MonkeyPatch.context() as patch:
            patch.chdir(started[-1])
            patch.setattr(subprocess, "run", run)
            reports = [
                {"pending": [], "runs": [{"status": "failed" if code else "completed"}]}
                for code in codes
            ]
            patch.setattr(remote_worker, "history", Mock(side_effect=evidence or reports))
            remote_worker.supervise()
        os.close(locks.pop())

    monkeypatch.setattr(subprocess, "Popen", spawn)
    monkeypatch.setattr(remote, "_ssh", transport)
    yield SimpleNamespace(
        started=started, messages=messages, locks=locks, finish=finish, send=transport
    )
    for lock in locks:
        os.close(lock)


def _launch(source):
    return remote.launch("lab", source, remote.preview("lab", source)["approval"])


@pytest.mark.parametrize("codes", [(0, 0), (3, 0)])
def test_batch_is_detached_recoverable_and_collected_once(source, link, codes):
    assert remote.recent() == []
    plan = remote.preview("lab", source)
    assert plan["sources"] == ["a", "b"]
    assert plan["files"] == ["a/input.yaml", "a/seed.xyz", "b/input.yaml", "b/seed.xyz"]
    assert plan["bytes"] > 0 and "PRIVATE" not in json.dumps(plan)
    assert not link.messages
    result = remote.launch("lab", source, plan["approval"])
    key = result["run_id"]
    assert key == plan["approval"][:20] and result["state"] == "running"
    assert remote.recent() == [remote.status(key)] == [result]
    assert len(link.messages) == 1
    assert remote.wait(key, timeout=0)["state"] == "running"
    assert not Path(result["results"]).exists()
    with pytest.raises(ConfigError, match="already claimed"):
        remote.launch("lab", source, plan["approval"])
    with pytest.raises(ConfigError, match="already claimed"):
        _serve(io.BytesIO(wire.line(link.messages[0])), io.BytesIO())
    link.finish(codes)
    final = remote.wait(key)
    assert final["state"] == ("failed" if any(codes) else "complete")
    root = Path(final["results"])
    assert wire.pack(root) == final["result_sha256"]
    for i, code in enumerate(codes):
        job = root / f"{i:06d}"
        assert (job / "status").read_text() == f"{code}\n"
        assert (job / "success").exists() == (code == 0)
        assert (job / "outputs/result.bin").read_bytes() == bytes(range(256))
    assert "PRIVATE" not in json.dumps(final)
    assert remote.recover(key) == final
    assert len(link.messages) == 3 and len(link.started) == 1
    assert all(msg.start is None for msg in link.messages[1:])
    assert not (Path(source) / "a/outputs").exists()


def test_lost_start_response_recovers_identity_without_launching_twice(source, link, monkeypatch):
    def lost(*args):
        link.send(*args)
        raise subprocess.TimeoutExpired("PRIVATE", 1)

    monkeypatch.setattr(remote, "_ssh", lost)
    result = _launch(source)
    assert result["state"] == "unknown"
    monkeypatch.setattr(remote, "_ssh", link.send)
    monkeypatch.setattr(remote.time, "sleep", lambda delay: link.finish())
    assert remote.wait(result["run_id"])["state"] == "complete"
    assert len(link.started) == 1
    assert [m.start is not None for m in link.messages] == [True, False, False]


def test_interrupted_supervisor_cannot_be_assumed_successful(source, link):
    key = _launch(source)["run_id"]
    os.close(link.locks.pop())
    assert remote.recover(key)["state"] == "unknown"
    assert len(link.started) == 1


def test_retargeting_and_modified_inputs_refuse_before_sending(source, link):
    with pytest.raises(ConfigError, match="saved SSH"):
        remote.preview("here", source)
    plan = remote.preview("lab", source)
    (Path(source) / "b/seed.xyz").write_text("1\nChanged\nH 1 0 0\n")
    with pytest.raises(ConfigError, match="approval"):
        remote.launch("lab", source, plan["approval"])
    assert not link.messages
    key = _launch(source)["run_id"]
    compute.remove("lab")
    compute.add({"kind": "cloud", "name": "lab", "host": "new-vm", "max_cores": 2})
    with pytest.raises(ConfigError, match="original SSH profile"):
        remote.recover(key)
    assert len(link.messages) == 1


def test_reject_source_changes_during_upload(source, link, monkeypatch):
    real = wire.pack

    def swap(path, stream=None):
        if stream is not None:
            (path / "000000/input.yaml").write_text("changed")
        return real(path, stream)

    monkeypatch.setattr(wire, "pack", swap)
    assert _launch(source)["state"] == "unknown"
    assert not link.messages


def test_corrupt_and_incomplete_transfers_never_publish_or_replace_results(
    source, link, monkeypatch
):
    result = _launch(source)
    key = result["run_id"]
    root = Path(result["results"])
    link.finish()
    receipt = wire.load(link.started[0] / "finished.json", wire.Receipt)
    for change, state in (
        ({"ticket": receipt.ticket.model_copy(update={"nonce": "0" * 64})}, "unknown"),
        ({"state": "running"}, "unknown"),
        ({"checksum": None}, "transfer_failed"),
        ({"checksum": "0" * 64}, "transfer_failed"),
        ({"state": "failed"}, "transfer_failed"),
    ):
        wire.save(link.started[0] / "finished.json", receipt.model_copy(update=change))
        assert remote.recover(key)["state"] == state
        assert not root.exists()
    wire.save(link.started[0] / "finished.json", receipt)
    outside = link.started[0] / "work"
    (outside / "000000/success").unlink()
    wire.save(
        link.started[0] / "finished.json",
        receipt.model_copy(update={"checksum": wire.pack(outside)}),
    )
    assert remote.recover(key)["state"] == "transfer_failed"
    (outside / "000000/success").touch()
    wire.save(link.started[0] / "finished.json", receipt)
    root.mkdir()
    (root / "keep").write_text("do not touch")
    assert remote.recover(key)["state"] == "transfer_failed"
    assert (root / "keep").read_text() == "do not touch"
    root.rename(root.with_name("other"))
    assert remote.recover(key)["state"] == "complete"
    # An interruption between the rename and receipt update can safely be replayed.
    local = root.parent / "run.json"
    data = json.loads(local.read_bytes())
    data["state"] = "running"
    local.write_text(json.dumps(data))
    assert remote.recover(key)["state"] == "complete"
    assert len(link.started) == 1


def test_bad_control_records_and_endpoint_requests_are_refused(source, link):
    key = _launch(source)["run_id"]
    local = wire.directory("client", key) / "run.json"
    data = json.loads(local.read_bytes())
    data["sources"] = []
    local.write_text(json.dumps(data))
    with pytest.raises(ConfigError, match="Inconsistent"):
        remote.status(key)
    local.chmod(0o644)
    with pytest.raises(ConfigError, match="Invalid"):
        remote.status(key)
    local.parent.chmod(0o755)
    with pytest.raises(ConfigError, match="private"):
        remote.status(key)
    for invalid in ("../other", "f" * 20):
        with pytest.raises(ConfigError):
            remote.status(invalid)
    for issue in ({"version": "mismatch"}, {"run_id": "0" * 20}):
        request = link.messages[0].model_copy(update=issue)
        with pytest.raises(ConfigError):
            _serve(io.BytesIO(wire.line(request)), io.BytesIO())
    with pytest.raises(ConfigError):
        remote.wait(key, timeout=-1)


def test_ssh_is_strict_noninteractive_and_transmits_no_ambient_secrets(source, monkeypatch):
    monkeypatch.setenv("MY_API_KEY", "PRIVATE")
    monkeypatch.setattr(remote.shutil, "which", lambda _: None)
    with pytest.raises(ConfigError, match="OpenSSH"):
        remote._ssh("lab", io.BytesIO(), io.BytesIO())
    monkeypatch.setattr(remote.shutil, "which", lambda _: "/usr/bin/ssh")
    command = Mock(return_value=SimpleNamespace(returncode=0))
    monkeypatch.setattr(subprocess, "run", command)
    remote._ssh("lab", io.BytesIO(), io.BytesIO())
    argv = command.call_args.args[0]
    assert argv[-3:-1] == ["--", "lab"]
    assert argv[-1].endswith('exec "$python" -I -B -m chemrefine.remote_worker')
    assert ".local/share/chemrefine/workers/" in argv[-1] and "python=python3" in argv[-1]
    for option in (
        "BatchMode=yes",
        "StrictHostKeyChecking=yes",
        "ForwardAgent=no",
        "ControlPath=none",
    ):
        assert f"-o{option}" in argv
    assert "PRIVATE" not in str(command.call_args)
    assert command.call_args.kwargs["stderr"] == subprocess.DEVNULL
    command.return_value.returncode = 255
    with pytest.raises(ConfigError, match="SSH connection"):
        remote._ssh("lab", io.BytesIO(), io.BytesIO())


def test_cli_plan_launch_wait_status_and_recover(source, link):
    runner = CliRunner()

    def invoke(*args):
        res = runner.invoke(remote_commands.app, list(args))
        assert res.exit_code == 0, res.output
        return json.loads(res.stdout)

    plan = invoke("plan", source, "--profile", "lab")
    key = invoke("launch", source, "--profile", "lab", "--approve", plan["approval"])["run_id"]
    assert invoke("status")["runs"] == [invoke("status", key)]
    assert invoke("recover", key)["state"] == "running"
    link.finish()
    assert invoke("wait", key, "--timeout", "3")["state"] == "complete"


def test_changed_or_deleted_local_copy_never_triggers_resubmission(source, link):
    key = _launch(source)["run_id"]
    link.finish()
    result = remote.recover(key)
    root = Path(result["results"])
    (root / "annotation").write_text("keep this")
    with pytest.raises(ConfigError, match="Move the results"):
        remote.recover(key)
    root.rename(root.with_name("edited"))
    assert remote.recover(key) == result
    assert len(link.started) == 1


def test_worker_refuses_changed_or_replayed_staging(source, link):
    _launch(source)
    (link.started[0] / "work/000000/input.yaml").write_text("changed")
    with pytest.raises(ConfigError, match="changed before startup"):
        link.finish()
    with pytest.raises(WriteRefusedError):
        link.finish()


@pytest.mark.parametrize(
    "evidence",
    [
        {"pending": [{"job_id": "pending"}], "runs": [{"status": "completed"}]},
        {"pending": [], "runs": []},
        {"pending": [], "runs": [{"status": "interrupted"}]},
    ],
)
def test_uncertain_driver_journal_stops_further_assignments(source, link, evidence):
    key = _launch(source)["run_id"]
    link.finish(evidence=[evidence])
    assert remote.recover(key)["state"] == "unknown"
    assert not (link.started[0] / "work/000001/run.log").exists()


def test_environment_switch_invalidates_approval_but_not_saved_recovery(source, monkeypatch):
    from chemrefine import worker_registry

    target = compute.get_target("lab")
    env = worker_registry.Runtime(wheel="a" * 64, extra="core")
    first = remote.preview("lab", source)
    worker_registry.remember(target, env)
    assert env.key in remote._worker(env) and "python=python3" not in remote._worker(env)
    with pytest.raises(ConfigError, match="approval"):
        remote.launch("lab", source, first["approval"])
    calls = []

    def reply(host, request, response, worker):
        batch = wire.read(request, wire.Request)
        calls.append((batch, worker))
        receipt = wire.Receipt(ticket=calls[0][0].start, state="running")
        response.write(wire.line(receipt))

    monkeypatch.setattr(remote, "_ssh", reply)
    plan = remote.preview("lab", source)
    row = remote.launch("lab", source, plan["approval"])
    worker_registry.remember(target, worker_registry.Runtime(wheel="b" * 64))
    monkeypatch.setattr(remote, "__version__", "2.1.0")
    remote.recover(row["run_id"])
    assert len(calls) == 2
    assert calls[1][1] == env and calls[1][0].start is None
    assert calls[1][0].version == env.version and calls[1][0].protocol == "chemrefine.remote/1"
