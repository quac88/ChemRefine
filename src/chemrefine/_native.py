"""Prefer the bundled Rust planner. A Python-only install needs no extra packages."""

from __future__ import annotations

from importlib import import_module
from importlib.util import find_spec
from pathlib import Path
from stat import S_ISREG
from typing import TYPE_CHECKING, cast

from chemrefine import __version__

if TYPE_CHECKING:
    from chemrefine._workflow import Planner

CONTRACT_VERSION = 5


def load() -> Planner | None:
    """Select once before any discard. Never search outside this installation."""
    try:
        binary = Path(__file__).with_name("_chemrefine_planner_test.abi3.so")
        # Inspect the installed file itself, without following a symlink.
        if not S_ISREG(binary.lstat().st_mode):
            return None
        name = "chemrefine._chemrefine_planner_test"
        spec = find_spec(name)
        if spec is None or spec.origin != str(binary):
            return None
        binding = import_module(name)
        if binding.__file__ != str(binary) or __version__ != binding.PACKAGE_VERSION:
            return None
        # A partial upgrade can leave both an older adapter and its matching
        # binary behind. Check against the executor before loading either adapter.
        if (
            type(binding.CONTRACT_VERSION) is not int
            or binding.CONTRACT_VERSION != CONTRACT_VERSION
        ):
            return None
        adapter = import_module("chemrefine._rust")
        if (
            type(adapter.CONTRACT_VERSION) is not int
            or adapter.CONTRACT_VERSION != CONTRACT_VERSION
        ):
            return None
        return cast("Planner", adapter.attach(binding))
    except (ImportError, OSError, AttributeError, TypeError, ValueError, RuntimeError):
        # A missing or incompatible wheel component is safe to decline here.
        # The executor never retries an action if a selected planner later fails.
        return None
