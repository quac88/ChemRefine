"""Drive installed ChemRefine in isolated processes across a wheel change.

Use record/compare with a shared reference directory for same-version builds.
Use interrupt/resume in a separate scratch directory, keeping that directory
through the reinstall and a second resume after changing installations again.
"""

# ruff: noqa: S101 -- executable regression tests
import argparse
import hashlib
import inspect
import json
import shlex
import sys
from pathlib import Path
from tempfile import TemporaryDirectory

import pytest

from chemrefine import __version__, _workflow, cache, recovery, slurm
from chemrefine.config import load_config
from chemrefine.engines.orca.engine import OrcaEngine
from chemrefine.errors import ChemRefineError
from chemrefine.recovery import Action

# Import the installed package first. Only add fixture helpers, never the source tree.
ROOT = Path(__file__).resolve().parents[2]
sys.path[:0] = [str(ROOT / "tests"), str(ROOT / "rust" / "parity")]

import replay  # noqa: E402
from replay_snapshot import snapshot  # noqa: E402
from test_e2e_replay import RUN_BATCH, check_recording  # noqa: E402


def _isolate(patch, home, expect):
    """Check the real planner selected for every action. Forbid live work."""
    patch.setenv("CHEMREFINE_HOME", str(home))
    patch.setenv("CUDA_VISIBLE_DEVICES", "")
    patch.setattr("chemrefine.slurm.dispatch.sbatch_available", lambda **kw: False)
    patch.setattr(RUN_BATCH, replay.forbid_run_batch)

    def forbidden(*args, **kwargs):
        raise AssertionError("unexpected scheduler submission")

    patch.setattr(slurm, "submit", forbidden)
    patch.setattr(slurm, "submit_array", forbidden)

    execute, for_plan = recovery.execute, _workflow.for_plan

    def checked(*args, **kwargs):
        seen = []

        def observe(plan):
            planner = for_plan(plan)
            seen.append(planner)
            return planner

        with patch.context() as spy:
            spy.setattr(_workflow, "for_plan", observe)
            try:
                return execute(*args, **kwargs)
            finally:
                assert len(seen) == 1, "expected one planner selection per action"
                selected = seen[0]
                if expect == "python":
                    assert selected is None, "unexpected native selection"
                else:
                    assert selected is not None, "native candidate fell back to Python"
                    assert type(selected).__module__.startswith("chemrefine.")
                    binding = selected.binding
                    assert __version__ == binding.PACKAGE_VERSION
                    assert inspect.isbuiltin(binding.plan_v1)
                    assert Path(binding.__file__).parent == Path(_workflow.__file__).parent

    patch.setattr(recovery, "execute", checked)


def _installed_files(case):
    """An ExtOpt wrapper must launch its own interpreter in each installation."""
    files = snapshot(case)
    launch = f"exec {shlex.quote(sys.executable)} -m ".encode()
    for script in case.output_dir.glob("*/*_extopt.sh"):
        raw = script.read_bytes()
        assert raw.count(launch) == 1, "ExtOpt does not invoke the installed interpreter"
        stable = raw.replace(launch, b"exec <python> -m ")
        files[str(script.relative_to(case.output_dir))] = hashlib.sha256(stable).hexdigest()
    return files


def _compare(directory, record):
    """Replay the full corpus against the installed distribution, comparing every batch."""
    reference = directory / "reference.json"
    actual = {}
    names = replay.recorded_cases()
    assert names, "no workflow recordings"
    for name in names:
        with TemporaryDirectory() as tmp, pytest.MonkeyPatch.context() as patch:
            run = check_recording(replay.recording(name), Path(tmp), patch)
            actual[name] = {
                "files": _installed_files(run.case),
                "batches": [
                    [
                        [str(out.relative_to(run.case.output_dir)), sid]
                        for _, out, sid in batch.files
                    ]
                    for batch in run.submitter.calls
                ],
                "survivors": [
                    [[s.id, s.parent_id, s.resolved_from] for s in outcome.state.structures]
                    for outcome in run.outcomes
                ],
            }
    if record:
        with reference.open("x", encoding="utf-8") as stream:
            json.dump(actual, stream, sort_keys=True)
    else:
        expected = json.loads(reference.read_bytes())
        assert expected.keys() == actual.keys(), "workflow roster changed"
        for name in names:
            for key, value in actual[name].items():
                assert value == expected[name][key], f"{name}: {key} changed"
    print(f"Checked {len(names)} recorded workflows")


def _finished(case, writer):
    """Only the final step's writer version may change after a patch upgrade."""
    files = snapshot(case)
    config = load_config(case.config_path)
    doc = config.step_dir(config.steps[-1]) / "_cache" / "step.json"
    raw = doc.read_bytes()
    field = f'"chemrefine_version":"{writer}"'.encode()
    assert raw.count(field) == 1, "unexpected cache writer"
    stable = raw.replace(field, b'"chemrefine_version":"<writer>"')
    files[str(doc.relative_to(case.output_dir))] = hashlib.sha256(stable).hexdigest()
    return files


def _interrupt(directory):
    """Leave one interrupted commit and one completed step with a pending failure."""
    archive = replay.recording("conformers")
    with TemporaryDirectory() as tmp, pytest.MonkeyPatch.context() as patch:
        baseline = check_recording(archive, Path(tmp), patch)
        expected = _finished(baseline.case, __version__)
    with (directory / "finished.json").open("x", encoding="utf-8") as stream:
        json.dump(expected, stream)

    save, parse = cache.save, OrcaEngine.parse

    def interrupt(**kwargs):
        if kwargs["step_cfg"].step == 3:
            raise InterruptedError("before final cache")
        save(**kwargs)

    def denied(engine, inputs, ctx):
        if ctx.step_cfg.step == 3:
            raise PermissionError(13, "unreadable output", str(inputs.files[0][1]))
        return parse(engine, inputs, ctx)

    for fault in ("commit", "ledger"):
        root = directory / fault
        root.mkdir()
        case = replay.extract_case(archive, root)
        config = load_config(case.config_path)
        final = config.step_dir(config.steps[-1])
        submitter = replay.ReplaySubmitter(case)
        with pytest.MonkeyPatch.context() as patch:
            patch.setattr(RUN_BATCH, submitter)
            if fault == "commit":
                patch.setattr(cache, "save", interrupt)
                with pytest.raises(InterruptedError, match="before final cache"):
                    recovery.execute(config, Action.RUN)
                assert cache.load_manifest(final) is not None and not cache.has_results(final)
            else:
                patch.setattr(OrcaEngine, "parse", denied)
                with pytest.raises(ChemRefineError, match="step 3 halted"):
                    recovery.execute(config, Action.RUN)
                replay.assert_halted(config, 3)
                assert cache.has_results(final)
        submitter.assert_replayed()


def _resume(directory):
    """Recover without submitting anything, then require a clean hit on repeat."""
    expected = json.loads((directory / "finished.json").read_bytes())
    for fault in ("commit", "ledger"):
        root = directory / fault
        case = replay.ReplayCase(root, root / "captured_outputs")
        config = load_config(case.config_path)
        final = config.step_dir(config.steps[-1])
        cached = cache.load(final)
        clean = cached is not None and not cache.load_failure_records(final)
        writer = cached.chemrefine_version if clean else __version__
        stable = [
            p for p in case.output_dir.glob("*/_cache/*") if clean or p.parent.parent != final
        ]
        stamps = {p: (p.stat().st_ino, p.stat().st_mtime_ns) for p in stable}
        assert recovery.execute(config, Action.RESUME) == 0
        assert not cache.load_failure_records(final)
        assert {p: (p.stat().st_ino, p.stat().st_mtime_ns) for p in stable} == stamps
        assert _finished(case, writer) == expected, f"{fault}: recovery changed results"


def main():
    if not __debug__:
        raise RuntimeError("replay checks require assertions")
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("operation", choices=("record", "compare", "interrupt", "resume"))
    parser.add_argument("directory", type=Path)
    parser.add_argument("--expect", required=True, choices=("python", "rust"))
    args = parser.parse_args()
    directory = args.directory.resolve()
    directory.mkdir(parents=True, exist_ok=True)
    with TemporaryDirectory() as home, pytest.MonkeyPatch.context() as patch:
        _isolate(patch, home, args.expect)
        if args.operation == "interrupt":
            _interrupt(directory)
        elif args.operation == "resume":
            _resume(directory)
        else:
            _compare(directory, args.operation == "record")
    print(f"{args.operation} passed with {args.expect} planner, ChemRefine {__version__}")


if __name__ == "__main__":
    main()
