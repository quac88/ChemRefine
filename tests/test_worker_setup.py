"""Private worker installation, SSH diagnostics and scheduler-only admission."""

from __future__ import annotations

import hashlib
import json
import os
import re
import subprocess
from types import SimpleNamespace
from unittest.mock import Mock

import pytest
from test_gui_assets import _run_component_in_node

from chemrefine import __version__, compute, compute_run, pool, remote, remote_worker, worker_setup
from chemrefine.config import Config, StepConfig
from chemrefine.errors import ConfigError
from chemrefine.gui.app import create_app
from chemrefine.pool_policy import ComputePolicy, PoolMember


@pytest.fixture
def setup(monkeypatch, tmp_path):
    """A small in-memory payload and a fake request transport."""
    monkeypatch.setenv("XDG_STATE_HOME", str(tmp_path / "state"))
    monkeypatch.setenv("XDG_DATA_HOME", str(tmp_path / "data"))
    monkeypatch.setenv("XDG_CONFIG_HOME", str(tmp_path / "cfg"))
    for name, kind in (("test", "ssh"), ("cluster", "cluster"), ("login", "ssh")):
        compute.add(
            {"name": name, "kind": kind, "host": "desk" if name == "test" else "g2", "max_cores": 4}
        )
    fake = tmp_path / "python"
    monkeypatch.setattr(worker_setup, "sys", SimpleNamespace(prefix=str(fake)))
    path = fake / "worker-wheel" / f"chemrefine-{__version__}-py3-none-any.whl"
    path.parent.mkdir(parents=True)
    path.write_bytes(b"example")
    (tmp_path / "manifest.json").write_text(
        json.dumps(
            {"version": __version__, "worker_sha256": hashlib.sha256(b"example").hexdigest()}
        )
    )
    run = Mock(
        return_value=subprocess.CompletedProcess(
            [], 0, f"chemrefine-worker {__version__}\n".encode(), b""
        )
    )

    def stream(argv, **kwargs):
        if not run.return_value.returncode:
            matched = re.search(r"\b[0-9a-f]{24}\b", argv[-1])
            assert matched
            attempt = matched[0]
            os.write(
                kwargs["stdout"], f"CR4 {attempt} ready 0 0\n".encode() + run.return_value.stdout
            )
        return run.return_value

    run.side_effect = stream
    monkeypatch.setattr(subprocess, "run", run)
    monkeypatch.setattr(remote.shutil, "which", lambda name: str(tmp_path / "ssh"))
    return run, path


def test_install_requires_approval_and_verified_worker_input(setup):
    run, path = setup

    def install(**kwargs):
        return worker_setup.install("test", **kwargs)

    with pytest.raises(ConfigError, match="Confirm"):
        install(confirm=False, extra="core")
    with pytest.raises(ConfigError, match="registered"):
        install(confirm=True, extra="untrusted; touch foo")
    with pytest.raises(ConfigError, match="saved SSH"):
        worker_setup.install("here", confirm=True, extra="core")
    assert install(confirm=True, extra="core")["version"] == __version__
    assert run.call_args.kwargs["input"] == b"example"
    assert "module load" not in run.call_args.args[0][-1]
    path.write_bytes(b"bad")
    with pytest.raises(ConfigError, match="repair"):
        install(confirm=True, extra="core")
    path.unlink()
    with pytest.raises(ConfigError, match="repair"):
        install(confirm=True, extra="core")
    run.assert_called_once()


def test_confirmed_cluster_install_and_vault_boundary(setup):
    run, _ = setup
    client = create_app(token="test", desktop=True).test_client()
    origin = "http://127.0.0.1:32511"
    url = "/api/compute/install-worker"

    def post(**changes):
        data = {"name": "cluster", "confirm": True, "extra": "pyscf", **changes}
        return client.post(
            url,
            base_url=origin,
            headers={"X-ChemRefine-Token": "test", "Origin": origin},
            json=data,
        )

    assert client.post(url, json={}).status_code == 401
    assert post(confirm=False).status_code == 400
    assert post(unrelated=True).status_code == 400
    assert post(extra=1).status_code == 400
    run.assert_not_called()
    assert post().get_json()["python"] == worker_setup.worker_python()
    argv = run.call_args.args[0]
    assert argv[-2] == "g2" and "module load miniconda" in argv[-1]
    assert "BatchMode=yes" in str(argv)
    for code in (1, 41, 255):
        run.return_value = subprocess.CompletedProcess([], code, b"private", b"private")
        response = post()
        assert response.status_code == 400 and "private diagnostics" not in response.text
    run.side_effect = subprocess.TimeoutExpired("protected", 1)
    assert "interrupted" in post().text


@pytest.mark.parametrize("name", ["cluster", "login"])
def test_scheduler_machines_cannot_be_used_as_workstations(setup, tmp_path, name):
    with pytest.raises(ConfigError, match=r"Slurm|SSH"):
        remote.preview(name, str(tmp_path))
    with pytest.raises(ConfigError, match="Slurm"):
        pool._candidate(
            PoolMember(profile=name, minutes=5),
            ComputePolicy(max_cpus=4, deadline_minutes=15),
            tmp_path,
            {},
        )
    if name == "cluster":
        resource = compute.get_resource(name)
        assert resource.route == "cluster"
        with pytest.raises(ConfigError, match="Slurm"):
            compute_run.placement(
                Config(steps=[StepConfig(step=1, engine="fake")]), resource, sbatch=True
            )


def test_server_login_node_refuses_direct_dispatch(monkeypatch):
    monkeypatch.setattr(remote_worker.socket, "gethostname", lambda: "g2-l-02.circ.utdallas.edu")
    with pytest.raises(ConfigError, match="Remote Slurm"):
        remote_worker.serve()


def test_macos_finder_env_and_specific_refusals(monkeypatch):
    monkeypatch.setenv("PATH", "/usr/bin:/bin")
    monkeypatch.setenv("SSH_AUTH_SOCK", "/agent")
    monkeypatch.setenv("UNRELATED_SECRET", "sensitive")
    monkeypatch.setattr(remote, "sys", SimpleNamespace(platform="darwin"))
    env = remote.ssh_environment()
    assert "/opt/homebrew/bin" in env["PATH"] and "/usr/local/bin" in env["PATH"]
    assert env["SSH_AUTH_SOCK"] == "/agent" and "UNRELATED_SECRET" not in env
    for problem in [
        b"cloudflared: command not found",
        b"Permission denied",
        b"Host key verification failed",
        b"REMOTE HOST IDENTIFICATION HAS CHANGED",
        b"Could not resolve hostname",
        b"Connection refused",
        b"bad owner or permissions",
    ]:
        message = remote.ssh_error(problem + b" sensitive")
        assert "sensitive" not in message and "SSH login failed" not in message


def test_executable_approvals_are_never_reused_after_changing_evidence():
    result = json.loads(
        _run_component_in_node("""
        (async()=>{
          const b=builder(), previous={id:"one",role:"T50",inputs:{D01:{id:"my-frame"}}};
          b.schema={roles:{actions:{T50:{inputs:{D01:{}},settings:{scale:1.2}}}}};
          b.cfg={steps:[]};b.roleNodes=()=>[previous];b.roleInputs=n=>n.inputs;
          b.$refs={roleAction:{showModal(){},close(){}}};
          b.api=async()=>({role:"T50",outputs:{},inputs:{D01:{}}});
          let attached=0; b.writeRoleEvidence=()=>++attached;
          b.inspectRoleInputs("T50","one");await b.evaluateEvidence();
          b.cfg.steps.push({});b.applyEvidence();const stale=b.observation.error;
          b.inspectRoleInputs("T50","one");window.confirm=()=>true;b.exampleEvidence();
          await b.evaluateEvidence();b.applyEvidence();
          const example=attached;
          b.inspectRoleInputs("T50","one");await b.evaluateEvidence();b.applyEvidence();
          console.log(JSON.stringify([stale,example,attached]));
        })()
    """)
    )
    assert "changed" in result[0] and result[1:] == [0, 1]


def test_contact_role_reads_a_single_plain_xyz_or_local_json_and_keeps_bound_records():
    result = json.loads(
        _run_component_in_node("""
        (async()=>{
          const b=builder();
          b.observation={node:"sample",role:"T50",demo:false,result:"stale"};
          b.roleNodes=()=>[{id:"sample",role:"T50"}];
          b.roleInputs=()=>({D13:{protocol:"fixed"}});
          const load=async (name,text)=>{
            const file={name,size:text.length,text:async()=>text};
            await b.importRoleRecords({target:{files:[file]}});
          };
          await load("input.xyz","2\\nExample\\nO 0 0 0\\nH 0 0 1\\n");
          const valid=JSON.parse(b.observation.inputs);
          await load("bad.xyz","1\\nExample\\nC 1 2 Infinity");
          const error=b.observation.error;
          await load("data.json",JSON.stringify({D13:{protocol:"other"}}));
          console.log(JSON.stringify([valid,error,JSON.parse(b.observation.inputs)]));
        })()
        """)
    )
    assert result[0]["D01"]["atoms"][1]["id"] == "H2"
    assert result[0]["D01"]["xyz"][-1] == [0, 0, 1]
    assert result[1] and result[2] == {"D13": {"protocol": "fixed"}}
