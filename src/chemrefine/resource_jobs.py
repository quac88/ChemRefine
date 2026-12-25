"""Adapt registered engine capabilities to compute requirements without opening providers."""

from __future__ import annotations

from typing import Protocol, runtime_checkable

from chemrefine.config import StepConfig
from chemrefine.engines.api import CalculationEngine, JobExecutable, get_engine
from chemrefine.resources import ResourceRequest
from chemrefine.state import StepContext


@runtime_checkable
class _StepVariant(Protocol):
    """An engine that exposes a different job adapter for a particular operation."""

    def for_step(self, step: StepConfig) -> CalculationEngine:
        """Return the adapter before resolving templates and parallel layout."""
        ...


@runtime_checkable
class _HardwareTargets(Protocol):
    """A provider may require an independent, explicit hardware grant."""

    def hardware_targets(self, step: StepConfig) -> tuple[str, ...]:
        """Describe new hardware submissions without looking up credentials."""
        ...


def engine_requirements(step: StepConfig) -> tuple[CalculationEngine, bool]:
    """Read service demand on the parent before selecting the operation's job adapter."""
    engine = get_engine(step.engine)
    hardware = isinstance(engine, _HardwareTargets) and bool(engine.hardware_targets(step))
    return (engine.for_step(step) if isinstance(engine, _StepVariant) else engine), hardware


def job_request(engine: JobExecutable, ctx: StepContext, *, local: bool) -> ResourceRequest:
    """Use the scheduler's actual layout check, including any engine-specific clamping."""
    from chemrefine.engines import check_batch

    shape = check_batch(engine, ctx, local=local, gpu_budget=ctx.max_gpus)
    return ResourceRequest(
        ntasks=shape.ntasks,
        cpus_per_task=shape.cpus_per_task,
        gpus=shape.gpus,
        memory_mb=engine.memory_mb(ctx),
    )
