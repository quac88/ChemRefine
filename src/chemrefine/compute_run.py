"""Resolve a private compute selection before a run can alter its output tree."""

from __future__ import annotations

from chemrefine import slurm
from chemrefine.compute import get_target
from chemrefine.config import Config
from chemrefine.errors import ConfigError


def bind_compute(config: Config, name: str) -> Config:
    """Pin placement and narrow a run's budgets in the launcher and the child CLI.

    The workflow and any explicit budget overrides are already validated. A target
    may constrain them further. A remote bookmark never grants a local fallback.
    """
    target = get_target(name)
    if target.kind not in ("local", "slurm"):
        raise ConfigError(
            f"Compute target {name!r} needs remote staging, which is not yet supported. "
            "Run ChemRefine on the destination host."
        )
    if config.dispatch not in ("auto", target.kind):
        raise ConfigError(
            f"Compute target {name!r} requires dispatch: {target.kind}, "
            f"but the workflow specifies dispatch: {config.dispatch}."
        )
    # The scheduler in this branch cannot enforce one limit across split arrays.
    if target.kind == "slurm" and config.slurm_array:
        raise ConfigError(
            "Slurm compute profiles cannot enforce shared limits across multiple job arrays. "
            "Set slurm_array: false to submit individual jobs within the profile limits."
        )
    # Check sbatch before run/rerun can invalidate caches or the GUI can spawn a child.
    local = slurm.dispatch_locally(target.kind)
    gpus = config.max_gpus
    if target.max_gpus is not None:
        # A positive explicit limit would replace local autodetection. A profile
        # ceiling must never turn one detected device into several.
        if gpus is None and local and target.max_gpus > 0:
            gpus = slurm.resolve_gpu_budget(None, local=True).count
        gpus = target.max_gpus if gpus is None else min(gpus, target.max_gpus)
    bounded = config.with_budgets(max_cores=min(config.max_cores, target.max_cores), max_gpus=gpus)
    return Config.model_validate(bounded.model_copy(update={"dispatch": target.kind}))
