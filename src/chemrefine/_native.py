"""Prefer the bundled Rust planner. A Python-only install needs no extra packages."""

from __future__ import annotations

import csv
import hashlib
from base64 import urlsafe_b64encode
from importlib import import_module
from importlib.util import find_spec
from pathlib import Path
from stat import S_ISREG
from typing import TYPE_CHECKING, cast

from chemrefine import __version__

if TYPE_CHECKING:
    from chemrefine._workflow import Planner

CONTRACT_VERSION = 8


def _intact(binary: Path, adapter: Path) -> bool:
    """Reject incomplete wheel installs before the dynamic loader can map a partial ELF."""
    if not S_ISREG(binary.lstat().st_mode) or not S_ISREG(adapter.lstat().st_mode):
        return False
    # Only the platform wheel owns these files. A same-version Python wheel can
    # leave both behind during an interrupted replacement.
    record = binary.parent.parent / f"chemrefine-{__version__}.dist-info" / "RECORD"
    with record.open(encoding="utf-8", newline="") as stream:
        entries = {name: (digest, size) for name, digest, size in csv.reader(stream)}
    for path in (binary, adapter):
        digest, size = entries.get(f"chemrefine/{path.name}", ("", ""))
        if size != str(path.lstat().st_size):
            return False
        with path.open("rb") as data:
            actual = hashlib.file_digest(data, "sha256").digest()
        if digest != "sha256=" + urlsafe_b64encode(actual).rstrip(b"=").decode("ascii"):
            return False
    return True


def load() -> Planner | None:
    """Select once before any discard. Never search outside this installation."""
    try:
        binary = Path(__file__).with_name("_chemrefine_planner_test.abi3.so")
        source = binary.with_name("_rust.py")
        if not _intact(binary, source):
            return None
        name = "chemrefine._chemrefine_planner_test"
        spec = find_spec(name)
        if spec is None or spec.origin != str(binary):
            return None
        spec = find_spec("chemrefine._rust")
        if spec is None or spec.origin != str(source):
            return None
        binding = import_module(name)
        if binding.__file__ != str(binary) or __version__ != binding.PACKAGE_VERSION:
            return None
        # A partial upgrade can leave both an older adapter and its matching
        # binary behind. Check against the executor before loading the adapter.
        if (
            type(binding.CONTRACT_VERSION) is not int
            or binding.CONTRACT_VERSION != CONTRACT_VERSION
        ):
            return None
        adapter = import_module("chemrefine._rust")
        if (
            adapter.__file__ != str(source)
            or type(adapter.CONTRACT_VERSION) is not int
            or adapter.CONTRACT_VERSION != CONTRACT_VERSION
        ):
            return None
        return cast("Planner", adapter.attach(binding))
    except (
        ImportError,
        OSError,
        AttributeError,
        TypeError,
        ValueError,
        RuntimeError,
        SyntaxError,
        EOFError,
        csv.Error,
    ):
        # A missing or incompatible wheel component is safe to decline here.
        # The executor never retries an action if a selected planner later fails.
        return None
