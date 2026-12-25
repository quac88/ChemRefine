"""Run the private planner boundary with the ordinary Python test dependencies."""

import hashlib
from base64 import urlsafe_b64encode
from concurrent.futures import ThreadPoolExecutor
from contextlib import contextmanager
from pathlib import Path
from threading import Barrier
from unittest.mock import Mock, call

import pytest
from ase import Atoms

from chemrefine import _integrity, _ownership, _workflow, cache, io, pipeline, recovery
from chemrefine.config import Config, StepConfig
from chemrefine.errors import CacheError, ChemRefineError
from chemrefine.recovery import Action
from chemrefine.step import RunPlan, StepMode


def _config(root: Path) -> Config:
    seed = root / "seed.xyz"
    io.write_single_xyz(Atoms("H"), seed)
    return Config(
        input=seed,
        output_dir=root / "outputs",
        steps=[
            StepConfig(step=i, name=name, engine="fake", operation="opt_sp")
            for i, name in enumerate(("screen", "refine"), start=1)
        ],
    )


@contextmanager
def _candidate(dispatch: _workflow.Dispatch):
    planner = Mock(spec=_workflow.Planner)
    planner.recovery = None
    planner.prepare.return_value = dispatch
    planner.may_submit.side_effect = StepMode.may_submit
    planner.ordinary.side_effect = StepMode.runs_through_run_step
    planner.best_effort.side_effect = lambda step, last: RunPlan(stop_after=last).best_effort(step)
    planner.stop_after_summary.return_value = False
    token = _workflow.candidate.set(planner)
    try:
        yield planner
    finally:
        _workflow.candidate.reset(token)


def test_named_rerun_uses_the_candidate_for_the_whole_pipeline(tmp_path):
    config = _config(tmp_path)
    recovery.execute(config, Action.RUN)
    plan = RunPlan()
    with _candidate(_workflow.Dispatch((2,), plan)) as planner:
        assert recovery.execute(config, Action.RERUN, "refine") == 0
    planner.prepare.assert_called_once_with((1, 2), "rerun", 2)
    assert planner.may_submit.call_args_list == [call(StepMode.RESUME)] * 2
    assert planner.best_effort.call_args_list == [call(1, None), call(2, None)]
    assert planner.ordinary.call_args_list == [call(StepMode.RESUME)] * 2
    assert planner.stop_after_summary.call_args_list == [
        call(config, step, StepMode.RESUME, True) for step in config.steps
    ]
    first, second = (config.step_dir(step) / "0" / "attempt1" for step in config.steps)
    assert not first.exists()
    assert second.is_dir()
    assert _workflow.for_plan(plan) is None


@pytest.mark.parametrize(
    ("action", "target", "discard", "plan"),
    [
        (Action.RERUN, 2, (1,), RunPlan()),
        (Action.RUN, None, (1, 2), RunPlan()),
        (Action.REBUILD_CACHE, 1, (), RunPlan(default=StepMode.EXECUTE)),
        (
            Action.RERUN_ERRORS,
            1,
            (),
            RunPlan(StepMode.CACHE_ONLY, {2: StepMode.RESUME, 1: StepMode.RESUME}),
        ),
    ],
)
def test_plan_mismatch_precedes_every_discard_and_submission(
    tmp_path, monkeypatch, action, target, discard, plan
):
    config = _config(tmp_path)
    monkeypatch.setattr(recovery, "invalidate_step", lambda *_: pytest.fail("discarded work"))
    monkeypatch.setattr(pipeline, "run", lambda *_: pytest.fail("entered pipeline"))
    with (
        _candidate(_workflow.Dispatch(discard, plan)),
        pytest.raises(ChemRefineError, match="planner disagrees"),
    ):
        recovery.execute(config, action, target)


def test_executor_obeys_the_candidate_stop_instead_of_only_observing_it(tmp_path):
    """A forced early stop distinguishes execution from a second shadow comparison."""
    config = _config(tmp_path)
    with _candidate(_workflow.Dispatch((), RunPlan())) as planner:
        planner.stop_after_summary.return_value = True
        assert recovery.execute(config, Action.RESUME) == 0
    first, second = map(config.step_dir, config.steps)
    assert cache.has_results(first)
    assert not cache.has_results(second)


def test_failing_inner_run_restores_the_outer_selection(tmp_path):
    config = _config(tmp_path)
    outer, inner = RunPlan(), RunPlan()
    with _candidate(_workflow.Dispatch((), outer)) as enclosing, _workflow.bind(outer, enclosing):
        # An equal plan passed directly must not inherit the enclosing planner.
        assert len(pipeline.run(config, RunPlan())) == 2
        enclosing.may_submit.assert_not_called()
        with _candidate(_workflow.Dispatch((), inner)) as planner:
            planner.stop_after_summary.side_effect = RuntimeError("planner fault")
            with pytest.raises(RuntimeError, match="planner fault"):
                recovery.execute(config, Action.RESUME)
        assert _workflow.for_plan(outer) is enclosing
        assert _workflow.for_plan(inner) is None
    assert _workflow.for_plan(outer) is None
    assert all(outcome.cache_hit for outcome in pipeline.run(config, inner))
    planner.stop_after_summary.assert_called_once()


def test_concurrent_bindings_are_local_even_for_the_same_plan():
    plan = RunPlan()
    both_bound = Barrier(2, timeout=10)

    def check_binding():
        with _candidate(_workflow.Dispatch((), plan)) as planner, _workflow.bind(plan, planner):
            both_bound.wait()
            isolated = _workflow.candidate.get() is _workflow.for_plan(plan) is planner
            both_bound.wait()
            assert isolated

    with ThreadPoolExecutor(max_workers=2) as pool:
        futures = [pool.submit(check_binding) for _ in range(2)]
        for future in futures:
            future.result()


def _known_hit(fact):
    """Supply the independent observations expected on this two-step fake cache hit."""
    if isinstance(fact, _ownership.LockMatch):
        return True
    if isinstance(fact, _integrity.Dependencies):
        if fact.scope == "row":
            return (
                "format",
                "engine",
                "operation",
                "template_digest",
                "charge",
                "multiplicity",
                "engine_options",
                "parent_digest",
            )
        assert fact.scope == "step"
        return ("format", "step", "rows", "resolution")
    if isinstance(fact, _integrity.Component):
        return True
    raise AssertionError(fact)


@pytest.mark.parametrize(
    "answer", [1, False, "repair", ValueError("test failure"), CacheError("bad")]
)
def test_bad_candidate_cannot_turn_a_cache_hit_into_new_work(tmp_path, answer):
    """In particular, a conversion error during a sidecar check is not a corrupt cache."""
    from chemrefine import _decisions, execution
    from chemrefine.execution_history import history

    config = _config(tmp_path)
    recovery.execute(config, Action.RUN)

    def outputs():
        return {
            p: p.read_bytes()
            for p in config.output_dir.rglob("*")
            if p.is_file() and p != config.output_dir / execution.DATABASE
        }

    before = outputs()
    (original,) = history(config)["runs"]

    def disagree(observation):
        if not isinstance(observation, _decisions.Identity):
            return _known_hit(observation)
        assert observation.source == "sidecar"
        if isinstance(answer, Exception):
            raise answer
        return answer

    with _candidate(_workflow.Dispatch((), RunPlan())) as planner:
        planner.recovery = disagree
        with pytest.raises(ChemRefineError, match=r"workflow planner .*Identity"):
            recovery.execute(config, Action.RESUME)
    assert outputs() == before
    # Only the new invocation is recorded. No submission or previous run changed.
    report = history(config)
    failed, previous = report["runs"]
    assert previous == original and not report["pending"]
    assert (failed["action"], failed["status"], failed["attempt_count"]) == ("resume", "failed", 0)
    assert all(result.cache_hit for result in pipeline.run(config))


def test_recovery_selection_is_restored_after_nested_runs(tmp_path):
    """A direct call inside a trial must still use the ordinary Python policy."""
    from chemrefine import _decisions, _handoff

    config = _config(tmp_path)
    recovery.execute(config, Action.RUN)
    observations = []

    def serve(fact):
        observations.append(fact)
        if isinstance(fact, _decisions.Identity):
            return True
        if isinstance(fact, _decisions.Scientific):
            return fact.offsets()
        if isinstance(fact, _decisions.Measurements):
            return True
        if isinstance(fact, _handoff.Parents):
            return "unverified"
        if isinstance(fact, _handoff.Selection):
            return [list(range(len(fact.members)))], []
        if isinstance(fact, _decisions.Ranking):
            assert fact.kind == "electronic"
            return "energy_hartree"
        if isinstance(fact, _decisions.Cache):
            return "serve"
        return _known_hit(fact)

    with _decisions.using(serve):
        assert all(result.cache_hit for result in pipeline.run(config))
        assert not observations
        with _candidate(_workflow.Dispatch((), RunPlan())) as planner:
            planner.recovery = serve
            assert recovery.execute(config, Action.RESUME) == 0
        assert _decisions.choose(_decisions.Identity("fingerprint", "x", "x"), True)
    assert sum(isinstance(f, _decisions.Scientific) for f in observations) == 2
    assert sum(isinstance(f, (_decisions.Identity, _decisions.Cache)) for f in observations) == 7
    assert not _decisions.choose(_decisions.Identity("fingerprint", "x", "z"), False)


@pytest.mark.parametrize("fallback", [True, False])
def test_installed_selection_is_pinned_through_nested_calls_and_resets(monkeypatch, fallback):
    """Resolve once, including a missing binding. Reconsider after a failed action."""
    from chemrefine import _native

    first = None if fallback else Mock(spec=_workflow.Planner)
    second = Mock(spec=_workflow.Planner)
    load = Mock(side_effect=[first, second])
    monkeypatch.setattr(_native, "load", load)
    with pytest.raises(RuntimeError, match="stop"), _workflow.selection(), _workflow.selection():
        assert _workflow.candidate.get() is first
        load.assert_called_once_with()
        raise RuntimeError("stop")
    assert _workflow.candidate.get() is None
    with _workflow.selection():
        assert _workflow.candidate.get() is second
    assert _workflow.candidate.get() is None
    assert load.call_count == 2


@pytest.fixture
def planner_files(tmp_path, monkeypatch):
    """Model the two native wheel files and their installed RECORD entries."""
    from chemrefine import __version__, _native

    package = tmp_path / "chemrefine"
    package.mkdir()
    binary = package / "_chemrefine_planner_test.abi3.so"
    source = package / "_rust.py"
    monkeypatch.setattr(_native, "__file__", str(package / "_native.py"))
    record = tmp_path / f"chemrefine-{__version__}.dist-info" / "RECORD"
    record.parent.mkdir()
    entries = ["chemrefine/__init__.py,,"]
    for path in (binary, source):
        data = path.name.encode()
        path.write_bytes(data)
        digest = urlsafe_b64encode(hashlib.sha256(data).digest()).decode().rstrip("=")
        entries.append(f"chemrefine/{path.name},sha256={digest},{len(data)}")
    record.write_text("\n".join(entries), encoding="utf-8")
    return binary, source, record


@pytest.mark.parametrize(
    "fault",
    [
        "absent",
        "symlink",
        "adapter-symlink",
        "missing-record",
        "malformed-record",
        "pure-record",
        "truncated-binary",
        "changed-binary",
        "changed-adapter",
    ],
)
def test_incomplete_wheel_falls_back_before_import(planner_files, tmp_path, monkeypatch, fault):
    """A truncated shared object may crash the process during import."""
    from chemrefine import _native

    binary, source, record = planner_files
    if fault == "absent":
        binary.unlink()
    elif fault in ("symlink", "adapter-symlink"):
        path = binary if fault == "symlink" else source
        external = path.rename(tmp_path / "external")
        path.symlink_to(external)
    elif fault == "missing-record":
        record.unlink()
    elif fault == "malformed-record":
        record.write_text("unfinished,", encoding="utf-8")
    elif fault == "pure-record":
        record.write_text("chemrefine/__init__.py,,", encoding="utf-8")
    elif fault == "truncated-binary":
        binary.write_bytes(binary.read_bytes()[:5])
    else:
        path = binary if fault == "changed-binary" else source
        path.write_bytes(path.read_bytes()[::-1])

    monkeypatch.setattr(_native, "find_spec", lambda *_: pytest.fail("looked up a broken wheel"))
    monkeypatch.setattr(_native, "import_module", lambda *_: pytest.fail("imported a broken wheel"))
    assert _native.load() is None


@pytest.mark.parametrize(
    "fault",
    [
        None,
        "no-spec",
        "wrong-adapter-origin",
        "wrong-adapter-file",
        "wrong-origin",
        "wrong-file",
        "version",
        "older-contract",
        "noninteger-contract",
        "unloadable",
        "missing-adapter",
        "older-adapter",
        "unversioned-adapter",
        "incompatible",
    ],
)
def test_default_requires_a_compatible_bundled_planner(planner_files, monkeypatch, fault):
    """Do not import a stand-alone binding or replay work when selection fails."""
    from chemrefine import __version__, _native

    binary, source, _ = planner_files
    spec = Mock(origin="elsewhere" if fault == "wrong-origin" else str(binary))
    adapter_spec = Mock(origin="elsewhere" if fault == "wrong-adapter-origin" else str(source))
    find = Mock(side_effect=[None if fault == "no-spec" else spec, adapter_spec])
    monkeypatch.setattr(_native, "find_spec", find)
    binding = Mock(PACKAGE_VERSION="old" if fault == "version" else __version__)
    binding.CONTRACT_VERSION = {"older-contract": 7, "noninteger-contract": 8.0}.get(fault, 8)
    binding.__file__ = "elsewhere" if fault == "wrong-file" else str(binary)
    adapter = Mock(CONTRACT_VERSION=7 if fault == "older-adapter" else 8)
    adapter.__file__ = "elsewhere" if fault == "wrong-adapter-file" else str(source)
    if fault == "unversioned-adapter":
        del adapter.CONTRACT_VERSION
    if fault == "incompatible":
        adapter.attach.side_effect = ValueError("incompatible contract")
    imports = Mock(
        side_effect=[
            OSError("unloadable") if fault == "unloadable" else binding,
            ImportError("missing adapter") if fault == "missing-adapter" else adapter,
        ]
    )
    monkeypatch.setattr(_native, "import_module", imports)
    with _workflow.selection():
        expected = adapter.attach.return_value if fault is None else None
        assert _workflow.candidate.get() is expected
    if fault in ("no-spec", "wrong-origin", "wrong-adapter-origin"):
        imports.assert_not_called()
    if fault in ("older-contract", "noninteger-contract"):
        imports.assert_called_once_with("chemrefine._chemrefine_planner_test")
    if fault in ("older-adapter", "unversioned-adapter", "wrong-adapter-file"):
        adapter.attach.assert_not_called()
    if fault is None:
        assert imports.call_args_list == [
            call("chemrefine._chemrefine_planner_test"),
            call("chemrefine._rust"),
        ]
        adapter.attach.assert_called_once_with(binding)


def test_commit_acknowledgements_are_scoped_to_the_saved_results():
    """Nested saves and equal but independent results cannot authorize ledger cleanup."""
    from chemrefine import _decisions as d
    from chemrefine.state import StepResults

    results = StepResults(())
    outer = d.CommitSequence(0, None)
    inner = d.CommitSequence(1, None)
    with outer.effect("prepare"):
        pass
    with outer.saving(results):
        with d.cache_write(StepResults(()), "arrays"):
            pass
        with (
            pytest.raises(InterruptedError),
            inner.saving(results),
            d.cache_write(results, "arrays"),
        ):
            raise InterruptedError
        assert inner.progress.completed == ()
        assert list(outer.progress.completed) == ["prepare"]
        with d.cache_write(results, "arrays"):
            pass
    with d.cache_write(results, "metadata"):
        pass
    assert outer.progress.completed == ("prepare", "arrays")
