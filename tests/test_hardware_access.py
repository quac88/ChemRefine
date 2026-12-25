"""Real targets are opt-in per invocation. No test here opens a provider."""

from __future__ import annotations

import os
from pathlib import Path
from unittest.mock import Mock

import pytest
import yaml
from typer.testing import CliRunner

from chemrefine import cli, pipeline, recovery
from chemrefine.config import StepConfig, load_config
from chemrefine.engines.api import require_hardware_access
from chemrefine.engines.qiskit.runtime import build_runtime_resource
from chemrefine.engines.qiskit.runtime_options import RuntimeSamplerOptions
from chemrefine.errors import ConfigError
from chemrefine.hardware_access import allow_hardware, require_hardware, worker_environment
from chemrefine.slurm import dispatch

_TARGET = "offline_test_device"
_WORKER_KEY = "CHEMREFINE_WORKER_HARDWARE_TARGET"
_HARDWARE = Path(__file__).resolve().parents[1] / "examples/tutorials/qiskit_hardware/hardware.yaml"


@pytest.fixture
def protected(tmp_path, monkeypatch):
    """Reject any attempt to provision, run a job, or read a service, even on regressions."""
    blocked = Mock(side_effect=AssertionError("hardware preflight must precede all work"))
    monkeypatch.setattr(pipeline, "preflight_backends", blocked)
    monkeypatch.setattr("chemrefine.engines._execution.run_batch", blocked)
    monkeypatch.setattr("chemrefine.engines.qiskit.runtime.version", blocked)
    monkeypatch.delenv(_WORKER_KEY, raising=False)
    raw = yaml.safe_load(_HARDWARE.read_text())
    last = raw["steps"][-1]
    last["options"]["algorithm"]["options"]["sampler"]["options"]["backend_name"] = _TARGET
    path = tmp_path / "request.yaml"
    path.write_text(yaml.safe_dump(raw))
    return path


@pytest.mark.parametrize("action", ["run", "rerun", "resume", "rerun-errors"])
def test_denied_target_never_invalidates_previous_results(protected, action):
    cfg = load_config(protected)
    marker = cfg.step_dir(cfg.steps[-1]) / "_cache/step.json"
    marker.parent.mkdir(parents=True)
    marker.write_text("keep")
    for extra in ([], ["--allow-hardware", "other_test_device"]):
        result = CliRunner().invoke(cli.app, [action, str(protected), *extra])
        assert result.exit_code == ConfigError.exit_code, result.output
        assert marker.read_text() == "keep"


def test_gate_covers_nested_consumers_but_skips_unused_and_retrieval_only(protected):
    cfg = load_config(protected)
    with pytest.raises(ConfigError, match="--allow-hardware"):
        pipeline.run(cfg)
    with pytest.raises(ConfigError, match="placeholder"):
        require_hardware_access(load_config(_HARDWARE).steps)
    require_hardware_access(cfg.steps[:-1])
    real = {"name": "ibm_runtime", "options": {"backend_name": _TARGET}}
    sp = StepConfig(step=1, engine="qiskit", options={"algorithm": "vqe", "estimator": real})
    indirect = StepConfig(
        step=1,
        engine="qiskit",
        options={"algorithm": "vqe", "optimizer": "qnspsa", "sampler": real},
    )
    for step in (sp, indirect):
        with pytest.raises(ConfigError, match="disabled"):
            require_hardware_access([step])
    require_hardware_access(
        [StepConfig(step=1, engine="qiskit", options={"algorithm": "exact", "estimator": real})]
    )
    replay = cfg.steps[-1].model_copy(deep=True)
    replay.options["algorithm"]["options"]["sampler"]["options"]["retrieve_job_ids"] = ["past_job"]
    require_hardware_access([replay])
    with allow_hardware(_TARGET):
        require_hardware_access([sp, indirect, *cfg.steps])
    with pytest.raises(ConfigError, match="disabled"):
        require_hardware_access(cfg.steps)


def test_dry_run_and_rebuild_have_no_permission_or_provider_requirement(protected, monkeypatch):
    dry = CliRunner().invoke(cli.app, ["resume", str(protected), "--dry-run"])
    assert dry.exit_code == 0 and "REAL HARDWARE" in dry.output and _TARGET in dry.output
    cfg = load_config(protected)
    observed = []
    monkeypatch.setattr(pipeline, "run", lambda config, plan: observed.append(plan))
    recovery.execute(cfg, recovery.Action.REBUILD_CACHE, 5)
    assert len(observed) == 1 and all(not observed[0].for_step(i).may_submit() for i in range(1, 6))


def test_explicit_flag_is_scoped_and_never_becomes_a_yaml_or_cache_setting(protected, monkeypatch):
    """Exercise only the CLI handoff into a test double. No dispatch is allowed."""
    original = load_config(protected)

    def check(cfg, action, target):
        assert cfg == original
        require_hardware_access(cfg.steps)
        assert _WORKER_KEY not in os.environ
        return 0

    monkeypatch.setattr(cli, "execute", check)
    for action in ("run", "resume", "rerun", "rerun-errors"):
        result = CliRunner().invoke(cli.app, [action, str(protected), "--allow-hardware", _TARGET])
        assert result.exit_code == 0, result.output
        with pytest.raises(ConfigError):
            require_hardware(_TARGET)


def test_worker_guard_precedes_even_importing_the_sdk(protected, tmp_path):
    settings = RuntimeSamplerOptions(backend_name=_TARGET, journal_dir=str(tmp_path / "jobs"))
    with pytest.raises(ConfigError, match="disabled"):
        build_runtime_resource(settings, kind="sampler", device="cpu")
    assert not (tmp_path / "jobs").exists()


def test_stale_grants_are_removed_and_nested_calls_restore_permissions(monkeypatch):
    monkeypatch.delenv(_WORKER_KEY, raising=False)
    monkeypatch.delenv("CHEMREFINE_PROVIDER_JOURNAL_DIR", raising=False)
    assert worker_environment() is None
    monkeypatch.setenv(_WORKER_KEY, _TARGET)
    clean = worker_environment()
    assert clean is not None and _WORKER_KEY not in clean
    with pytest.raises(ConfigError):
        require_hardware(_TARGET, worker=True)
    monkeypatch.setenv("CHEMREFINE_PROVIDER_JOURNAL_DIR", "/example/provider_jobs")
    require_hardware(_TARGET, worker=True)
    with pytest.raises(ConfigError):
        require_hardware(_TARGET)
    with allow_hardware("second"):
        with allow_hardware(None), pytest.raises(ConfigError):
            require_hardware("second")
        env = worker_environment({"CUDA_VISIBLE_DEVICES": "0"})
        assert env is not None and env[_WORKER_KEY] == "second"
        assert env["CUDA_VISIBLE_DEVICES"] == "0"


def test_sbatch_and_array_use_only_the_current_dispatch_environment(tmp_path, monkeypatch):
    """No scheduler call leaves this process."""
    run = Mock(return_value=Mock(stdout="12345"))
    monkeypatch.setattr(dispatch.subprocess, "run", run)
    monkeypatch.setattr(dispatch, "dispatch_locally", lambda *a, **kw: False)
    script = tmp_path / "empty.slurm"
    with allow_hardware(_TARGET):
        dispatch.submit(script, dispatch="slurm")
        dispatch.submit_array(
            script, n_tasks=2, max_concurrent=1, manifest=tmp_path / "array", batch="trial"
        )
    assert run.call_count == 2
    for call in run.call_args_list:
        assert call.kwargs["env"][_WORKER_KEY] == _TARGET
        assert _TARGET not in " ".join(call.args[0])


def test_direct_step_is_gated_before_reading_or_archiving_inputs(protected):
    from chemrefine.state import PipelineState
    from chemrefine.step import run_step

    cfg = load_config(protected)
    with pytest.raises(ConfigError, match="disabled"):
        run_step(cfg, cfg.steps[-1], PipelineState())
    assert not cfg.output_dir.exists()


def test_grant_expiry_covers_copied_contexts_and_requeued_workers(monkeypatch):
    from contextvars import copy_context

    monkeypatch.setenv(_WORKER_KEY, _TARGET)
    monkeypatch.setenv("CHEMREFINE_PROVIDER_JOURNAL_DIR", "/example/provider_jobs")
    with allow_hardware(None), pytest.raises(ConfigError, match="disabled"):
        require_hardware(_TARGET, worker=True)
    with allow_hardware(_TARGET):
        copied = copy_context()
        copied.run(require_hardware, _TARGET)
    with pytest.raises(ConfigError, match="disabled"):
        copied.run(require_hardware, _TARGET, worker=True)
    monkeypatch.setenv("SLURM_RESTART_COUNT", "1")
    with pytest.raises(ConfigError, match="requeue"):
        require_hardware(_TARGET, worker=True)


@pytest.mark.parametrize("action", ["run", "resume", "rerun", "rerun-errors"])
def test_compute_and_hardware_approvals_remain_independent(protected, action, monkeypatch):
    """A local profile selects a host. Only an explicit device grant permits QPU work."""
    from chemrefine import compute

    monkeypatch.setenv("XDG_CONFIG_HOME", str(protected.parent / "profiles"))
    compute.add({"name": "cpu", "kind": "local", "max_cores": 1, "max_gpus": 0})
    args = [action, str(protected), "--compute", "cpu"]
    runner = CliRunner()
    dry = runner.invoke(cli.app, [*args, "--dry-run"])
    assert dry.exit_code == 0 and "compute=cpu dispatch=local" in dry.stdout
    assert "REAL HARDWARE" in dry.stdout and _TARGET in dry.stdout
    denied = runner.invoke(cli.app, args)
    assert denied.exit_code == ConfigError.exit_code

    def inspect(cfg, selected, target):
        assert cfg.dispatch == "local" and cfg.max_gpus == 0
        assert selected.value == action
        require_hardware_access(cfg.steps)
        return 0

    monkeypatch.setattr(cli, "execute", inspect)
    allowed = runner.invoke(cli.app, [*args, "--allow-hardware", _TARGET])
    assert allowed.exit_code == 0, allowed.output
    with pytest.raises(ConfigError):
        require_hardware(_TARGET)


def test_batch_routes_reject_real_device_before_transfer(tmp_path, monkeypatch):
    """Exercise the registered Qiskit engine with no account, provider or scheduler."""
    import shutil
    import subprocess

    from chemrefine import cloud_run, compute, pool, pool_store, remote, resource_report
    from chemrefine.pool_policy import ComputePolicy, ComputePool, PoolMember

    monkeypatch.setenv("XDG_CONFIG_HOME", str(tmp_path / "profiles"))
    monkeypatch.setenv("XDG_STATE_HOME", str(tmp_path / "state"))
    blocked = Mock(side_effect=AssertionError("provider or process started during preview"))
    monkeypatch.setattr(subprocess, "Popen", blocked)
    monkeypatch.setattr("chemrefine.engines.qiskit.runtime.version", blocked)
    source = tmp_path / "study"
    (source / "templates").mkdir(parents=True)
    example = _HARDWARE.parents[1] / "qiskit_sp"
    for name in ("h2.xyz", "templates/cpu.slurm.header", "templates/step1.py"):
        shutil.copyfile(example / name, source / name)
    raw = yaml.safe_load((example / "input.yaml").read_text())
    raw["steps"][0]["options"]["estimator"] = {
        "name": "ibm_runtime",
        "options": {"backend_name": _TARGET},
    }
    path = source / "input.yaml"
    path.write_text(yaml.safe_dump(raw))
    compute.add({"name": "desk", "kind": "ssh", "host": "office", "max_cores": 4})
    compute.add(
        {
            "name": "burst",
            "kind": "elastic",
            "provider": "aws",
            "region": "us-east-1",
            "cpus": 4,
            "memory_gb": 16,
            "max_workers": 1,
            "max_minutes": 30,
            "hourly_usd": 1,
            "budget_usd": 2,
            "image_id": "ami-example",
        }
    )
    pool_store.save(
        ComputePool(
            name="lab",
            members=(PoolMember(profile="here", minutes=5),),
            policy=ComputePolicy(max_cpus=4, deadline_minutes=10),
        )
    )
    rows = {row["name"]: row for row in resource_report.describe(str(path))["resources"]}
    assert rows["here"]["status"] == "unknown"
    assert rows["desk"]["status"] == rows["burst"]["status"] == "blocked"
    # Even the correct caller's QPU grant must never flow into a detached worker.
    with allow_hardware(_TARGET):
        for preview, args in (
            (remote.preview, ("desk", str(source))),
            (cloud_run.preview, ("burst", str(source), 1)),
            (pool.preview, ("lab", str(source))),
        ):
            with pytest.raises(ConfigError, match="separate hardware submission"):
                preview(*args)
    blocked.assert_not_called()
    assert not (source / "outputs").exists()
    assert not (tmp_path / "state").exists()


def test_callback_grant_respects_denials_and_expires_in_an_independent_context():
    """Reproduce a provider callback without importing the optional SDK."""
    from contextvars import Context

    from chemrefine.hardware_access import bind_hardware_context

    worker = Context()
    assert bind_hardware_context(require_hardware) is require_hardware
    with allow_hardware(_TARGET):
        check = bind_hardware_context(require_hardware)
        worker.run(check, _TARGET)
        with pytest.raises(ConfigError, match="disabled"):
            worker.run(check, "other_device")
        with pytest.raises(ConfigError, match="disabled"):
            worker.run(require_hardware, _TARGET)
        with allow_hardware(None), pytest.raises(ConfigError, match="disabled"):
            check(_TARGET)
    with pytest.raises(ConfigError, match="disabled"):
        worker.run(check, _TARGET)
