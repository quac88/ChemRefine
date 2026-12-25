"""Drive the exact desktop login script in disposable directories without SSH or Slurm."""

from __future__ import annotations

import hashlib
import json
import os
import shlex
import subprocess
import sys
from types import SimpleNamespace

import pytest

from chemrefine import cluster

pytestmark = pytest.mark.skipif(sys.platform != "linux", reason="Linux scratch workspace")
KEY = "d" * 64
RUN = "1" * 20


@pytest.fixture
def site(tmp_path):
    home = tmp_path / "home"
    home.mkdir()
    scratch = tmp_path / "scratch"
    scratch.mkdir(mode=0o700)
    (home / "scratch").symlink_to(scratch)
    worker = home / "worker/bin/python"
    worker.parent.mkdir(parents=True)
    binary = home / "worker/chemrefine-2.0.0.dev4-py3-none-any.whl"
    binary.write_bytes(b"app")
    worker.write_text(
        "#!/bin/sh\n"
        'if [ "$3" = -c ]; then cat >/dev/null; exit 0; fi\n'
        '[ "$3" = -m ] && [ "$4" = chemrefine.cluster_worker ] || exit 2\n'
        'printf "%s\\n" "$XDG_STATE_HOME" >> "$HOME/worker-called"\ncat\n'
    )
    worker.chmod(0o700)
    for name in ("squeue", "sacct"):
        script = tmp_path / name
        script.write_text('#!/bin/sh\ncat "$HOME/' + name + '"\n')
        script.chmod(0o700)
        (home / name).write_text("")

    def run(action="review", *, exitcode=0, content=b"", **changes):
        body = {
            "action": action,
            "g2": True,
            "scratch": True,
            "water": True,
            "python": "~/worker/bin/python",
            "key": KEY,
            "run_id": RUN,
            "version": "2.0.0.dev4",
            "wheel": hashlib.sha256(b"app").hexdigest(),
            **changes,
        }
        args = shlex.split(cluster.workspace_command(body))
        assert args[:4] == ["python3", "-I", "-B", "-c"]
        response = subprocess.run(
            [sys.executable, *args[1:]],
            input=content,
            capture_output=True,
            cwd=tmp_path,
            env={"HOME": str(home), "PATH": str(tmp_path) + os.pathsep + "/usr/bin:/bin"},
            timeout=10,
        )
        assert response.returncode == exitcode, (response.stdout, response.stderr)
        if exitcode:
            assert response.stdout == b""
            return None
        return json.loads(response.stdout) if action in ("review", "account") else response.stdout

    return SimpleNamespace(home=home, scratch=scratch, worker=worker, binary=binary, run=run)


def test_review_and_recovery_cannot_consume_a_second_slot(site):
    info = site.run()
    assert info["count"] == 0 and info["previous"] is None and not list(site.scratch.iterdir())
    cursor = info["cursor"]
    site.run("launch", cursor="b" * 64, exitcode=31)
    assert not (site.home / "worker-called").exists()
    payload = b"A real binary frame\x00\xfe\n"
    assert site.run("launch", cursor=cursor, content=payload) == payload
    site.run("launch", cursor=cursor, run_id="b" * 20, exitcode=31)
    site.run("review", exitcode=31)
    for action in ("recover", "cancel"):
        assert site.run(action, cursor=cursor, content=payload) == payload
    root = site.scratch / ".chemrefine-slurm"
    assert (site.home / "worker-called").read_text().splitlines() == [str(root)] * 3
    assert not (site.home / ".local").exists()
    (marker,) = (root / "chemrefine/slurm-claims").iterdir()
    assert marker.read_text() == RUN and marker.stat().st_mode & 0o077 == 0


def test_previous_verified_launcher_work_is_history_and_unresolved_work_blocks(site):
    legacy = site.scratch / ".chemrefine-water-dev4"
    run = legacy / "chemrefine/remote/cluster-worker" / RUN
    run.mkdir(parents=True)
    (legacy / "submission-intent").write_text(RUN)
    site.run(exitcode=31)
    ticket = {"payload": KEY, "run_id": RUN}
    (run / "ticket.json").write_text(json.dumps(ticket))
    site.run(exitcode=31)
    (run / "job.json").write_text('{"job_id":"120"}')
    completed = run / "finished.json"
    completed.write_text(json.dumps({"ticket": ticket, "state": "complete"}))
    info = site.run()
    assert info["count"] == 1 and info["previous"] == "120"
    assert (legacy / "submission-intent").read_text() == RUN
    (site.home / "squeue").write_text("93|unrelated|RUNNING\n")
    assert site.run()["count"] == 1
    (site.home / "squeue").write_text("121|cr-" + RUN + "-aaaaaaaa|PENDING\n")
    site.run(exitcode=31)
    (site.home / "squeue").write_text("")
    (site.home / "sacct").write_text("120|cr-" + RUN + "-aaaaaaaa|COMPLETED\n")
    assert site.run()["previous"] == "120"
    (site.home / "sacct").write_text("undecodable\n")
    site.run(exitcode=32)
    completed.write_text("invalid")
    site.run(exitcode=32)


def test_missing_scratch_changed_worker_and_incorrect_alias_do_not_launch(site):
    site.run(scratch=False, exitcode=30)
    site.run(python="/no/such/python", exitcode=32)
    site.worker.write_text("#!/bin/sh\nexit 1\n")
    site.run(exitcode=33)
    site.binary.write_bytes(b"changed")
    site.run("launch", cursor="a" * 64, exitcode=33)
    site.scratch.chmod(0o777)
    site.run(exitcode=30)
    assert not (site.home / "worker-called").exists()
    site.scratch.chmod(0o700)
    (site.home / "scratch").unlink()
    site.run(exitcode=30)
    assert not (site.home / "scratch").exists()


def test_accounting_checks_name_and_number(site):
    name = "cr-" + RUN + "-abcd1234"
    row = "17|" + name + "|sample|cpu-preempt|4|COMPLETED|0:0|00:00:08\n"
    (site.home / "sacct").write_text(row)
    assert site.run("account", job_id="17", job_name="wrong") == {}
    assert site.run("account", job_id="18", job_name=name) == {}
    valid = site.run("account", job_id="17", job_name=name)
    assert valid["job_name"] == name and valid["job_id"] == "17"
    assert valid["state"] == "COMPLETED" and valid["exit"] == "0:0"
