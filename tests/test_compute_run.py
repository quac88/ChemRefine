"""Named targets bind dispatch and budgets before either launcher can start work."""

from __future__ import annotations

import os
import subprocess
from pathlib import Path
from unittest.mock import Mock

import pytest
from typer.testing import CliRunner

from chemrefine import agent_tools, cli, compute, compute_run, slurm
from chemrefine.compute import Target, add
from chemrefine.config import Config, load_config
from chemrefine.errors import ConfigError
from chemrefine.recovery import Action
from chemrefine.slurm import dispatch


@pytest.fixture
def workflow(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Path:
    """Isolate saved profiles from any developer configuration."""
    monkeypatch.setenv("XDG_CONFIG_HOME", str(tmp_path / "profiles"))
    monkeypatch.setattr(os, "sched_getaffinity", lambda pid: set(range(8)))
    path = tmp_path / "input.yaml"
    path.write_text(
        "max_cores: 8\nsteps: [{step: 1, name: screen, engine: fake}]\n", encoding="utf-8"
    )
    return path


def _select(monkeypatch: pytest.MonkeyPatch, profile: Target) -> None:
    """Arrange one selected profile and a machine with the Slurm client installed."""
    add(profile.model_dump())
    monkeypatch.setattr(dispatch, "sbatch_available", lambda **kwargs: True)


@pytest.mark.parametrize("action", [Action.RUN, Action.RESUME, Action.RERUN, Action.RERUN_ERRORS])
def test_compute_dry_run(action: Action, workflow: Path, monkeypatch: pytest.MonkeyPatch):
    """Submittable CLI actions apply profile limits after explicit overrides."""
    _select(monkeypatch, Target(name="desk", kind="local", max_cores=3, max_gpus=1))
    command = [action.value, str(workflow)]
    if action.takes_target:
        command.append("screen")
    result = CliRunner().invoke(
        cli.app, [*command, "--compute", "desk", "--dry-run", "--maxcores", "12", "--maxgpus", "0"]
    )
    assert result.exit_code == 0, result.output
    assert "compute=desk dispatch=local" in result.stdout
    assert "max_cores=3" in result.stdout
    assert "max_gpus=0" in result.stdout
    assert ("target step: screen" in result.stdout) == action.takes_target
    assert not (workflow.parent / "outputs").exists()


@pytest.mark.parametrize("action", [Action.REBUILD_CACHE, Action.REBUILD_NMS])
def test_rebuilds_do_not_bind_compute(
    action: Action, workflow: Path, monkeypatch: pytest.MonkeyPatch
):
    """Rebuilds must work off-site, regardless of an unavailable profile selected in the GUI."""
    command = [action.value, str(workflow), "--dry-run"]
    assert CliRunner().invoke(cli.app, command).exit_code == 0
    assert CliRunner().invoke(cli.app, [*command, "--compute", "here"]).exit_code == 2
    spawn = Mock()
    spawn.return_value.pid = 54
    monkeypatch.setattr(subprocess, "Popen", spawn)
    agent_tools.start_run(str(workflow), action=action.value, compute_profile="unavailable")
    assert spawn.call_args.args[0][3:] == [action.value, "--", str(workflow.resolve())]


@pytest.mark.parametrize(("cpu_cap", "gpu_cap"), [(8, 8), (64, 2)])
def test_slurm_profile_shares_limits_across_array_chunks(workflow, monkeypatch, cpu_cap, gpu_cap):
    """Two slots fit. A third array must wait, even with a larger CLI override."""
    from dataclasses import replace

    from test_execution import _ctx, _FakeJobEngine

    from chemrefine import execution, pipeline
    from chemrefine.engines import _execution
    from chemrefine.execution_history import history
    from chemrefine.slurm import script

    _select(monkeypatch, Target(name="campus", kind="slurm", max_cores=cpu_cap, max_gpus=gpu_cap))
    workflow.write_text(workflow.read_text() + "slurm_array: true\n")
    config = load_config(workflow).with_budgets(max_cores=64, max_gpus=8)
    selected = compute_run.bind_compute(config, "campus")
    assert selected.slurm_array and selected.dispatch == "slurm"
    assert compute_run.bind_compute(config, "here").dispatch == "local"
    assert compute_run.placement(config, compute.get_resource("campus"), sbatch=True) == selected
    engine = _FakeJobEngine()
    engine.gpu_count = 1
    ctx = replace(
        _ctx(workflow.parent, ids=tuple("012345")),
        dispatch=selected.dispatch,
        slurm_array=selected.slurm_array,
        max_cores=selected.max_cores,
        max_gpus=selected.max_gpus,
    )
    monkeypatch.setattr(engine, "slurm_layout", lambda context: (2, 2))
    monkeypatch.setattr(script, "_MAX_ARRAY_SIZE", 2)
    active: dict[str, int] = {}
    waves: list[list[int]] = []

    def submit(*args, max_concurrent, **kwargs):
        job = str(100 + len(active))
        active[job] = max_concurrent
        assert sum(active.values()) * 4 <= cpu_cap
        assert sum(active.values()) <= gpu_cap
        return job

    def wait(ids, **kwargs):
        assert ids == set(active)
        waves.append(list(active.values()))
        active.clear()

    monkeypatch.setattr(slurm, "submit_array", submit)
    monkeypatch.setattr(slurm, "wait_for_jobs", wait)
    with pipeline.run_lock(selected.output_dir), execution.recording(selected, "run"):
        _execution.run_batch(engine, engine.prepare(ctx), ctx)
    assert waves == [[1, 1], [2]]
    assert not history(selected)["pending"]
    assert history(selected)["runs"][0]["attempt_count"] == 3
    result = CliRunner().invoke(cli.app, ["resume", str(workflow), "--dry-run"])
    assert result.exit_code == 0, result.output


def test_profile_tightens_without_mutating_config(workflow: Path, monkeypatch: pytest.MonkeyPatch):
    """The Slurm profile sets only the effective run's dispatch and resource ceiling."""
    _select(monkeypatch, Target(name="campus", kind="slurm", max_cores=64, max_gpus=2))
    config = load_config(workflow)
    selected = compute_run.bind_compute(config, "campus")
    assert (selected.dispatch, selected.max_cores, selected.max_gpus) == ("slurm", 8, 2)
    assert (config.dispatch, config.max_cores, config.max_gpus) == ("auto", 8, None)


def test_local_profile_cannot_invent_gpus(workflow: Path, monkeypatch: pytest.MonkeyPatch):
    """Exercise both local autodetection and the allocation inherited by a local worker."""
    config = load_config(workflow)
    _select(monkeypatch, Target(name="desk", kind="local", max_cores=2, max_gpus=3))
    assert compute_run.bind_compute(config, "desk").max_gpus == 1
    monkeypatch.setenv("CUDA_VISIBLE_DEVICES", "")
    assert compute_run.bind_compute(config, "desk").max_gpus == 0
    monkeypatch.setenv("CUDA_VISIBLE_DEVICES", "0,1,2,3")
    assert compute_run.bind_compute(config, "desk").max_gpus == 3
    _select(monkeypatch, Target(name="cpu", kind="local", max_cores=2, max_gpus=0))
    assert compute_run.bind_compute(config, "cpu").max_gpus == 0


def test_bound_run_reaches_executor(workflow: Path, monkeypatch: pytest.MonkeyPatch):
    """Real CLI parsing resolves a built-in target before handing control to recovery."""
    execute = Mock(return_value=0)
    monkeypatch.setattr(cli, "execute", execute)
    result = CliRunner().invoke(cli.app, ["resume", str(workflow), "--compute", "here"])
    assert result.exit_code == 0, result.output
    config, action = execute.call_args.args
    assert isinstance(config, Config)
    assert action is Action.RESUME
    assert config.dispatch == "local"
    assert 0 < config.max_cores <= 8
    assert config.max_gpus is None


def test_required_dispatch_cannot_be_overridden(workflow: Path, monkeypatch: pytest.MonkeyPatch):
    """A concrete dispatch requirement in YAML conflicts with an incompatible profile."""
    _select(monkeypatch, Target(name="lab", kind="local", max_cores=2))
    config = load_config(workflow).model_copy(update={"dispatch": "slurm"})
    with pytest.raises(ConfigError, match="requires dispatch: local"):
        compute_run.bind_compute(config, "lab")


@pytest.mark.parametrize("kind", ["ssh", "cloud", "slurm"])
def test_unavailable_profile_never_launches(
    workflow: Path, monkeypatch: pytest.MonkeyPatch, kind: str
):
    """Missing sbatch and unimplemented remote staging both fail before any launch or writes."""
    host = None if kind == "slurm" else "remote-host"
    _select(monkeypatch, Target(name="lab", kind=kind, host=host, max_cores=2))
    monkeypatch.setattr(dispatch, "sbatch_available", lambda **kwargs: False)
    spawn = Mock()
    execute = Mock()
    monkeypatch.setattr(subprocess, "Popen", spawn)
    monkeypatch.setattr(cli, "execute", execute)
    error = "sbatch" if kind == "slurm" else "remote staging"
    with pytest.raises(ConfigError, match=error):
        agent_tools.start_run(str(workflow), compute_profile="lab")
    result = CliRunner().invoke(cli.app, ["run", str(workflow), "--compute", "lab"])
    assert result.exit_code == 2
    execute.assert_not_called()
    spawn.assert_not_called()
    assert not (workflow.parent / "outputs").exists()


def test_profile_forwarded_to_detached_cli(workflow: Path, monkeypatch: pytest.MonkeyPatch):
    """The detached child validates the selection again alongside its budget and step."""
    spawn = Mock()
    spawn.return_value.pid = 42
    monkeypatch.setattr(subprocess, "Popen", spawn)
    response = agent_tools.start_run(
        str(workflow), action="rerun", target=1, max_cores=2, compute_profile="here"
    )
    assert response["pid"] == 42
    assert spawn.call_args.args[0][3:] == [
        "rerun",
        "--maxcores",
        "2",
        "--compute",
        "here",
        "--",
        str(workflow.resolve()),
        "1",
    ]
    with pytest.raises(ConfigError):
        agent_tools.start_run(str(workflow), compute_profile="--help")
    spawn.assert_called_once()


def test_placement_uses_only_supplied_scheduler_facts(workflow, monkeypatch):
    """Offline preview must not touch the scheduler, subprocesses, or the user's devices."""
    config = load_config(workflow)
    add({"name": "desk", "kind": "local", "max_cores": 4, "max_gpus": 2})
    add({"name": "campus", "kind": "slurm", "max_cores": 16, "max_gpus": 3})
    desk = compute.get_resource("desk")
    campus = compute.get_resource("campus")
    forbidden = Mock(side_effect=AssertionError("unexpected live lookup"))
    monkeypatch.setattr(slurm, "dispatch_locally", forbidden)
    monkeypatch.setattr(slurm, "sbatch_available", forbidden)
    monkeypatch.setattr(slurm, "resolve_gpu_budget", forbidden)
    monkeypatch.setattr(compute, "get_resource", forbidden)
    monkeypatch.setattr(subprocess, "Popen", forbidden)
    local = compute_run.placement(config, desk, sbatch=False)
    scheduled = compute_run.placement(config, campus, sbatch=True)
    assert (local.dispatch, local.max_cores, local.max_gpus) == ("local", 4, 2)
    assert (scheduled.dispatch, scheduled.max_cores, scheduled.max_gpus) == ("slurm", 8, 3)
    assert (config.dispatch, config.max_cores, config.max_gpus) == ("auto", 8, None)
    with pytest.raises(ConfigError, match="sbatch"):
        compute_run.placement(config, campus, sbatch=False)
    forbidden.assert_not_called()


def test_explicit_limits_only_tighten_and_do_not_probe(workflow, monkeypatch):
    """The saved local profile and the user can each supply the tighter limit."""
    add({"name": "desk", "kind": "local", "max_cores": 32, "max_gpus": 2})
    monkeypatch.setattr(os, "sched_getaffinity", lambda pid: {3, 7})
    resource = compute.get_resource("desk")
    monkeypatch.setattr(slurm, "resolve_gpu_budget", Mock(side_effect=AssertionError))
    config = load_config(workflow).with_budgets(max_gpus=1)
    selected = compute_run.bind_resource(config, resource)
    assert (selected.max_cores, selected.max_gpus) == (2, 1)
    assert compute_run.placement(config, resource, sbatch=True) == selected
    narrower = config.with_budgets(max_cores=1, max_gpus=5)
    selected = compute_run.bind_resource(narrower, resource)
    assert (selected.max_cores, selected.max_gpus) == (1, 2)


def test_cloud_and_bookmark_never_bind_as_direct_runs(workflow, monkeypatch):
    """A descriptor can be listed without granting a direct launch path."""
    config = load_config(workflow)
    add({"kind": "ssh", "name": "remote", "host": "lab", "max_cores": 2})
    add(
        {
            "kind": "elastic",
            "name": "burst",
            "provider": "aws",
            "region": "us-east-1",
            "cpus": 2,
            "memory_gb": 8,
            "max_workers": 1,
            "max_minutes": 30,
            "hourly_usd": 1.0,
            "budget_usd": 2.0,
        }
    )
    monkeypatch.setattr(slurm, "dispatch_locally", Mock(side_effect=AssertionError))
    for name, reason in (("burst", "cloud plan"), ("remote", "remote staging")):
        resource = compute.get_resource(name)
        with pytest.raises(ConfigError, match=reason):
            compute_run.placement(config, resource, sbatch=True)
        with pytest.raises(ConfigError, match=reason):
            compute_run.bind_resource(config, resource)
    assert not config.output_dir.exists()
