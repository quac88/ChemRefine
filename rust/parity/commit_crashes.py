"""Stop a driver without unwinding its lock, then recover with the opposite planner."""

# ruff: noqa: S101 -- pytest assertions
import json
import multiprocessing
import os
from contextlib import nullcontext

import pytest
import replay
from fake_engine import FakeEngine
from native_planner import rust_planner
from recovery_cases import _start
from replay_snapshot import snapshot

from chemrefine import _workflow, cache, pipeline, recovery
from chemrefine.errors import CacheError
from chemrefine.recovery import Action

_CRASH = 73


def _interrupt(config, native, mixed, boundary):
    """Repair row 1, optionally lose row 2, and exit immediately after a real write."""
    assert multiprocessing.parent_process() is not None
    step = config.step_dir(config.steps[0])
    submit = FakeEngine.submit
    write = cache.write_tree_file
    clear = cache.clear_failed_jobs
    jobs = []
    effects = []

    def repair(engine, inputs, ctx):
        batch = submit(engine, inputs, ctx)
        for _, out, sid in inputs.files:
            jobs.append(sid)
            if sid == "2":
                out.unlink()
        return batch

    def checkpoint(effect):
        effects.append(effect)
        if effect == boundary:
            expected = (
                ["grow", "arrays", "metadata", "prune"]
                if mixed
                else ["arrays", "metadata", "clear"]
            )
            assert effects == expected[: expected.index(boundary) + 1]
            assert jobs == (["1", "2"] if mixed else ["1"])
            assert _workflow.candidate.get() is planner
            if native:
                assert planner.actions == ["resume"]
                # Preparation is the only authorization without a file write.
                prepared = int(boundary != "grow")
                assert planner.decisions.count("commit") == len(effects) + prepared
            os._exit(_CRASH)  # No finally, context manager cleanup or lock release.

    def written(path, *args, **kwargs):
        write(path, *args, **kwargs)
        if path == cache.failed_jobs_path(step):
            checkpoint("prune" if "grow" in effects else "grow")
        elif path.name == "arrays.npz":
            checkpoint("arrays")
        elif path.name == "step.json":
            checkpoint("metadata")

    def cleared(directory):
        clear(directory)
        checkpoint("clear")

    with (
        pytest.MonkeyPatch.context() as patch,
        rust_planner() if native else nullcontext() as planner,
    ):
        # Spawn does not inherit the parent's offline pytest fixture.
        patch.setattr("chemrefine.engines._execution.run_batch", replay.forbid_run_batch)
        patch.setattr("chemrefine.slurm.dispatch.sbatch_available", lambda **kw: False)
        patch.setattr(FakeEngine, "submit", repair)
        patch.setattr(cache, "write_tree_file", written)
        patch.setattr(cache, "clear_failed_jobs", cleared)
        recovery.execute(config, Action.RESUME)


def _stamps(step):
    return {
        path: (path.stat().st_ino, path.stat().st_mtime_ns) for path in (step / "_cache").iterdir()
    }


def _recover(root, native, mixed, boundary):
    missing = {"1"}
    with pytest.MonkeyPatch.context() as patch:
        case, config, step, jobs = _start(root, patch, missing=missing)
        missing.clear()
        if mixed:
            (step / "2" / "step1_2.out").unlink()

        # Spawn with a clean interpreter, including on threaded Python builds.
        proc = multiprocessing.get_context("spawn").Process(
            target=_interrupt, args=(config, native, mixed, boundary)
        )
        proc.start()
        proc.join(timeout=60)
        if proc.is_alive():
            proc.kill()
            proc.join()
            pytest.fail("driver did not reach the selected write")
        assert proc.exitcode == _CRASH
        lock = case.output_dir / pipeline.RUN_LOCK_NAME
        assert json.loads(lock.read_bytes())["pid"] == proc.pid
        partial = snapshot(case)
        del partial[pipeline.RUN_LOCK_NAME]  # The owner and timestamp differ by process.
        failed = [r.structure_id for r in cache.load_failure_records(step)]
        if boundary == "clear":
            assert not cache.failed_jobs_path(step).exists()
        elif boundary == "prune":
            assert failed == ["2"]
        else:
            assert failed == (["1", "2"] if mixed else ["1"])

        if boundary == "arrays":
            with pytest.raises(CacheError, match="different saves"):
                cache.load(step)
        else:
            rows = [s.id for s in cache.load(step).results.structures]
            if boundary == "grow":
                assert rows == ["0", "2"]
            else:
                assert rows == (["0", "1"] if mixed else ["0", "1", "2"])

        # The new driver must recover the stale lock on its own. Only the still
        # missing output may run. Return to the first planner for a clean hit.
        stamps = _stamps(step) if boundary == "clear" else None
        recovered = None
        for use_rust in (not native, native):
            with rust_planner() if use_rust else nullcontext() as planner:
                assert recovery.execute(config, Action.RESUME) == 0
                if planner:
                    assert planner.actions == ["resume"]
                    assert ("commit" in planner.decisions) == (stamps is None)
            assert not lock.exists()
            assert jobs == (["2"] if mixed else [])
            assert not cache.load_failure_records(step)
            assert [s.id for s in cache.load(step).results.structures] == ["0", "1", "2"]
            current = snapshot(case)
            if stamps is not None:
                assert _stamps(step) == stamps
            if recovered is not None:
                assert current == recovered
            recovered = current
            stamps = _stamps(step)
    return partial, recovered


@pytest.mark.parametrize(
    ("mixed", "boundary"),
    [(True, phase) for phase in ("grow", "arrays", "metadata", "prune")]
    + [(False, phase) for phase in ("arrays", "metadata", "clear")],
)
def test_cross_planner_process_crash(tmp_path, mixed, boundary):
    """Both the interrupted tree and the final results must match in either direction."""
    reference = _recover(tmp_path / "python", False, mixed, boundary)
    assert _recover(tmp_path / "rust", True, mixed, boundary) == reference
