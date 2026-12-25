"""Batch sizing, scheduling limits, and private store invariants."""

from __future__ import annotations

import os
import random
import stat
import subprocess
from unittest.mock import Mock

import pytest
from pydantic import ValidationError
from typer.testing import CliRunner

from chemrefine import cli, cloud_plan, compute, pool, pool_store, slurm, workflows
from chemrefine.config import load_config
from chemrefine.errors import ConfigError
from chemrefine.pool_policy import ComputePolicy, ComputePool, Offer, PoolMember, compare

_BURST = {
    "name": "burst",
    "kind": "elastic",
    "provider": "aws",
    "region": "us-east-1",
    "cpus": 4,
    "memory_gb": 16,
    "max_workers": 16,
    "max_minutes": 30,
    "hourly_usd": 1.5,
    "budget_usd": 20,
}


@pytest.fixture(autouse=True)
def private(tmp_path, monkeypatch):
    monkeypatch.setenv("XDG_CONFIG_HOME", str(tmp_path / "config"))
    monkeypatch.setenv("XDG_STATE_HOME", str(tmp_path / "state"))
    monkeypatch.setenv("HOME", str(tmp_path))
    monkeypatch.setattr(os, "sched_getaffinity", lambda pid: set(range(8)), raising=False)
    monkeypatch.setattr(subprocess, "run", Mock(side_effect=AssertionError("unexpected process")))
    monkeypatch.setattr(subprocess, "Popen", Mock(side_effect=AssertionError("unexpected launch")))


def _policy(**kw):
    return ComputePolicy.model_validate(
        {
            "max_cpus": 64,
            "max_workers": 12,
            "deadline_minutes": 30,
            "budget_usd": 10,
            "allow_cloud": True,
            **kw,
        }
    )


def _member(profile, minutes=5, **kw):
    return PoolMember(profile=profile, minutes=minutes, **kw)


def _pool(*members, name="lab", **kw):
    return ComputePool(
        name=name,
        members=tuple(_member(item) if isinstance(item, str) else item for item in members),
        policy=_policy(**kw),
    )


def choose(offers, policy, jobs, workers=None):
    return compare(offers, policy, jobs, workers)[policy.strategy]


def test_same_queue_cost_deadline_and_auto_scaling():
    local = Offer(_member("lab", 10), 4, 0)
    gpu = Offer(_member("cloud", 5, startup_minutes=5), 4, 1, 16, 30, 1.5, 8, 10)
    offers = [local, gpu]
    cost = _policy(max_gpus=8)
    quick = _policy(max_gpus=8, strategy="time")
    only = choose(offers, cost, 1)
    assert [(a.jobs, a.workers, a.cents) for a in only] == [(1, 1, 0)]
    cheap = choose(offers, cost, 8)
    fast = choose(offers, quick, 8)
    assert sum(a.cents for a in cheap) == 100
    assert sum(a.cents for a in fast) == 700
    assert max(a.finish for a in fast) == 10
    assert max(a.finish for a in cheap) > 10
    assert sum(a.workers for a in choose(offers, quick, 8, 2)) <= 2
    assert choose([gpu], cost, 25)[0].workers == 5
    for cap in (0, 13, True, "2"):
        with pytest.raises(ConfigError, match="ceiling"):
            choose(offers, cost, 1, cap)
    limits: list[dict[str, int | float]] = [
        {"budget_usd": 0.99},
        {"max_workers": 1},
        {"max_cpus": 4},
        {"max_gpus": 0},
        {"deadline_minutes": 6},
    ]
    for policies in limits:
        with pytest.raises(ConfigError, match="No schedule"):
            choose(offers, _policy(**{"max_gpus": 8, **policies}), 8)
    with pytest.raises(ConfigError):
        choose([gpu], _policy(budget_usd=999, max_gpus=16), 50)


def test_seeded_comparisons_preserve_conservation_and_constraints():
    rng = random.Random(187)
    solved = 0
    for _ in range(400):
        offers = [
            Offer(_member("office", rng.randint(1, 9), hourly_usd=0.8), 3, 0),
            Offer(
                _member("gpu", rng.randint(1, 6), startup_minutes=rng.randint(0, 10)),
                4,
                1,
                8,
                20,
                1,
                3,
                10,
            ),
            Offer(_member("campus", rng.randint(2, 10), startup_minutes=10), 6, 0),
        ]
        config = _policy(
            strategy=rng.choice(["time", "cost"]),
            max_cpus=rng.randint(1, 44),
            max_gpus=rng.randint(0, 8),
            max_workers=rng.randint(1, 10),
            budget_usd=rng.randint(0, 5),
        )
        jobs = rng.randint(1, 30)
        try:
            schedule = choose(offers, config, jobs)
        except ConfigError:
            continue
        choices = compare(offers, config, jobs)
        assert sum(a.cents for a in choices["cost"]) <= sum(a.cents for a in choices["time"])
        assert max(a.finish for a in choices["time"]) <= max(a.finish for a in choices["cost"])
        solved += 1
        assert choose(offers, config, jobs) == schedule
        assert sum(a.jobs for a in schedule) == jobs
        assert sum(a.workers for a in schedule) <= config.max_workers
        assert sum(a.offer.cpus * a.workers for a in schedule) <= config.max_cpus
        assert sum(a.offer.gpus * a.workers for a in schedule) <= config.max_gpus
        assert sum(a.cents for a in schedule) <= config.budget_usd * 100
        for a in schedule:
            assert 0 < a.workers <= min(a.offer.available, a.jobs)
            assert a.finish <= config.deadline_minutes
            if a.offer.runtime_limit:
                assert a.cents <= a.offer.budget_usd * 100
                assert a.finish - a.offer.member.startup_minutes <= a.offer.runtime_limit
    assert solved > 100


def test_new_pool_private_storage_fails_closed(tmp_path, monkeypatch):
    cfg = _pool("here")
    assert pool_store.catalog() == []
    with pytest.raises(ConfigError):
        pool_store.load("missing")
    with pytest.raises(ConfigError):
        pool_store.load("../other")
    with pytest.raises(ConfigError):
        pool_store.run_path("../../outside")
    with pytest.raises(ConfigError):
        pool_store.run_path("f" * 20)
    monkeypatch.setenv("XDG_STATE_HOME", "relative")
    assert pool_store.state_root().is_relative_to(tmp_path)
    pool_store.save(cfg)
    file = compute.config_directory() / "pools/lab.json"
    assert stat.S_IMODE(file.stat().st_mode) == 0o600
    assert pool_store.load("lab") == cfg
    with pytest.raises(ConfigError, match="already exists"):
        pool_store.save(cfg)
    with pytest.raises(ConfigError):
        pool_store.remove("unknown")
    file.chmod(0o644)
    with pytest.raises(ConfigError, match="private regular"):
        pool_store.load("lab")
    file.chmod(0o600)
    file.write_text(_pool("here", name="other").model_dump_json())
    with pytest.raises(ConfigError, match="mismatch"):
        pool_store.load("lab")
    file.parent.chmod(0o777)
    with pytest.raises(ConfigError, match="0700"):
        pool_store.load("lab")
    with pytest.raises(ValidationError):
        _pool("here", "here")
    with pytest.raises(ConfigError):
        pool_store.parse({"credentials": "secret"})


def test_pool_created_before_first_profile_keeps_config_private():
    previous = os.umask(0o002)
    try:
        pool_store.save(_pool("here"))
    finally:
        os.umask(previous)
    root = compute.config_directory()
    assert stat.S_IMODE(root.stat().st_mode) == 0o700
    assert compute.add_hosts("lab", ["desk"], 2, 0) == ["lab-000"]
    root.chmod(0o770)
    with pytest.raises(ConfigError, match="writable only by you"):
        pool_store.load("lab")
    with pytest.raises(ConfigError, match="writable only by you"):
        pool_store.save(_pool("here", name="copy"))


def test_inventory_import_and_cli_targets_are_atomic(tmp_path):
    runner = CliRunner()
    args = ["compute", "add", "lab-001", "--kind", "ssh", "--host", "worker", "--cpus", "2"]
    first = runner.invoke(cli.app, args)
    assert first.exit_code == 0, first.output
    assert compute.get_target("lab-001").host == "worker"
    original = (compute.config_directory() / "compute.json").read_bytes()
    for aliases in (["a", "b"], [], ["a", "a"], ["a", "A"], ["not an alias"]):
        with pytest.raises(ConfigError):
            compute.add_hosts("lab", aliases, 4, 0)
    assert (compute.config_directory() / "compute.json").read_bytes() == original
    assert runner.invoke(cli.app, ["compute", "remove", "lab-001"]).exit_code == 0
    assert compute.add_hosts("lab", ["a", "b"], 4, 0) == ["lab-000", "lab-001"]
    compute.add({"name": "copy", "kind": "ssh", "host": "A", "max_cores": 4})
    with pytest.raises(ConfigError, match="once"):
        pool_store.save(_pool("lab-000", "copy"))


def test_routing_changes_require_approval_and_no_implicit_provider(tmp_path, monkeypatch):
    work = tmp_path / "study"
    workflows.copy_workflow("pyscf-water", work)
    compute.add(_BURST)
    compute.add({"kind": "local", "name": "desk", "max_cores": 4})
    compute.add({"kind": "slurm", "name": "hpc", "max_cores": 12})
    with pytest.raises(ConfigError, match="cloud"):
        pool_store.save(_pool("burst", allow_cloud=False))
    with pytest.raises(ConfigError):
        pool_store.save(_pool(_member("burst", hourly_usd=1)))
    pool_store.save(_pool("desk", "hpc", allow_cloud=False))
    monkeypatch.setattr(slurm, "sbatch_available", lambda: False)
    first = pool.preview("lab", str(work))
    assert first["skipped"][0]["profile"] == "hpc"
    assert first["estimated_usd"] == 0 and first["cpus"] == 4 and first["gpus"] == 0
    assert first["digest"] == pool.preview("lab", str(work))["digest"]
    (work / "step1.xyz").write_text((work / "step1.xyz").read_text() + "\n")
    with pytest.raises(ConfigError, match="Approval"):
        pool.launch("lab", str(work), None, first["approval"])
    compute.remove("desk")
    compute.add({**_BURST, "name": "desk"})
    with pytest.raises(ConfigError, match="disabled"):
        pool.preview("lab", str(work))
    pool_store.remove("lab")
    pool_store.save(_pool("burst"))
    group = pool.preview("lab", str(work))["assignments"][0]
    assert (group["provider"], group["region"], group["sources"]) == ("aws", "us-east-1", ["."])
    licensed = tmp_path / "licensed"
    workflows.copy_workflow("first-run", licensed)
    with pytest.raises(ConfigError, match="prepared image"):
        pool.preview("lab", str(licensed))
    assert pool.recent() == []


def test_stale_pool_and_inconsistent_manifests_refuse(tmp_path, monkeypatch):
    source = tmp_path / "source"
    source.mkdir()
    for name in ("a", "b"):
        workflows.copy_workflow("pyscf-water", source / name)
    compute.add_hosts("desk", ["one", "two"], 4, 0)
    pool_store.save(_pool("desk-000", "desk-001", deadline_minutes=5))
    compute.remove("desk-001")
    compute.add({"kind": "ssh", "host": "one", "name": "desk-001", "max_cores": 4})
    with pytest.raises(ConfigError, match="appears twice"):
        pool.preview("lab", str(source))
    compute.remove("desk-001")
    compute.add({"kind": "ssh", "host": "two", "name": "desk-001", "max_cores": 4})
    original = cloud_plan.transport_plan

    def shifted(worker, directory):
        result = original(worker, directory)
        if worker.kind == "ssh":
            result["sources"] = ["first", "last"]
        return result

    monkeypatch.setattr(cloud_plan, "transport_plan", shifted)
    with pytest.raises(ConfigError, match="Batch changed"):
        pool.preview("lab", str(source))


def test_cloud_cost_estimate_and_deadline_bound(tmp_path):
    work = tmp_path / "source"
    workflows.copy_workflow("pyscf-water", work)
    compute.add(_BURST)
    pool_store.save(
        _pool(_member("burst", minutes=1, startup_minutes=10060), deadline_minutes=10080)
    )
    with pytest.raises(ConfigError, match="one week"):
        pool.preview("lab", str(work))


def test_transport_preserves_slurm_arrays_and_rejects_unreviewed_elastic(tmp_path):
    folder = tmp_path / "job"
    config = workflows.copy_workflow("pyscf-water", folder)
    compute.add(_BURST)
    with pytest.raises(ConfigError, match="reviewed cloud"):
        cloud_plan.transport_plan(compute.get_resource("burst"), folder)
    compute.add({"name": "campus", "kind": "slurm", "max_cores": 2, "max_gpus": 1})
    config.write_text(config.read_text() + "\nslurm_array: true\n")
    campus = compute.get_resource("campus")
    plan = cloud_plan.transport_plan(campus, folder)
    staged = tmp_path / "staged"
    staged.mkdir(mode=0o700)
    cloud_plan.transport_stage(campus, folder, staged, plan["digest"])
    selected = load_config(staged / "000000" / "input.yaml")
    assert selected.dispatch == "slurm" and selected.slurm_array
    assert (selected.max_cores, selected.max_gpus) == (2, 1)
