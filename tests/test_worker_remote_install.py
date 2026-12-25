"""Exercise the literal on-host program, with no network, package installs or Slurm."""

from __future__ import annotations

import hashlib
import io
import json
import os
import runpy
import subprocess
import sys
import time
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

    def process(args, **kwargs):
        state.commands.append((args, kwargs["env"].get("PIP_CONFIG_FILE")))
        if "venv" in args:
            (root / "bin").mkdir()
            (root / "bin/python").touch()
        code = state.reply if "install" in args else "pass"
        return popen([sys.executable, "-I", "-B", "-c", code], **kwargs)

    monkeypatch.setattr(subprocess, "Popen", process)

    def launch(*, data=APP, entry=None, content=CONTENTS, extra="pyscf"):
        state.token += 1
        attempt = f"{state.token:024x}"
        proof = "-"
        if entry is not None:
            header = (
                json.dumps([f"{sys.version_info.major}.{sys.version_info.minor}", [entry]]).encode()
                + b"\n"
            )
            proof = digest(header)
            data += header + content
        state.journal = base / "worker-logs" / (attempt + ".jsonl")
        monkeypatch.setattr(sys, "stdin", SimpleNamespace(buffer=io.BytesIO(data)))
        monkeypatch.setattr(
            sys,
            "argv",
            [str(SCRIPT), __version__, digest(APP), extra, "10", attempt, str(len(APP)), proof],
        )
        runpy.run_path(str(SCRIPT), run_name="__main__")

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
    assert exc.value.code in (40, 51) and not host.commands
    assert not host.root.exists() and not (tmp_path / "evil.whl").exists()
    assert "failure" in host.journal.read_text()


@pytest.mark.skipif(
    sys.version_info[:2] not in {(3, 11), (3, 12)} or os.uname().machine != "x86_64"
    if hasattr(os, "uname")
    else True,
    reason="Pinned ABIs only",
)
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
    host.root.mkdir()
    protected = host.root / "existing"
    protected.touch()
    with pytest.raises(SystemExit) as error:
        host.launch()
    assert error.value.code == 43 and protected.exists()


def test_bad_worker_payload_never_runs_pip(host):
    with pytest.raises(SystemExit) as error:
        host.launch(data=b"invalid")
    assert error.value.code == 40 and not host.commands
