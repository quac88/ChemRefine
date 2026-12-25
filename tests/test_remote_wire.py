"""Binary transfer validation, with malicious paths and malformed stream boundaries."""

from __future__ import annotations

import io
import json
import os

import pytest

from chemrefine import remote_wire as wire
from chemrefine.errors import WriteRefusedError


def test_relative_xdg_is_ignored(monkeypatch, tmp_path):
    monkeypatch.setenv("HOME", str(tmp_path))
    monkeypatch.setenv("XDG_STATE_HOME", "relative")
    assert wire.home("client") == tmp_path / ".local/state/chemrefine/remote/client"


@pytest.mark.parametrize(
    "entry",
    [
        ["/outside", 0],
        ["../escape", 0],
        ["dir/../escape", 0],
        ["dir/./x", 0],
        ["x\\y", 0],
        ["x\nz", 0],
        ["", 0],
        ["x", -1],
        ["x", True],
        ["x", wire.MAX_BYTES + 1],
        [1, 0],
        {},
        ["x"],
        [None, 1],
    ],
)
def test_path_and_size_attacks_are_refused(tmp_path, entry):
    incoming = io.BytesIO(json.dumps(entry).encode() + b"\n[]\n")
    with pytest.raises(ValueError):
        wire.unpack(incoming, tmp_path / "result", "")
    assert not (tmp_path / "escape").exists()


def test_stream_interruption_and_duplicate_name_are_refused(tmp_path):
    with pytest.raises(ValueError, match="Truncated"):
        wire.unpack(io.BytesIO(b'["f",10]\nabc'), tmp_path / "one", "")
    with pytest.raises(WriteRefusedError):
        wire.unpack(io.BytesIO(b'["f",0]\n["f",0]\n[]\n'), tmp_path / "two", "")


def test_sender_refuses_links_and_enforces_size_and_count_bounds(tmp_path, monkeypatch):
    root = tmp_path / "worker"
    root.mkdir()
    (root / "file").write_text("output")
    (root / "alias").symlink_to("file")
    with pytest.raises(ValueError, match="regular"):
        wire.pack(root)
    (root / "alias").unlink()
    monkeypatch.setattr(wire, "MAX_FILES", 0)
    with pytest.raises(ValueError, match="Too many"):
        wire.pack(root)
    monkeypatch.setattr(wire, "MAX_FILES", 1)
    monkeypatch.setattr(wire, "MAX_BYTES", 1)
    with pytest.raises(ValueError, match="size limit"):
        wire.pack(root)
    monkeypatch.setattr(wire, "MAX_BYTES", 10)
    real = os.fstat

    def changed(fd):
        info = real(fd)
        return os.stat_result((*info[:6], 100, *info[7:]))

    with monkeypatch.context() as patch:
        patch.setattr(os, "fstat", changed)
        with pytest.raises(ValueError, match="changed"):
            wire.pack(root)
