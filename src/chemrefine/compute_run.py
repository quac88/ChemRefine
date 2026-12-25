"""Resolve a private compute selection before a run can alter its output tree."""

from __future__ import annotations

from chemrefine import compute, slurm
from chemrefine.config import Config
from chemrefine.errors import ConfigError
from chemrefine.resources import ComputeResource


def _bounded(config: Config, resource: ComputeResource) -> Config:
    """Check the run route and cap validated workflow budgets after any overrides."""
    if resource.kind == "elastic":
        raise ConfigError(
            f"Compute target {resource.name!r} requires a separate cloud plan and approval. "
            "Use 'chemrefine cloud plan' to review the deployment."
        )
    if resource.route != "run":
        raise ConfigError(
            f"Compute target {resource.name!r} needs remote staging, which is not yet supported. "
            "Run ChemRefine on the destination host."
        )
    if config.dispatch not in ("auto", resource.kind):
        raise ConfigError(
            f"Compute target {resource.name!r} requires dispatch: {resource.kind}, "
            f"but the workflow specifies dispatch: {config.dispatch}."
        )
    # The scheduler in this branch cannot enforce one limit across split arrays.
    if resource.kind == "slurm" and config.slurm_array:
        raise ConfigError(
            "Slurm compute profiles cannot enforce shared limits across multiple job arrays. "
            "Set slurm_array: false to submit individual jobs within the profile limits."
        )
    cores, gpus = resource.limits(max_cores=config.max_cores, max_gpus=config.max_gpus)
    bounded = config.model_copy(
        update={"dispatch": resource.kind, "max_cores": cores, "max_gpus": gpus}
    )
    return Config.model_validate(bounded)


def placement(config: Config, resource: ComputeResource, *, sbatch: bool) -> Config:
    """Preview pinned dispatch and budget ceilings using only supplied facts."""
    bounded = _bounded(config, resource)
    if bounded.dispatch == "slurm" and not sbatch:
        raise ConfigError("Slurm placement requires sbatch on PATH.")
    return bounded


def bind_resource(config: Config, resource: ComputeResource) -> Config:
    """Verify dispatch and preserve local GPU autodetection under a positive ceiling."""
    bounded = _bounded(config, resource)
    local = slurm.dispatch_locally(bounded.dispatch)
    if local and config.max_gpus is None and bounded.max_gpus:
        detected = slurm.resolve_gpu_budget(None, local=True).count
        return bounded.with_budgets(max_gpus=min(detected, bounded.max_gpus))
    return bounded


def bind_compute(config: Config, name: str) -> Config:
    """Resolve the private name on each call, including in the detached child CLI."""
    return bind_resource(config, compute.get_resource(name))
