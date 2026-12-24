"""Interrupt both planners at the real cache renames and compare every surviving file."""

# ruff: noqa: S101 -- pytest assertions
import errno
from pathlib import Path

import pytest
import replay
from ase import Atoms
from fake_engine import FakeEngine
from native_planner import NativePlanner
from replay_snapshot import snapshot

from chemrefine import _decisions, cache, lifecycle, step
from chemrefine.config import Config, StepConfig
from chemrefine.errors import OutputTreeError
from chemrefine.state import (
    Failure,
    FailureKind,
    FailureRecord,
    PipelineState,
    StepResults,
    Structure,
)

_SAVE = ("prepare", "arrays", "metadata")
_ORDER = {
    "clean": (*_SAVE, "clear"),
    "first": ("read", "merge", *_SAVE),
    "unchanged": ("read", "merge", *_SAVE),
    "mixed": ("read", "merge", *_SAVE, "replace"),
    "damaged": ("read", *_SAVE, "replace"),
    "denied": ("read", *_SAVE, "replace"),
}


def _watch(patch, ledger, events, fault, *, denied):
    """Raise inside the real I/O error boundary, including after an effective rename."""
    rename, remove = Path.replace, Path.unlink
    read, policy = Path.read_text, lifecycle.apply_failure_policy

    def checkpoint(when, name):
        if fault == f"{when}-{name}":
            if name == "prepare":
                raise InterruptedError(fault)
            raise OSError(errno.ENOSPC, fault)

    def perform(name, operation, *args, **kwargs):
        checkpoint("before", name)
        result = operation(*args, **kwargs)
        events.append(name)
        checkpoint("after", name)
        return result

    def replace(source, target):
        stages = {
            ledger: "replace" if "metadata" in events else "merge",
            ledger.with_name("arrays.npz"): "arrays",
            ledger.with_name("step.json"): "metadata",
        }
        return perform(stages[target], rename, source, target)

    def unlink(path, **kwargs):
        if path == ledger:
            return perform("clear", remove, path, **kwargs)
        return remove(path, **kwargs)  # atomic_write cleans its temporary file

    def load(path, *args, **kwargs):
        if path == ledger:
            events.append("read")
            if denied:
                raise PermissionError(errno.EACCES, "ledger cannot be read", str(path))
        return read(path, *args, **kwargs)

    patch.setattr(Path, "replace", replace)
    patch.setattr(Path, "unlink", unlink)
    patch.setattr(Path, "read_text", load)
    patch.setattr(
        lifecycle, "apply_failure_policy", lambda *args: perform("prepare", policy, *args)
    )


def _trace_commit(patch, planner, events, decisions):
    """Each native call must acknowledge exactly the operations that already returned."""
    commit = planner.binding.commit_v3

    def observe(failures, merged, completed):
        assert completed == tuple(name for name in events if name != "read")
        answer = commit(failures, merged, completed)
        decisions.append((failures, merged, answer))
        return answer

    patch.setattr(planner.binding, "commit_v3", observe)


def _exercise(root, scenario, policy, fault, planner):
    case = replay.ReplayCase(root, root / "unused")
    cfg = StepConfig(step=1, engine="fake", operation="opt_sp", on_failure=policy)
    config = Config(output_dir=case.output_dir, steps=[cfg])

    def row(i, offset):
        value = float(i + offset)
        return Structure(str(i), Atoms("H", positions=[[value, 0, 0]]), energy_hartree=-value)

    parents = PipelineState(tuple(row(i, 20) for i in range(4)))
    ctx = step.build_context(config, cfg, parents, FakeEngine())
    key = cache.StepKey.of(cfg, parents.structures, None)
    ledger = cache.failed_jobs_path(ctx.step_dir)
    successes = [row(1, 1), row(0, 1)]
    failures = [
        Failure("2", FailureKind.NOT_CONVERGED, row(2, 1)),
        Failure("3", FailureKind.MISSING_OUTPUT, None),
    ]
    if scenario == "clean":
        successes.extend([row(3, 1), row(2, 1)])
        failures = []
    current = [FailureRecord.of(f) for f in failures]
    # Row 1 is repaired, 2 failed differently, and 3 failed for the first time.
    earlier = [FailureRecord.of(Failure(i, FailureKind.FAILED, None)) for i in ("1", "2")]
    if scenario == "unchanged":
        earlier = current
    if scenario != "first":
        # Same key, different coordinates. A torn pair must never look like a cache hit.
        missing = {r.structure_id for r in earlier}
        old = tuple(row(i, 10) for i in range(4) if str(i) not in missing)
        cache.save(
            step_cfg=cfg.model_copy(update={"on_failure": "stop"}),
            key=key,
            results=StepResults(old),
            step_dir=ctx.step_dir,
            chemrefine_version="prior",
        )
        if scenario == "damaged":
            ledger.write_bytes(b"[{")
        else:
            cache.save_failure_records(ctx.step_dir, earlier)
    else:
        earlier = []

    events, decisions = [], []
    error = None
    with (
        pytest.MonkeyPatch.context() as patch,
        _decisions.using(planner.recovery if planner else None),
    ):
        _watch(patch, ledger, events, fault, denied=scenario == "denied")
        if planner:
            _trace_commit(patch, planner, events, decisions)
        if fault:
            expected = InterruptedError if fault.endswith("-prepare") else OutputTreeError
            with pytest.raises(expected, match=fault) as caught:
                lifecycle.finalize(ctx, cfg, key, successes, failures)
            exc = caught.value
            error = (
                type(exc),
                getattr(exc, "exit_code", None),
                str(exc).replace(str(root), "<root>"),
            )
        else:
            result = lifecycle.finalize(ctx, cfg, key, successes, failures)
            if planner:
                assert "commit" in planner.decisions

    # A failure after the rename leaves the new bytes, but the operation has
    # not returned. Neither fault permits the next authorization from Rust.
    order = _ORDER[scenario]
    requested = (*order, "keep") if order[-1] == "metadata" else order
    if fault:
        when, name = fault.split("-")
        requested = order[: order.index(name) + 1]
        order = order[: order.index(name) + (when == "after")]
    if planner:
        merged = {"first": 2, "unchanged": 2, "mixed": 3}.get(scenario)
        assert decisions == [(len(current), merged, op) for op in requested if op != "read"]
    assert tuple(events) == order
    assert not list(ctx.step_dir.rglob("*.part"))
    if "clear" in events:
        assert not ledger.exists()
    elif scenario == "damaged" and "replace" not in events:
        assert ledger.read_bytes() == b"[{"
    else:
        owed = earlier
        if "replace" in events:
            owed = current
        elif "merge" in events:
            owed = earlier[:1] + current if scenario == "mixed" else current
        assert cache.load_failure_records(ctx.step_dir) == owed

    saved = cache.load_if_valid(key=key, step_dir=ctx.step_dir)
    if "metadata" in events:
        assert saved is not None
        expected = [("0", -1), ("1", -2)]
        if scenario == "clean":
            expected.extend([("2", -3), ("3", -4)])
        elif policy == "best":
            expected.extend([("2", -3), ("3", None)])
        assert [(s.id, s.energy_hartree) for s in saved.results.structures] == expected
        if not fault:
            assert [(s.id, s.energy_hartree) for s in result.structures] == expected
    elif "arrays" in events or scenario == "first":
        assert saved is None
    else:
        assert saved is not None and saved.chemrefine_version == "prior"
    return error, snapshot(case)


@pytest.mark.parametrize("policy", ["stop", "skip", "best"])
@pytest.mark.parametrize(
    ("scenario", "fault"),
    [
        (scenario, fault)
        for scenario, stages in _ORDER.items()
        for fault in [
            None,
            *(f"{when}-{s}" for s in stages if s != "read" for when in ("before", "after")),
        ]
    ],
)
def test_commit_survives_refused_writes(tmp_path, scenario, policy, fault):
    expected = _exercise(tmp_path / "python", scenario, policy, fault, None)
    assert _exercise(tmp_path / "rust", scenario, policy, fault, NativePlanner()) == expected
