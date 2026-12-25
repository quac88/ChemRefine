"""Check the private commit contract and refuse unauthorized changes to a real ledger."""

# ruff: noqa: S101 -- pytest assertions
from itertools import product

import _chemrefine_planner_test as native
import pytest
from native_planner import rust_planner
from recovery_cases import _start

from chemrefine import cache, pipeline, recovery
from chemrefine.errors import ChemRefineError
from chemrefine.recovery import Action


@pytest.mark.parametrize(
    ("failures", "merged", "cleanup"),
    [(0, None, "clear"), (2, None, "replace"), (2, 2, "keep"), (2, 3, "replace")],
)
def test_only_successful_prefixes_can_authorize_cleanup(failures, merged, cleanup):
    writes = ("prepare", "arrays", "metadata")
    if merged is not None:
        writes = ("merge", *writes)
    for length in range(5):
        for prefix in product(("merge", "prepare", "arrays", "metadata"), repeat=length):
            if prefix == writes[:length]:
                assert native.commit_v3(failures, merged, prefix) == (*writes, cleanup)[length]
            else:
                with pytest.raises(ValueError):
                    native.commit_v3(failures, merged, prefix)


@pytest.mark.parametrize(
    "args",
    [
        (True, None, ()),
        (1, True, ()),
        (1, 1, []),
        (1, None, (True,)),
        (-1, None, ()),
        (1, -1, ()),
        (2, 1, ()),
        (0, 0, ()),
        (1, 1, ("merge", "prepare", "arrays", "metadata", "clear")),
        (1, None, ("clear",)),
    ],
)
def test_invalid_observations_are_rejected(args):
    with pytest.raises((ValueError, TypeError, OverflowError)):
        native.commit_v3(*args)


@pytest.mark.parametrize("fault", ["save-skipped", "early-clear", "late-keep", "binding-error"])
def test_a_faulty_commit_cannot_forget_a_repaired_row(tmp_path, monkeypatch, fault):
    missing = {"1"}
    case, config, step, jobs = _start(tmp_path / "run", monkeypatch, missing=missing)
    missing.clear()
    ledger = cache.failed_jobs_path(step)
    before = ledger.read_bytes()
    commit = native.commit_v3

    def incorrect(failures, merged, completed):
        if fault == "early-clear":
            return "clear"
        if completed == ("prepare", "arrays", "metadata"):
            if fault == "binding-error":
                raise ValueError("binding failed after cache save")
            return "keep"
        return commit(failures, merged, completed)

    with monkeypatch.context() as patch, rust_planner():
        if fault == "save-skipped":
            # Simulate a regression where save returns without committing anything.
            patch.setattr(cache, "save", lambda **kwargs: None)
        else:
            patch.setattr(native, "commit_v3", incorrect)
        with pytest.raises(ChemRefineError, match=r"workflow planner .*Commit"):
            recovery.execute(config, Action.RESUME)
    assert ledger.read_bytes() == before
    assert not (case.output_dir / pipeline.RUN_LOCK_NAME).exists()
    assert jobs == ["1"]
    committed = fault in {"late-keep", "binding-error"}
    assert len(cache.load(step).results.structures) == (3 if committed else 2)
    # Re-read the finished output on the next invocation. No automatic replay.
    assert recovery.execute(config, Action.RESUME) == 0
    assert not ledger.exists()
    assert len(cache.load(step).results.structures) == 3
    with rust_planner():
        assert recovery.execute(config, Action.RESUME) == 0
    assert jobs == ["1"]
