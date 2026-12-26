"""Remote Slurm protocol with real staged files and a simulated login node and scheduler."""

from __future__ import annotations

import io
import json
import os
import runpy
import shlex
import subprocess
import sys
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import Mock

import pytest
import yaml
from typer.testing import CliRunner

from chemrefine import __version__, cli, cluster, cluster_worker, compute, remote, remote_worker
from chemrefine import remote_wire as wire
from chemrefine.errors import ConfigError
from chemrefine.gui.app import create_app

DEFAULTS = {
    "name": "Ganymede",
    "partition": "cpu-preempt",
    "cpus": 4,
    "gpus": 0,
    "memory_gb": 8,
    "minutes": 15,
}
PROFILE = {"name": "Ganymede", "kind": "cluster", "host": "g2", "max_cores": 8, "max_gpus": 2}


@pytest.fixture
def folder(tmp_path, monkeypatch):
    """A local-only source tree and a private client and login storage root."""
    for key in ("HOME", "USERPROFILE"):
        monkeypatch.setenv(key, str(tmp_path))
    for area in ("CONFIG", "DATA", "STATE"):
        monkeypatch.setenv(f"XDG_{area}_HOME", str(tmp_path / area))
    compute.add(PROFILE)
    path = tmp_path / "water study"
    path.mkdir()
    (path / "input.yaml").write_text("input: seed.xyz\nsteps: [{step: 1, engine: fake}]\n")
    (path / "seed.xyz").write_text("1\nHydrogen\nH 0 0 0\n")
    return str(path)


def _submit(folder, **kwargs):
    allocation = cluster.Allocation.model_validate({**DEFAULTS, **kwargs})
    review = cluster.plan(allocation, folder)
    return cluster.launch(allocation, folder, review["approval"])


def _serve(source, response):
    """Switch the streams for the actual fixed login endpoint in this process."""
    old = os.umask(0o077)
    try:
        with pytest.MonkeyPatch.context() as patch:
            patch.setattr(sys, "argv", ["worker"])
            patch.setattr(sys, "stdin", SimpleNamespace(buffer=source))
            patch.setattr(sys, "stdout", SimpleNamespace(buffer=response))
            patch.delenv("CHEMREFINE_PYTHON", raising=False)
            runpy.run_path(cluster_worker.__file__, run_name="__main__")
    finally:
        os.umask(old)


@pytest.fixture
def link(folder, monkeypatch):
    """Hold all external calls, using real client and worker serialization."""
    state = SimpleNamespace(
        calls=[], sent=[], id="1389", queue="PENDING", accounting="", fail=False
    )

    def run(argv, **kw):
        state.calls.append(argv)
        assert kw["stderr"] == subprocess.DEVNULL
        assert "SBATCH_EXTRA" not in kw["env"]
        if argv[0] == "sbatch":
            state.root = kw["cwd"]
            state.name = next(arg.split("=", 1)[1] for arg in argv if arg.startswith("--job-name="))
            state.script = kw["input"].decode()
            result = state.id + ";local"
        elif argv[0] == "squeue":
            assert "--me" in argv and f"--name={state.name}" in argv
            result = f"{state.id}|{state.name}|{state.queue}" if state.queue else ""
        elif argv[0] == "sacct":
            assert f"--jobs={state.id}" in argv
            result = f"189|wrong|FAILED\n{state.id}|{state.name}|{state.accounting}"
        elif argv[0] == "scancel":
            assert argv == ["scancel", "--me", f"--name={state.name}", state.id]
            result = ""
        else:
            raise AssertionError(f"Unexpected subprocess {argv}")
        return subprocess.CompletedProcess(argv, int(state.fail), stdout=result.encode())

    def send(host, command, source, response, *, timeout):
        assert (
            host == "g2"
            and timeout == 1800
            and command.endswith(" -I -B -m chemrefine.cluster_worker")
        )
        request = wire.read(source, cluster.Request)
        state.sent.append(request)
        source.seek(0)
        _serve(source, response)

    def allocate(exitcode=0, **changes):
        def calculate(argv, **kw):
            assert argv[-5:] == ["chemrefine", "run", "input.yaml", "--compute", "here"]
            target = kw["cwd"]
            (target / "results.dat").write_bytes(b"job snapshot")
            return subprocess.CompletedProcess(argv, exitcode)

        previous = os.umask(0o077)
        try:
            with pytest.MonkeyPatch.context() as patch:
                patch.chdir(state.root)
                patch.setattr(sys, "argv", ["worker", "allocated"])
                patch.delenv("CHEMREFINE_PYTHON", raising=False)
                patch.setattr(subprocess, "run", calculate)
                patch.setattr(
                    remote_worker,
                    "history",
                    Mock(
                        return_value={
                            "pending": [],
                            "runs": [{"status": "failed" if exitcode else "completed"}],
                        }
                    ),
                )
                env = {
                    "SLURM_JOB_NAME": state.name,
                    "SLURM_JOB_ID": state.id,
                    "SLURM_CPUS_PER_TASK": "4",
                    "SLURM_JOB_PARTITION": "cpu-preempt",
                    "SLURM_JOB_NODELIST": "node-01",
                    **changes,
                }
                for key, val in env.items():
                    patch.setenv(key, val)
                cluster_worker.main()
        finally:
            os.umask(previous)

    state.send = send
    state.allocate = allocate
    monkeypatch.setenv("SBATCH_EXTRA", "unexpected-setting")
    monkeypatch.setattr(subprocess, "run", run)
    monkeypatch.setattr(cluster, "_ssh", send)
    return state


@pytest.mark.parametrize("rv", [0, 1])
def test_only_the_allocation_runs_the_workflow_and_results_are_verified(link, folder, rv):
    assert cluster.recent() == []
    task = cluster.Allocation(**DEFAULTS)
    review = cluster.plan(task, folder)
    assert not link.calls and not link.sent
    result = cluster.launch(task, folder, review["approval"])
    assert result["state"] == "queued" and result["job_id"] == "1389"
    assert len(link.calls) == 1 and link.calls[0][0] == "sbatch"
    assert {
        "--no-requeue",
        "--nodes=1",
        "--ntasks=1",
        "--partition=cpu-preempt",
        "--time=15",
        "--cpus-per-task=4",
        "--mem=8G",
    } <= set(link.calls[0])
    assert "chemrefine.cluster_worker allocated" in link.script
    root = link.root
    assert not (root / "started").exists()
    cfg = yaml.safe_load((root / "work/000000/input.yaml").read_text())
    assert cfg["dispatch"] == "local" and cfg["max_cores"] <= 4 and cfg["max_gpus"] == 0
    key = review["run_id"]
    with pytest.raises(ConfigError, match="already claimed"):
        cluster.launch(task, folder, review["approval"])
    assert cluster.recent() == [result]
    assert cluster.recover(key)["state"] == "queued"
    link.queue = "RUNNING"
    assert cluster.recover(key)["state"] == "running"
    link.allocate(rv)
    status = cluster.recover(key)
    assert status["state"] == ("failed" if rv else "complete")
    results = Path(status["results"])
    assert wire.pack(results) == status["result_sha256"]
    assert (results / "000000/results.dat").read_bytes() == b"job snapshot"
    assert cluster.recover(key) == status
    (results / "000000/results.dat").unlink()
    with pytest.raises(ConfigError, match="Local results changed"):
        cluster.recover(key)
    assert [req.action for req in link.sent] == ["launch", "recover", "recover", "recover"]


def test_approval_binds_exact_allocation_destination_and_files(link, folder):
    job = cluster.Allocation(**DEFAULTS)
    review = cluster.plan(job, folder)
    with pytest.raises(ConfigError, match="Review the Slurm"):
        cluster.launch(job, folder, "bad")
    for field, value in (
        ("account", "another"),
        ("partition", "private"),
        ("minutes", 90),
        ("python", "/home/Research lab/bin/python3.12"),
        ("memory_gb", 64),
    ):
        with pytest.raises(ConfigError, match="changed"):
            cluster.launch(job.model_copy(update={field: value}), folder, review["approval"])
    (Path(folder) / "seed.xyz").write_text("1\nHelium\nHe 0 0 0\n")
    with pytest.raises(ConfigError, match="changed"):
        cluster.launch(job, folder, review["approval"])
    assert not link.sent and not link.calls
    row = _submit(folder, partition="gpu-preempt", gpus=2, account="group")
    assert {"--partition=gpu-preempt", "--gres=gpu:2", "--account=group"} <= set(link.calls[0])
    compute.remove("Ganymede")
    compute.add({**PROFILE, "host": "different-host"})
    with pytest.raises(ConfigError, match="original Slurm profile"):
        cluster.recover(row["run_id"], cancel=True)
    assert len(link.calls) == 1


@pytest.mark.parametrize(
    "change",
    [
        {"account": "lab;id"},
        {"partition": "untrusted\n#SBATCH"},
        {"partition": "--nodes=3"},
        {"gpus": 1},
        {"partition": "gpu-preempt"},
        {"account": "one,two"},
        {"cpus": 0},
        {"minutes": False},
        {"minutes": 10081},
        {"gpus": -1},
        {"memory_gb": 0},
        {"python": "../python"},
        {"python": "//server/share/python"},
        {"python": "/usr/bin/bash"},
        {"python": "~/../python"},
        {"python": "/tmp/$(bad)/python"},
        {"python": "/tmp//python"},
    ],
)
def test_scheduler_option_and_interpreter_validation(change):
    with pytest.raises(ConfigError):
        cluster.parse(cluster.Allocation, {**DEFAULTS, **change})


def test_limits_and_target_kind(folder):
    with pytest.raises(ConfigError, match="saved remote Slurm"):
        _submit(folder, name="here")
    with pytest.raises(ConfigError, match="exceeds"):
        _submit(folder, cpus=9)
    with pytest.raises(ConfigError, match="exceeds"):
        _submit(folder, partition="gpu-preempt", gpus=3)
    assert cluster._worker("/projects/Lab Env/bin/python").startswith(
        "exec '/projects/Lab Env/bin/python'"
    )
    assert cluster._worker("~/Lab Env/bin/python").startswith("exec \"$HOME\"/'Lab Env/bin/python'")


def test_scheduler_never_uses_cli_job_ids_supplied_by_another_user(link, folder):
    row = _submit(folder)
    key = row["run_id"]
    link.id = "200"
    assert cluster.recover(key, cancel=True)["state"] == "unknown"
    assert not any(cmd[0] == "scancel" for cmd in link.calls)
    link.id = "1389"
    assert cluster.recover(key, cancel=True)["state"] == "cancelling"
    assert link.calls[-1][0] == "scancel"
    link.queue = ""
    for reported, expected in [
        ("CANCELLED by 1234", "cancelled"),
        ("TIMEOUT", "failed"),
        ("COMPLETED", "unknown"),
    ]:
        link.accounting = reported
        assert cluster.recover(key)["state"] == expected
    link.fail = True
    assert cluster_worker._accounting(link.sent[0], "1389").state == "unknown"


def test_submit_rejected_does_not_poll_or_reissue(link, folder):
    link.fail = True
    row = _submit(folder)
    assert row["state"] == "failed" and "rejected" in row["message"]
    assert cluster.recover(row["run_id"]) == row
    assert len(link.calls) == 1


def test_lost_ack_or_missing_id_is_recovered_only_with_the_matching_name(link, folder, monkeypatch):
    def lost(*args, **kwargs):
        link.send(*args, **kwargs)
        (link.root / "job.json").unlink()
        raise ConfigError("SSH login failed.")

    monkeypatch.setattr(cluster, "_ssh", lost)
    row = _submit(folder)
    key = row["run_id"]
    assert row["state"] == "unknown" and row["job_id"] is None
    assert "SSH login failed" in row["message"]
    monkeypatch.setattr(cluster, "_ssh", link.send)
    link.queue = ""
    assert cluster.recover(key)["state"] == "unknown"
    link.queue = "PENDING"
    assert cluster.recover(key)["job_id"] == "1389"
    assert (link.root / "job.json").is_file()
    assert sum(cmd[0] == "sbatch" for cmd in link.calls) == 1


def test_clobbered_transfer_is_never_published(link, folder, monkeypatch):
    key = _submit(folder)["run_id"]
    link.allocate()

    def damage(host, command, source, response, *, timeout):
        link.send(host, command, source, response, timeout=timeout)
        response.write(b"extra")

    monkeypatch.setattr(cluster, "_ssh", damage)
    result = cluster.recover(key)
    assert result["state"] == "transfer_failed" and not Path(result["results"]).exists()
    monkeypatch.setattr(cluster, "_ssh", link.send)
    assert cluster.recover(key)["state"] == "complete"


def test_endpoint_ignores_credential_environment_and_only_runs_matching_allocations(link, folder):
    row = _submit(folder)
    key = row["run_id"]
    req = link.sent[0]
    root = link.root
    for changed in (
        {"SLURM_JOB_NAME": "wrong"},
        {"SLURM_JOB_ID": "2000"},
        {"SLURM_CPUS_PER_TASK": "2"},
        {"SLURM_JOB_PARTITION": "gpu-preempt"},
        {"SLURM_JOB_NODELIST": ""},
        {"SLURM_JOB_NUM_NODES": "2"},
    ):
        with pytest.raises(ConfigError, match="allocation"):
            link.allocate(**changed)
    assert not (root / "started").exists()
    with pytest.raises(ConfigError, match="remote Slurm receipt"):
        cluster_worker._inspect(root, req.model_copy(update={"version": "wrong"}))
    with pytest.raises(ConfigError, match="matching ChemRefine"):
        _serve(io.BytesIO(wire.line(req.model_copy(update={"version": "wrong"}))), io.BytesIO())
    (root / "job.json").unlink()
    link.allocate()
    wire.save(root / "job.json", cluster_worker._Identity(job_id="1234"))
    with pytest.raises(ConfigError, match="Conflicting"):
        cluster_worker._inspect(root, req)
    (root / "job.json").unlink()
    receipt = wire.load(root / "finished.json", wire.Receipt)
    wire.save(root / "finished.json", receipt.model_copy(update={"checksum": None}))
    with pytest.raises(ConfigError, match="Invalid Slurm completion"):
        cluster_worker._inspect(root, req)
    local = wire.directory("cluster-client", key)
    run = cluster._read(local)
    wire.save(local / "run.json", run.model_copy(update={"sources": []}))
    with pytest.raises(ConfigError, match="Invalid local"):
        cluster.status(key)


def test_invalid_reply_shapes_are_rejected(link, folder):
    key = _submit(folder)["run_id"]
    root = wire.directory("cluster-client", key)
    run = cluster._read(root)
    reply = cluster.Reply(ticket=run.ticket, state="queued", job_id="1389")
    wrong = run.ticket.model_copy(update={"nonce": "0" * 64})
    for changes in (
        {"ticket": wrong},
        {"job_id": "8"},
        {"state": "complete"},
        {"checksum": "f" * 64},
    ):
        with pytest.raises(ValueError):
            cluster._receive(root, io.BytesIO(wire.line(reply.model_copy(update=changes))), run)
    with pytest.raises(ValueError):
        cluster._receive(root, io.BytesIO(wire.line(reply) + b"unexpected"), run)
    with pytest.raises(ValueError):
        cluster._receive(
            root, io.BytesIO(wire.line(reply)), run.model_copy(update={"checksum": "f" * 64})
        )


def test_changed_staged_copy_stops_before_ssh(link, folder, monkeypatch):
    original = wire.pack

    def changed(root, stream=None):
        return "0" * 64 if stream else original(root)

    monkeypatch.setattr(wire, "pack", changed)
    row = _submit(folder)
    assert not link.sent and row["state"] == "unknown"


def test_probe_filters_and_preserves_worker_arguments(folder, monkeypatch, tmp_path):
    monkeypatch.setattr(remote.shutil, "which", lambda _: str(tmp_path / "ssh"))
    monkeypatch.setenv("PRIVATE_API_KEY", "provider-secret")
    actual = []
    data: dict[str, object] = {
        "version": __version__,
        "worker_status": "ok",
        "worker_check_ms": 28000,
        "partitions": ["cpu-preempt*", "cpu-preempt", "bad=option", "gpu-preempt"],
    }

    def probe(argv, **kwargs):
        assert argv[-2] == "g2" and "BatchMode=yes" in " ".join(argv)
        assert "-oStrictHostKeyChecking=yes" in argv
        assert "provider-secret" not in str(kwargs)
        assert kwargs["timeout"] == 180
        actual.append((argv[-1], json.load(kwargs["stdin"])))
        kwargs["stdout"].write(json.dumps(data).encode())
        return subprocess.CompletedProcess(argv, 0)

    monkeypatch.setattr(subprocess, "run", probe)
    connection = cluster.Connection(name="Ganymede", python="~/Lab Env/bin/python")
    report = cluster.check(connection)
    assert report["ready"] and report["partitions"] == ["cpu-preempt", "gpu-preempt"]
    assert actual[0][1] == connection.model_dump()
    assert shlex.split(actual[0][0]) == ["python3", "-I", "-B", "-c", cluster._PROBE]
    assert report["worker_status"] == "ok" and report["worker_check_ms"] == 28000
    assert "28.0s" in report["message"]
    data.update(version=None, worker_status="missing")
    assert "not found" in cluster.check(connection)["message"]
    data.update(version="1.9.0", worker_status="ok")
    mismatch = cluster.check(connection)
    assert mismatch["worker_status"] == "version_mismatch" and not mismatch["ready"]
    data.update(version=__version__, partitions=[], worker_status="ok", worker_check_ms=10)
    assert "No partitions" in cluster.check(connection)["message"]
    invalid_cases: tuple[dict[str, object], ...] = (
        {"partitions": "bad"},
        {"version": "PRIVATE BANNER"},
        {"worker_status": "unknown"},
        {"worker_status": "timeout"},
        {"worker_check_ms": True},
        {"worker_check_ms": -1},
        {"version": None},
        {"worker_status": {}},
    )
    for invalid in invalid_cases:
        data.update(invalid)
        with pytest.raises(ConfigError, match="banners"):
            cluster.check(connection)
        data.update(version=__version__, partitions=[], worker_status="ok", worker_check_ms=10)


@pytest.mark.parametrize(
    "code,match",
    [
        (255, "host key"),
        (20, "sbatch"),
        (21, "partition discovery"),
        (22, "list partitions"),
        (127, "login Python"),
        (-1, "180 seconds"),
        (-2, "interrupted"),
    ],
)
def test_probe_failed_login_diagnostics(folder, monkeypatch, tmp_path, code, match):
    monkeypatch.setattr(remote.shutil, "which", lambda _: str(tmp_path / "ssh"))
    mock = Mock(
        return_value=subprocess.CompletedProcess(
            [], code, stderr=b"host key verification failed PRIVATE"
        )
    )
    if code == -2:
        mock.side_effect = OSError("PRIVATE")
    if code == -1:
        mock.side_effect = subprocess.TimeoutExpired("PRIVATE", 1)
    monkeypatch.setattr(subprocess, "run", mock)
    with pytest.raises(ConfigError, match=match) as exc:
        cluster.check(cluster.Connection(name="Ganymede"))
    assert "PRIVATE" not in str(exc.value)


def test_cli_round_trip(link, folder, monkeypatch):
    runner = CliRunner()

    def call(*args, code=0):
        result = runner.invoke(cli.app, ["cluster", *args])
        assert result.exit_code == code, (result.output, result.exception)
        return json.loads(result.output) if not code else {}

    monkeypatch.setattr(cluster, "check", lambda data: {"python": data.python})
    profile = ["--profile", "Ganymede"]
    assert call("check", *profile) == {"python": cluster.DEFAULT_PYTHON}
    plan = [folder, *profile, "--partition", "cpu-preempt"]
    call("plan", *plan, "--approve", "bad", code=2)
    call("launch", *plan, code=2)
    review = call("plan", *plan)
    run = call("launch", *plan, "--approve", review["approval"])
    assert call("status") == {"runs": [run]}
    assert call("status", run["run_id"]) == run
    assert call("recover", run["run_id"]) == run
    call("cancel", run["run_id"], code=2)
    assert call("cancel", run["run_id"], "--confirm")["state"] == "cancelling"


def test_gui_round_trip(link, folder, monkeypatch):
    client = create_app(token="session").test_client()
    headers = {"X-ChemRefine-Token": "session"}

    def post(action, body, expected=200):
        response = client.post("/api/cluster/" + action, json=body, headers=headers)
        assert response.status_code == expected, response.get_json()
        assert response.cache_control.no_store
        return response.get_json()

    monkeypatch.setattr(cluster, "check", lambda data: {"python": data.python})
    assert client.get("/api/cluster/runs").status_code == 401
    assert client.get("/api/cluster/runs", headers=headers).get_json() == {"runs": []}
    assert post("check", {"name": "Ganymede"})["python"] == cluster.DEFAULT_PYTHON
    body = {**DEFAULTS, "directory": folder}
    for field, value in [("command", "PRIVATE"), ("python", "$(PRIVATE)"), ("cpus", "4")]:
        assert "PRIVATE" not in str(post("plan", {**body, field: value}, 400))
    review = post("plan", body)
    run = post("launch", {**body, "approve": review["approval"]})
    assert run["state"] == "queued"
    existing = {"run_id": run["run_id"]}
    assert post("recover", existing)["job_id"] == run["job_id"]
    post("cancel", {**existing, "confirm": False}, 400)
    assert post("cancel", {**existing, "confirm": True})["state"] == "cancelling"


@pytest.mark.parametrize(
    ("failure", "status"),
    [
        (None, "ok"),
        (subprocess.TimeoutExpired("private", 120), "timeout"),
        (FileNotFoundError("private"), "missing"),
        (PermissionError("private"), "permission_denied"),
        (subprocess.CalledProcessError(1, "private"), "import_failed"),
        (OSError("private"), "start_failed"),
    ],
)
def test_login_probe_measures_slow_import_and_keeps_errors_distinct(
    folder, monkeypatch, failure, status
):
    """Drive the actual noninteractive program, including the previously failing 28s case."""
    connection = cluster.Connection(name="Ganymede")

    def ssh(host, command, request, response, *, timeout):
        assert timeout == 180 and host == "g2"
        argv = shlex.split(command)
        assert argv[:4] == ["python3", "-I", "-B", "-c"]
        out = io.StringIO()

        def output(args, **kwargs):
            if args[0] == "sinfo":
                assert kwargs["timeout"] == 10
                return b"cpu-preempt*\n"
            assert args[0] == str(Path(cluster.DEFAULT_PYTHON).expanduser())
            assert args[1:4] == ["-I", "-B", "-c"]
            assert "chemrefine.cluster_worker" in args[4]
            assert kwargs["timeout"] == 120 and kwargs["stderr"] == subprocess.DEVNULL
            if failure is not None:
                raise failure
            return (__version__ + "\n").encode()

        with monkeypatch.context() as m:
            m.setattr(sys, "stdout", out)
            m.setattr(sys, "stdin", request)
            m.setattr("shutil.which", lambda name: name)
            m.setattr(
                "time.monotonic", Mock(side_effect=[0.0, 120.0 if status == "timeout" else 28.0])
            )
            m.setattr(subprocess, "check_output", output)
            exec(argv[4], {})
        response.write(out.getvalue().encode())

    monkeypatch.setattr(cluster, "_ssh", ssh)
    result = cluster.check(connection)
    assert result["ready"] is (failure is None)
    assert result["worker_status"] == status
    assert result["partitions"] == ["cpu-preempt"]
    assert result["worker_check_ms"] == (120000 if status == "timeout" else 28000)
    assert "private" not in json.dumps(result)
    if status == "timeout":
        assert "120 seconds" in result["message"] and "Install" not in result["message"]


@pytest.mark.parametrize(
    ("error", "code"), [(subprocess.TimeoutExpired("sinfo", 10), 21), (OSError(), 22)]
)
def test_partition_probe_failure_is_independent_of_worker_import(monkeypatch, error, code):
    monkeypatch.setattr("shutil.which", lambda name: name)
    command = Mock(side_effect=error)
    monkeypatch.setattr(subprocess, "check_output", command)
    with pytest.raises(SystemExit) as exc:
        exec(cluster._PROBE, {})
    assert exc.value.code == code
    command.assert_called_once()


@pytest.mark.parametrize("pre_registry", [True, False])
def test_upgraded_controller_recovers_original_worker_without_relaunch(
    folder, link, monkeypatch, pre_registry
):
    row = _submit(folder)
    file = wire.directory("cluster-client", row["run_id"]) / "run.json"
    assert "runtime" not in json.loads(file.read_bytes())
    if pre_registry:
        file.with_name("worker.json").unlink()
    monkeypatch.setattr(cluster, "__version__", "2.1.0")
    received = cluster.recover(row["run_id"])
    assert received["worker_version"] == __version__
    assert received["job_id"] == row["job_id"]
    assert [request.action for request in link.sent] == ["launch", "recover"]
    assert all(request.version == __version__ for request in link.sent)
    assert sum(call[0] == "sbatch" for call in link.calls) == 1
