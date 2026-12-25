"""Offline comparisons of saved workflow requirements against compute resources.

The public report is distinct from the private profile editor. No checking of
credentials, queue reachability, device discovery, staging or job submission occurs.
"""

from __future__ import annotations

from typing import TYPE_CHECKING, Any

from chemrefine import compute, io
from chemrefine.errors import ChemRefineError, ConfigError
from chemrefine.resources import ComputeResource, ResourceFit, ResourceRequest

if TYPE_CHECKING:
    from chemrefine.config import Config

SCHEMA = "chemrefine.resources/1"


def _row(resource: ComputeResource) -> dict[str, Any]:
    """Serialize only the operator-facing limits. No profile storage or SDK payloads."""
    basis = "host" if resource.name == "here" else "profile"
    return {
        **resource.model_dump(mode="json"),
        "route": resource.route,
        "basis": "request" if resource.route == "cloud" else basis,
        "status": "unassessed",
        "issues": [],
        "unknowns": [],
        "steps": [],
    }


def _placement(config: Config, resource: ComputeResource, sbatch: bool) -> Config:
    """Project the run's limits without probing or allocating a device."""
    from chemrefine.compute_run import placement
    from chemrefine.config import Config

    if resource.route != "cloud":
        return placement(config, resource, sbatch=sbatch)
    if config.dispatch == "slurm":
        raise ConfigError("Cloud workers require dispatch: local or auto.")
    cores, gpus = resource.limits(config.max_cores, config.max_gpus)
    return Config.model_validate(
        config.model_copy(update={"dispatch": "local", "max_cores": cores, "max_gpus": gpus})
    )


def workflow_fit(config: Config, resource: ComputeResource, *, sbatch: bool) -> dict[str, Any]:
    """Check every possible job in a validated config. Does not predict cache reuse.

    Compare the effective job shape per step, distinct from whole-run concurrency
    and from live resource availability. Run and cloud admission remain separate.
    """
    from chemrefine import cloud_worker
    from chemrefine.engines.api import JobExecutable, TemplateDriven
    from chemrefine.resource_jobs import engine_requirements, job_request
    from chemrefine.state import PipelineState
    from chemrefine.step import build_context

    row = _row(resource)
    try:
        bounded = _placement(config, resource, sbatch)
    except ConfigError as exc:
        return {**row, "status": "blocked", "issues": [str(exc)]}
    row.update(max_cores=bounded.max_cores, max_gpus=bounded.max_gpus)
    issues: list[str] = row["issues"]
    unknowns: list[str] = row["unknowns"]
    needs_gpu = False
    for step in bounded.steps:
        engine, hardware = engine_requirements(step)
        label = f"Step {step.step}"
        if hardware:
            if resource.route == "cloud":
                issues.append(
                    f"{label} requires separate hardware access unavailable on cloud workers."
                )
            else:
                unknowns.append(f"{label} requires independent hardware authorization.")
        if not isinstance(engine, JobExecutable):
            unknowns.append(f"{label} has no scheduler layout.")
            continue
        ctx = build_context(bounded, step, PipelineState(), engine)
        if isinstance(engine, TemplateDriven) and (
            ctx.template is None or not io.file_there(ctx.template)
        ):
            unknowns.append(f"{label} needs a template to determine its job requirements.")
            continue
        try:
            request = job_request(engine, ctx, local=resource.kind != "slurm")
        except (ChemRefineError, ValueError):
            # Explain refusals with numbers, never arbitrary engine diagnostics or paths.
            try:
                tasks, threads = engine.slurm_layout(ctx)
                request = ResourceRequest(
                    ntasks=tasks,
                    cpus_per_task=threads,
                    gpus=engine.gpus(ctx),
                    memory_mb=engine.memory_mb(ctx),
                )
            except (ChemRefineError, ValueError):
                issues.append(f"{label} has an invalid job layout. Validate the step settings.")
                continue
            gpu_limit = "auto" if bounded.max_gpus is None else str(bounded.max_gpus)
            issues.append(
                f"{label} cannot use this layout. CPU demand {request.cpus} "
                f"(limit {bounded.max_cores}), GPU demand {request.gpus} (limit {gpu_limit})."
            )
            row["steps"].append({"step": step.step, "engine": step.engine, **request.model_dump()})
            continue
        row["steps"].append({"step": step.step, "engine": step.engine, **request.model_dump()})
        needs_gpu |= request.gpus > 0
        fit = resource.assess(request)
        issues.extend(f"{label} — {item}" for item in fit.issues)
        unknowns.extend(f"{label} — {item}" for item in fit.unknowns)
        demand = request.concurrent_memory_mb(bounded.max_cores, bounded.max_gpus)
        if not fit.issues and demand and resource.memory_gb and demand > resource.memory_gb * 1000:
            issues.append(f"{label} needs {demand} MB at full concurrency. Reduce max_cores.")
    engines = {step.engine for step in bounded.steps}
    if resource.route == "cloud" and cloud_worker.requires_image(
        engines, needs_gpu=needs_gpu, prepared=resource.prepared_image
    ):
        issues.append("The selected engines or devices require a prepared cloud image.")
    row["status"] = ResourceFit(issues=tuple(issues), unknowns=tuple(unknowns)).status
    return row


def describe(config_path: str | None = None) -> dict[str, Any]:
    """List capabilities, optionally comparing a saved workflow with each worker."""
    snapshot = compute.resource_inventory()
    if config_path is None:
        rows = [_row(resource) for resource in snapshot.resources]
    else:
        from chemrefine.validate import validate_config_file

        report = validate_config_file(io.expand_user_path(config_path))
        if report.config is None:
            raise ConfigError("Cannot inspect this workflow. Run chemrefine validate first.")
        rows = [
            workflow_fit(report.config, resource, sbatch=snapshot.sbatch)
            for resource in snapshot.resources
        ]
    return {
        "schema": SCHEMA,
        "resources": rows,
        "services": [
            {"name": service.name, "kind": service.kind, "route": "check"}
            for service in snapshot.services
        ],
    }
