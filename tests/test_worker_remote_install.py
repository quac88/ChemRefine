"""Exercise the literal on-host program, with no network, package installs or Slurm."""

from __future__ import annotations

import errno
import hashlib
import io
import json
import os
import platform
import runpy
import select
import subprocess
import sys
import time
from collections import namedtuple
from pathlib import Path
from types import SimpleNamespace

import pytest

from chemrefine import __version__
from chemrefine.worker_setup import SCRIPT

pytestmark = pytest.mark.skipif(sys.platform != "linux", reason="Linux worker protocol")
APP = b"a portable test wheel"
FILE = "sample-1-py3-none-any.whl"
CONTENTS = b"verified input"


def digest(data):
    return hashlib.sha256(data).hexdigest()


@pytest.fixture
def host(tmp_path, monkeypatch):
    """Only subprocess executables are substituted. Keep real file, pipe and cleanup behavior."""
    monkeypatch.setenv("HOME", str(tmp_path))
    monkeypatch.setenv("PIP_INDEX_URL", "https://example.invalid/secret-token/")
    base = tmp_path / ".local/share/chemrefine"
    root = base / "workers" / __version__
    state = SimpleNamespace(root=root, commands=[], reply="pass", journal=None, token=0)
    popen = subprocess.Popen
    state.popen_class = popen

    def process(args, **kwargs):
        state.commands.append((args, kwargs["env"].get("PIP_CONFIG_FILE")))
        if "venv" in args:
            location = Path(args[-1])
            assert location.parent == root.parent
            (location / "bin").mkdir()
            (location / "bin/python").touch()
        code = state.reply if "install" in args else "pass"
        return popen([sys.executable, "-I", "-B", "-c", code], **kwargs)

    monkeypatch.setattr(subprocess, "Popen", process)

    def launch(
        *,
        data=APP,
        entry=None,
        content=CONTENTS,
        extra="pyscf",
        runtime=(3, 12),
        header=None,
        broken_digest=False,
        layout=(),
        package=__version__,
    ):
        """Model the remote interpreter independently of the controller CI Python."""
        version = namedtuple("RemotePython", "major minor")(*runtime)
        state.token += 1
        attempt = f"{state.token:024x}"
        proof = "-"
        if entry is not None:
            header = json.dumps(["3.12", [entry]]).encode() + b"\n"
        if header is not None:
            proof = digest(b"wrong" if broken_digest else header)
            data += header + content
        state.journal = base / "worker-logs" / (attempt + ".jsonl")
        monkeypatch.setattr(sys, "stdin", SimpleNamespace(buffer=io.BytesIO(data)))
        monkeypatch.setattr(
            sys,
            "argv",
            [
                str(SCRIPT),
                package,
                digest(APP),
                extra,
                "10",
                attempt,
                str(len(APP)),
                proof,
                *layout,
            ],
        )
        original = os.umask(0o077)
        try:
            with monkeypatch.context() as m:
                m.setattr(sys, "version_info", version)
                m.setattr(platform, "machine", lambda: "x86_64")
                runpy.run_path(str(SCRIPT), run_name="__main__")
        finally:
            os.umask(original)

    state.launch = launch
    return state


@pytest.mark.parametrize(
    ("content", "name"),
    [
        (b"changed input!", FILE),
        (b"short", FILE),
        (CONTENTS, "../evil.whl"),
        (CONTENTS + b"trailing", FILE),
    ],
)
def test_unsafe_incoming_archive_never_reaches_venv(host, content, name, tmp_path):
    with pytest.raises(SystemExit) as exc:
        host.launch(entry=[name, len(CONTENTS), digest(CONTENTS)], content=content)
    assert exc.value.code == 40 and not host.commands
    assert not host.root.exists() and not (tmp_path / "evil.whl").exists()
    assert "failure" in host.journal.read_text()


def test_offline_only_uses_supplied_files_and_checks_existing_worker(host):
    host.launch(entry=[FILE, len(CONTENTS), digest(CONTENTS)])
    assert (host.root / ".ready").read_text() == "pyscf"
    commands = host.commands
    pip, mode = commands[1]
    assert {"--no-index", "--no-deps", "--no-cache-dir", "--no-compile"} <= set(pip)
    assert mode == os.devnull and str(pip[-1]).endswith(FILE)
    assert not Path(pip[-1]).exists()
    assert len(commands) == 4 and "check" in commands[2][0]
    assert "verify_backend" in commands[3][0][-3] and commands[3][0][-1] == "pyscf"
    assert json.loads(host.journal.read_text().splitlines()[-1])["stage"] == "ready"
    host.launch()
    assert len(commands) == 6 and "check" in commands[4][0]
    assert "reusing" in host.journal.read_text()
    with pytest.raises(SystemExit) as error:
        host.launch(extra="other")
    assert error.value.code == 44 and (host.root / ".ready").is_file()


@pytest.mark.parametrize(
    ("message", "status"),
    [
        ("Disk quota exceeded", 50),
        ("Permission denied", 53),
        ("Certificate verify failed", 52),
        ("No matching distribution found", 54),
        ("unknown pip error", 45),
    ],
)
def test_failure_classification_log_survives_cleanup_without_output(host, message, status, capsys):
    host.reply = f"import sys; print('secret-token {message}',file=sys.stderr); sys.exit(9)"
    with pytest.raises(SystemExit) as error:
        host.launch()
    assert error.value.code == status
    assert not host.root.exists()
    assert host.journal.stat().st_mode & 0o077 == 0
    text = host.journal.read_text()
    assert "secret-token" not in text + capsys.readouterr().out
    lines = [json.loads(x) for x in text.splitlines()]
    assert [i["stage"] for i in lines][-3:] == ["installing", "child_exit", "failure"]
    assert lines[-1]["current"] == status
    assert host.commands[1][0][-1].endswith(".whl[pyscf]")


def test_dependency_timeout_is_distinct_and_does_not_remove_existing_worker(host, monkeypatch):
    """Run a real hanging child with an accelerated deadline."""
    now = time.monotonic

    def accelerated(*args):
        if len(host.commands) > 1:
            return now() + 700
        return now()

    monkeypatch.setattr(time, "monotonic", accelerated)
    host.reply = "import time; time.sleep(12)"
    with pytest.raises(SystemExit) as error:
        host.launch()
    assert error.value.code == 48
    assert not host.root.exists()
    assert '"current": 48' in host.journal.read_text()
    host.root.mkdir(mode=0o700)
    protected = host.root / "existing"
    protected.touch()
    with pytest.raises(SystemExit) as error:
        host.launch()
    assert error.value.code == 43 and protected.exists()


def test_bad_worker_payload_never_runs_pip(host):
    with pytest.raises(SystemExit) as error:
        host.launch(data=b"invalid")
    assert error.value.code == 40 and not host.commands


@pytest.mark.parametrize(
    ("changes", "status"),
    [
        ({"extra": "../wrong"}, 40),
        ({"runtime": (3, 9)}, 41),
        ({"runtime": (3, 11), "entry": [FILE, len(CONTENTS), digest(CONTENTS)]}, 51),
        ({"header": b'["3.12",[]]\n'}, 40),
        ({"header": b"instant failure\n"}, 40),
        ({"header": b"[]\n", "broken_digest": True}, 40),
    ],
)
def test_bad_arguments_or_manifest_never_create_an_environment(host, changes, status):
    with pytest.raises(SystemExit) as error:
        host.launch(**changes)
    assert error.value.code == status and not host.commands
    assert not host.root.exists()


@pytest.mark.parametrize("kind", ["linked", "shared", "version"])
def test_refuse_unsafe_storage_before_launch(host, kind, tmp_path):
    parent = host.root.parent
    parent.parent.mkdir(parents=True)
    if kind == "linked":
        parent.symlink_to(tmp_path)
    elif kind == "shared":
        parent.mkdir()
        parent.chmod(0o777)
    else:
        parent.mkdir(mode=0o700)
        host.root.mkdir()
        host.root.chmod(0o755)
    with pytest.raises(SystemExit) as error:
        host.launch()
    assert error.value.code == 42 and not host.commands
    assert parent.exists()


@pytest.mark.parametrize(
    ("number", "status"), [(errno.ENOSPC, 50), (errno.EPERM, 53), (errno.EIO, 55)]
)
def test_os_errors_are_classified_and_a_failed_recheck_preserves_worker(
    host, number, status, monkeypatch
):
    host.launch()
    original = (host.root / ".ready").read_bytes()

    def unavailable(*args, **kwargs):
        raise OSError(number, "secret-token")

    monkeypatch.setattr(subprocess, "Popen", unavailable)
    with pytest.raises(SystemExit) as error:
        host.launch()
    assert error.value.code == status
    assert (host.root / ".ready").read_bytes() == original
    assert "secret-token" not in host.journal.read_text()
    assert json.loads(host.journal.read_text().splitlines()[-1])["current"] == status


def test_silent_install_has_heartbeat_and_only_public_stage_names(host, monkeypatch):
    now = time.monotonic
    original = select.select
    offset = 0

    def delay(*args):
        nonlocal offset
        if not offset and len(host.commands) == 2:
            offset = 12
            return ([], [], [])
        return original(*args)

    monkeypatch.setattr(select, "select", delay)
    monkeypatch.setattr(time, "monotonic", lambda: now() + offset)
    host.reply = "print('Collecting secret-token');print('Installing collected packages: fake')"
    host.launch(extra="core")
    stages = [json.loads(line)["stage"] for line in host.journal.read_text().splitlines()]
    assert "heartbeat" in stages and "unpacking" in stages and "resolving" in stages
    assert "secret-token" not in host.journal.read_text()
    assert host.commands[1][0][-1].endswith(".whl")


def test_exhausted_deadline_never_spawns_the_next_stage(host, monkeypatch):
    now = time.monotonic

    def clock():
        return now() + (610 if list(host.root.glob("*.whl")) else 0)

    monkeypatch.setattr(time, "monotonic", clock)
    with pytest.raises(SystemExit) as error:
        host.launch()
    assert error.value.code == 48 and len(host.commands) == 1
    assert not host.root.exists()


def test_eof_before_timeout_handles_a_child_disappearing_during_termination(host, monkeypatch):
    """An installer may close its output and still not exit within the allotted time."""
    PopenClass = host.popen_class
    original = PopenClass.wait
    kill = os.killpg

    def wait(child, timeout=None):
        if timeout is not None and len(host.commands) == 2:
            raise subprocess.TimeoutExpired("redacted", timeout)
        return original(child, timeout=timeout)

    def disappeared(pid, sig):
        kill(pid, sig)
        raise ProcessLookupError

    monkeypatch.setattr(PopenClass, "wait", wait)
    monkeypatch.setattr(os, "killpg", disappeared)
    host.reply = "import os,time; os.close(1); os.close(2); time.sleep(8)"
    with pytest.raises(SystemExit) as error:
        host.launch()
    assert error.value.code == 48 and not host.root.exists()


@pytest.mark.parametrize("layout", [("other",), ("repair", "isolated"), ("../x",)])
def test_unknown_layout_is_rejected_before_any_writes(host, layout):
    with pytest.raises(SystemExit) as exc:
        host.launch(layout=layout)
    assert exc.value.code == 40 and not host.commands and not host.root.parent.exists()


def test_controller_and_installer_agree_on_immutable_qualified_paths(host):
    from chemrefine.worker_registry import Runtime

    host.launch()
    original = (host.root / ".ready").read_bytes()
    package = "2.0.0rc1"
    selected = Runtime(version=package, extra="pyscf", wheel=digest(APP))
    host.launch(layout=("isolated",), package=package)
    hosted = host.root.parent / selected.key
    assert (hosted / ".ready").read_text() == "pyscf"
    host.launch(layout=("isolated",), package=package)
    assert "reusing" in host.journal.read_text()
    host.launch(layout=("repair",), package=package)
    replaced = selected.model_copy(update={"generation": f"{host.token:024x}"})
    assert (host.root.parent / replaced.key / ".ready").read_text() == "pyscf"
    assert selected.key != replaced.key
    assert (hosted / ".ready").read_text() == "pyscf"
    assert (host.root / ".ready").read_bytes() == original
    assert sum("venv" in args for args, _ in host.commands) == 3
