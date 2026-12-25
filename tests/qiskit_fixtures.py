"""Fixtures used only by the Qiskit engine's numerical contracts."""

import multiprocessing
from concurrent.futures import ProcessPoolExecutor
from functools import partial

import pytest


@pytest.fixture
def qiskit_spawn_pool(monkeypatch: pytest.MonkeyPatch) -> None:
    """Exercise serialization without forking a parent already running JAX threads."""
    parallel = pytest.importorskip("qiskit.utils.parallel")
    monkeypatch.setattr(
        parallel,
        "ProcessPoolExecutor",
        partial(ProcessPoolExecutor, mp_context=multiprocessing.get_context("spawn")),
    )
