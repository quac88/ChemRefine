"""Portable requests, private profile projections and the offline workflow report."""

from __future__ import annotations

import json
import os
import subprocess
from unittest.mock import Mock

import pytest
from pydantic import ValidationError

from chemrefine import cloud_plan, compute, resource_report, slurm, workflows
from chemrefine.compute_run import bind_compute
from chemrefine.config import load_config
from chemrefine.errors import ConfigError
from chemrefine.resources import ComputeResource, ResourceRequest

_CLOUD = {
    "name": "burst",
    "kind": "elastic",
    "provider": "aws",
    "region": "us-east-1",
    "cpus": 4,
    "memory_gb": 16,
    "max_workers": 8,
    "max_minutes": 30,
    "hourly_usd": 1.0,
    "budget_usd": 20.0,
}


@pytest.fixture(autouse=True)
def isolated(tmp_path, monkeypatch):
    """Do not inspect developer accounts, provider SDKs or real scheduler installations."""
    monkeypatch.setenv("HOME", str(tmp_path))
    monkeypatch.setenv("XDG_CONFIG_HOME", str(tmp_path / "settings"))
    monkeypatch.setattr(os, "sched_getaffinity", lambda pid: {3, 5, 7, 9})
    monkeypatch.setattr(slurm, "sbatch_available", lambda: True)


def test_resource_is_immutable_and_export_drops_the_private_alias():
    lab = ComputeResource(name="lab", host="private-box", cpus=32, gpus=2, memory_gb=128)
    assert lab.route == "bookmark" and lab.kind == "ssh"
    assert "private-box" not in repr(lab) + lab.model_dump_json()
    exported = ComputeResource.model_validate_json(lab.model_dump_json())
    assert exported.host is None and exported.route == "bookmark"
    assert exported.model_dump() == lab.model_dump()
    with pytest.raises(ValidationError):
        setattr(lab, "cpus", 2)  # noqa: B010
    assert ComputeResource(name="desk", cpus=4).route == "run"


@pytest.mark.parametrize(
    "extra",
    [
        {"cpus": False},
        {"gpus": -1},
        {"name": "a/b"},
        {"memory_gb": 0},
        {"host": "-bad"},
        {"host": "work", "kind": "local"},
        {"host": "lab", "kind": "slurm"},
        {"accelerator": "A100", "gpus": 0},
        {"provider": "aws"},
        {"kind": "elastic"},
        {"kind": "elastic", "provider": "aws"},
        {"kind": "ibm"},
        {"max_workers": 2},
        {"max_minutes": 30},
        {"prepared_image": True},
        {"api_key": "PRIVATE"},
    ],
)
def test_resources_are_strict_descriptions(extra):
    with pytest.raises(ValidationError) as error:
        ComputeResource.model_validate({"name": "lab", "cpus": 4, **extra})
    assert "PRIVATE" not in str(error.value)


def test_single_job_shape_retains_every_missing_fact_and_hard_conflict():
    req = ResourceRequest(ntasks=3, cpus_per_task=4, gpus=1, memory_mb=8000, accelerator="A100")
    assert req.cpus == 12
    limited = ComputeResource(name="here", cpus=8)
    verdict = limited.assess(req)
    assert verdict.status == "blocked"
    assert len(verdict.unknowns) == 3
    assert len(verdict.issues) == 1 and "12 CPUs" in verdict.issues[0]
    for key in ("ntasks", "cpus_per_task", "memory_mb"):
        with pytest.raises(ValidationError):
            ResourceRequest.model_validate({key: 0})
    with pytest.raises(ValidationError):
        ResourceRequest(accelerator="A100")
    other = ComputeResource(name="desk", cpus=12, gpus=1, accelerator="L4", memory_gb=7)
    assert len(other.assess(req).issues) == 2
    assert other.assess(ResourceRequest(gpus=2)).status == "blocked"
    assert limited.assess(ResourceRequest(gpus=1)).status == "unknown"
    assert limited.assess(ResourceRequest()).status == "fits"
    enough = ComputeResource(name="gpu", cpus=12, gpus=1, memory_gb=8, accelerator="A100")
    assert enough.assess(req).status == "fits"
    assert req.concurrent_memory_mb(48, 1) == 8000
    assert req.concurrent_memory_mb(48, None) == 32000
    assert ResourceRequest().concurrent_memory_mb(8, None) is None


@pytest.mark.parametrize(
    ("mask", "expected"),
    [(None, None), ("", 0), ("-1", 0), ("GPU-private, GPU-private", 1), ("1,2,-1,3", 2)],
)
def test_inventory_respects_host_affinity_and_grants_only_locally(mask, expected, monkeypatch):
    if mask is not None:
        monkeypatch.setenv("CUDA_VISIBLE_DEVICES", mask)
    compute.add({"kind": "local", "name": "desk", "max_cores": 99, "max_gpus": 1})
    compute.add({"kind": "slurm", "name": "campus", "max_cores": 99, "max_gpus": 10})
    compute.add({"kind": "ssh", "host": "private-host", "name": "other", "max_cores": 24})
    compute.add({**_CLOUD, "image_id": "ami-private"})
    compute.add(
        {"kind": "ibm", "name": "quantum", "account": "private-account", "instance": "private"}
    )
    monkeypatch.setattr(subprocess, "run", Mock(side_effect=AssertionError))
    monkeypatch.setattr(slurm, "resolve_gpu_budget", Mock(side_effect=AssertionError))
    snapshot = compute.resource_inventory()
    here, desk, campus, remote, cloud = snapshot.resources
    assert snapshot.services == (compute.ServiceReference("quantum", "ibm"),)
    assert here.cpus == desk.cpus == 4
    assert here.gpus == expected
    assert desk.gpus == (0 if expected == 0 else 1)
    assert campus.cpus == 99 and campus.gpus == 10
    assert remote.host is None and remote.cpus == 24
    assert cloud.route == "cloud" and cloud.prepared_image and cloud.max_workers == 8
    for resource in snapshot.resources:
        assert compute.get_resource(resource.name) == resource
    for name in ("quantum", "missing"):
        with pytest.raises(ConfigError, match="Unknown compute target"):
            compute.get_resource(name)
    result = resource_report.describe()
    assert result["schema"] == "chemrefine.resources/1"
    assert "private" not in json.dumps(result)
    assert all(row["status"] == "unassessed" for row in result["resources"])
    assert result["services"] == [{"name": "quantum", "kind": "ibm", "route": "check"}]


def _rows(config):
    return {item["name"]: item for item in resource_report.describe(str(config))["resources"]}


def test_real_gpu_fit_offline_never_touches_profiles_or_project(tmp_path, monkeypatch):
    source = tmp_path / "study"
    path = workflows.copy_workflow("host-guest", source)
    compute.add({"kind": "local", "name": "cpu", "max_cores": 8, "max_gpus": 0})
    compute.add({"kind": "slurm", "name": "cluster", "max_cores": 8, "max_gpus": 1})
    compute.add({"kind": "cloud", "name": "vm", "host": "very-private", "max_cores": 16})
    compute.add({**_CLOUD, "image_id": "ami-example", "gpus": 1, "accelerator": "A100"})
    compute.add(
        {"kind": "ibm", "name": "service", "account": "very-private", "instance": "private"}
    )

    def contents():
        return {p.relative_to(tmp_path): p.read_bytes() for p in tmp_path.rglob("*") if p.is_file()}

    before = contents()
    blocked = Mock(side_effect=AssertionError("inspection must remain offline"))
    monkeypatch.setattr(subprocess, "Popen", blocked)
    monkeypatch.setattr(slurm, "resolve_gpu_budget", blocked)
    monkeypatch.setattr(slurm, "dispatch_locally", blocked)
    monkeypatch.setattr(cloud_plan, "plan", blocked)
    rows = _rows(path)
    assert rows["here"]["status"] == "unknown"
    assert rows["cpu"]["status"] == "blocked"
    assert "Step 2" in rows["cpu"]["issues"][0]
    assert rows["cpu"]["steps"][1]["gpus"] == 1
    assert rows["cluster"]["status"] == rows["burst"]["status"] == "fits"
    assert rows["vm"]["status"] == "blocked" and rows["vm"]["route"] == "bookmark"
    assert "service" not in rows and "very-private" not in json.dumps(rows)
    assert contents() == before
    assert not (source / "outputs").exists()
    blocked.assert_not_called()


def test_cloud_fit_and_approved_planner_use_same_concurrent_memory_and_image(tmp_path):
    path = workflows.copy_workflow("first-run", tmp_path / "licensed")
    compute.add(_CLOUD)
    compute.add({**_CLOUD, "name": "prepared", "image_id": "ami-private", "memory_gb": 1})
    rows = _rows(path)
    assert "prepared cloud image" in rows["burst"]["issues"][0]
    assert cloud_plan.plan(compute.get_cloud("burst"), path.parent, 1)["image_required"]
    assert rows["prepared"]["status"] == "fits"
    template = path.parent / "templates/screen.inp"
    template.write_text(template.read_text() + "\n%maxcore 300\n")
    rows = _rows(path)
    assert rows["here"]["status"] == "unknown"
    assert "full concurrency" in rows["prepared"]["issues"][0]
    with pytest.raises(ConfigError, match="concurrent job memory"):
        cloud_plan.plan(compute.get_cloud("prepared"), path.parent, 1)
    template.write_text(template.read_text().replace("maxcore 300", "maxcore 3000"))
    assert "MB" in _rows(path)["prepared"]["issues"][0]


def test_missing_templates_invalid_configs_and_inline_jobs_never_invent_capacity(tmp_path):
    path = workflows.copy_workflow("first-run", tmp_path / "missing")
    (path.parent / "templates/screen.inp").unlink()
    row = _rows(path)["here"]
    assert row["status"] == "unknown" and "template" in row["unknowns"][0]
    path.write_text("steps: [{step: 1, engine: fake}]")
    assert "no scheduler layout" in _rows(path)["here"]["unknowns"][0]
    path.write_text("bad: [PRIVATE")
    with pytest.raises(ConfigError, match="validate") as error:
        _rows(path)
    assert "PRIVATE" not in str(error.value)


def test_explicit_dispatch_and_budget_rules_stay_in_sync(tmp_path, monkeypatch):
    path = workflows.copy_workflow("pyscf-water", tmp_path / "water")
    compute.add({"kind": "slurm", "name": "cluster", "max_cores": 2})
    compute.add(_CLOUD)
    config = load_config(path)
    bound = bind_compute(config, "here")
    rows = _rows(path)
    assert rows["here"]["max_cores"] == bound.max_cores == 4
    assert rows["here"]["steps"][0]["cpus_per_task"] == 4
    assert rows["burst"]["status"] == "fits"
    monkeypatch.setattr(slurm, "sbatch_available", lambda: False)
    assert "sbatch" in _rows(path)["cluster"]["issues"][0]
    path.write_text(path.read_text() + "\ndispatch: slurm\n")
    assert all(row["status"] == "blocked" for row in _rows(path).values())


def test_scheduler_diagnostic_cannot_disclose_option_values(tmp_path, monkeypatch):
    from chemrefine.engines.api import get_engine

    path = workflows.copy_workflow("pyscf-water", tmp_path / "water")
    engine = type(get_engine("pyscf"))
    monkeypatch.setattr(engine, "memory_mb", Mock(side_effect=ConfigError("PRIVATE")))
    row = resource_report.workflow_fit(
        load_config(path), compute.get_resource("here"), sbatch=False
    )
    assert row["status"] == "blocked" and "PRIVATE" not in json.dumps(row)


def test_variant_is_inspected_without_converting_a_hardware_request_to_compute(
    tmp_path, monkeypatch
):
    """The parent describes external work. Its selected adapter owns the job shape."""
    from chemrefine import resource_jobs
    from chemrefine.engines.api import get_engine

    class Variant:
        def hardware_targets(self, step):
            return ("PRIVATE-device",)

        def for_step(self, step):
            return get_engine(step.engine)

    path = workflows.copy_workflow("pyscf-water", tmp_path / "study")
    compute.add({**_CLOUD, "image_id": "ami-example"})
    monkeypatch.setattr(resource_jobs, "get_engine", lambda name: Variant())
    rows = _rows(path)
    assert rows["here"]["status"] == "unknown"
    assert "hardware authorization" in rows["here"]["unknowns"][0]
    assert rows["here"]["steps"][0]["cpus_per_task"] == 4
    assert rows["burst"]["status"] == "blocked"
    assert "PRIVATE-device" not in json.dumps(rows)
    with pytest.raises(ConfigError, match="separate hardware submission"):
        cloud_plan.plan(compute.get_cloud("burst"), path.parent, 1)
