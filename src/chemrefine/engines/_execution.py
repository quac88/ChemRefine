"""Run a batch of per-structure jobs under the CPU + GPU budget.

Engine-independent submission: given an engine's per-structure inputs plus the few
primitives it exposes (``run_block`` / ``pal`` / ``gpus`` / ``output_globs`` /
``output_dirs`` / ``extra_header_fields`` — the :class:`~chemrefine.engines.api.JobExecutable`
surface), build one SLURM script per structure — or a single job array — and run them locally
or via ``sbatch`` under :mod:`chemrefine.throttle`. This is the engine subsystem's scheduler,
composing the flat generic infra (:mod:`chemrefine.slurm` + :mod:`chemrefine.throttle`); a
:class:`~chemrefine.engines._job.JobEngine` provides only the primitives and delegates its
``submit`` here, so submission is not duplicated per engine.
"""

from __future__ import annotations

import logging
from collections import deque
from collections.abc import Collection, Sequence
from dataclasses import dataclass
from pathlib import Path
from typing import NamedTuple

from chemrefine import _decisions, execution, io, slurm, throttle
from chemrefine.engines.api import NULL_SINK, CompletionSink, JobExecutable, sweep
from chemrefine.errors import ChemRefineError, ConfigError, JobSubmissionError
from chemrefine.state import JobBatch, JobTriple, StepContext, StepInputs

logger = logging.getLogger(__name__)

# Throttler poll cadence. SLURM ``squeue`` is expensive and jobs are minutes-long, so
# poll slowly; background local processes finish in well under a second, so poll fast.
_SLURM_POLL_SECONDS = 10.0
_LOCAL_POLL_SECONDS = 0.25


def _header_name(engine: JobExecutable, ctx: StepContext) -> str:
    """The SLURM header for this step: :func:`chemrefine.slurm.header_name_for_step`.

    The engine answers the GPU demand from the step's validated options; the rule that
    turns the answer into a header name is the scheduler's and the validator's alike.
    """
    return slurm.header_name_for_step(
        ctx.step_cfg.slurm_template, gpus=engine.gpus(ctx), default=ctx.slurm_template
    )


class BatchShape(NamedTuple):
    """One job's shape as the scheduler charges it: SLURM tasks x cores each, and GPUs."""

    ntasks: int
    cpus_per_task: int
    gpus: int

    @property
    def cores(self) -> int:
        """The cores one job is charged against ``max_cores`` — the layout's product."""
        return self.ntasks * self.cpus_per_task


def check_batch(
    engine: JobExecutable,
    ctx: StepContext,
    *,
    local: bool,
    gpu_budget: int | None,
) -> BatchShape:
    """One step's job shape, refused where it cannot run within the budget.

    The layout must name at least one task and one core, its product must fit
    ``max_cores``, local dispatch runs one GPU per job, and the GPUs a job needs must fit
    ``gpu_budget`` — ``None`` where no bound is known (``chemrefine validate`` with
    ``max_gpus`` unset). Every batch's plan asks this (:meth:`BatchPlan.of`), which the run
    also builds at t=0 for every step that may submit, and ``validate`` asks it against the
    part of the budget no host decides.

    The core count is the engine's ``slurm_layout`` product, not a bare ``pal``: the
    default layout carries the ``min(pal, max_cores)`` clamp itself, and a layout that
    *names* both factors (an MPI x threads step) cannot be clamped by squeezing the product
    — the factorization is the job's shape — so exceeding the budget is refused rather than
    reshaped.
    """
    ntasks, cpus_per_task = engine.slurm_layout(ctx)
    if ntasks < 1 or cpus_per_task < 1:
        raise ChemRefineError(
            f"step {ctx.step_cfg.step}: engine laid out {ntasks} task(s) x "
            f"{cpus_per_task} cpu(s); both must be at least 1"
        )
    shape = BatchShape(ntasks, cpus_per_task, engine.gpus(ctx))
    if shape.gpus < 0:
        # Registering a negative charge would fail after starting a process.
        raise ValueError(f"gpus must be >= 0; got {shape.gpus}")
    expected = "accept"
    if shape.cores > ctx.max_cores:
        expected = "cores"
    elif local and shape.gpus > 1:
        expected = "local-gpus"
    elif gpu_budget is not None and shape.gpus > gpu_budget:
        expected = "gpus"
    layout = _decisions.Layout(*shape, ctx.max_cores, gpu_budget, local)
    verdict = _decisions.resource_choice(layout, expected, (*shape, ctx.max_cores, gpu_budget))
    if verdict == "cores":
        raise ConfigError(
            f"step {ctx.step_cfg.step} lays out {ntasks} task(s) x {cpus_per_task} "
            f"cpu(s) = {shape.cores} cores, more than max_cores={ctx.max_cores}; lower the "
            f"step's cores/nprocs or raise max_cores"
        )
    if verdict == "local-gpus":
        # `Throttler.assign_device` hands out a single device index per job and
        # `_submit_one` exports it as one `CUDA_VISIBLE_DEVICES` value, so a job asking
        # for several local GPUs would be charged for all of them but pinned to one —
        # refused rather than under-provisioned.
        raise ConfigError(
            f"step {ctx.step_cfg.step} requests {shape.gpus} GPUs, but local dispatch pins "
            f"one device per job; run this step under SLURM or set `options.device: cpu`"
        )
    if verdict == "gpus":
        # A config mistake (e.g. `max_gpus: 0` with a CUDA step) is a ConfigError with
        # its documented exit code, not the throttler's traceback.
        raise ConfigError(
            f"step {ctx.step_cfg.step} needs {shape.gpus} GPU(s) but the budget is "
            f"{gpu_budget}; raise `max_gpus` or set `options.device: cpu`"
        )
    return shape


@dataclass(frozen=True)
class BatchPlan:
    """One step's batch, resolved once and reused by every job of it.

    Only the values that cost something to derive or that the budget checks depend on. The
    step label and operation stay off it: they are one-liners off the ``ctx`` that
    :func:`_submit_one` already receives, and copying them here would be a second place for
    them to be read from.
    """

    header: slurm.SlurmHeader
    """The step's SLURM header, parsed once for the batch. Every job script of it is built
    from this parse, so the header the plan was checked with is the one each script
    carries, and an edit reaches the step's next batch."""
    shape: BatchShape
    memory_mb: int | None
    single_node: bool
    local: bool
    gpu_budget: throttle.GpuBudget

    @classmethod
    def of(
        cls,
        engine: JobExecutable,
        ctx: StepContext,
        *,
        local: bool,
        gpu_budget: throttle.GpuBudget,
    ) -> BatchPlan:
        """This step's plan, **validated**: its SLURM header, its job shape, its budget.

        Built before the array/queue fork, so a step is judged by its configuration and not
        by the path it takes — and by the run at t=0 for every step that may submit
        (:func:`chemrefine.step.preflight_batches`), so a plan the scheduler refuses stops
        the run before any step has computed. The header is read first, so one that is
        missing — which a GPU step can be without ever naming its header — unreadable or not
        UTF-8 text reports itself before anything about cores or GPUs.
        """
        header = slurm.read_header(ctx.template_dir / _header_name(engine, ctx))
        shape = check_batch(engine, ctx, local=local, gpu_budget=gpu_budget.count)
        return cls(
            header=header,
            shape=shape,
            memory_mb=engine.memory_mb(ctx),
            single_node=engine.single_node(ctx),
            local=local,
            gpu_budget=gpu_budget,
        )


def run_batch(
    engine: JobExecutable,
    inputs: StepInputs,
    ctx: StepContext,
    *,
    sink: CompletionSink = NULL_SINK,
) -> JobBatch:
    """Submit one SLURM job per structure under the CPU+GPU budget, then block.

    Blocks until every job finishes (success or failure). With ``slurm_array`` set
    (and a real SLURM host) the whole batch goes out as job array(s) — see
    :func:`_run_array`.

    ``sink`` hears each job the moment it finishes, and any follow-up work it asks for joins
    the same queue — so a retry lands in the slot its own failed job just freed instead of
    waiting for the whole batch to drain. It defaults to
    :data:`~chemrefine.engines.api.NULL_SINK`, which hears nothing and asks for nothing; that
    is the *only* difference between running a batch and streaming one, so there is one
    submission loop rather than two.

    The array path cannot report completions per task (it maps every input to the parent
    array id), so it drives the sink over the whole batch once it has drained and submits the
    follow-ups as another batch. Correct, but without the overlap.
    """
    local = slurm.dispatch_locally(ctx.dispatch)
    plan = BatchPlan.of(
        engine, ctx, local=local, gpu_budget=slurm.resolve_gpu_budget(ctx.max_gpus, local=local)
    )
    if ctx.slurm_array and not local:
        batch = _run_array(engine, plan, inputs, ctx)
        if follow := sweep(inputs, sink):
            more = run_batch(engine, StepInputs(follow), ctx, sink=sink)
            batch = JobBatch(jobs={**batch.jobs, **more.jobs})
        return batch
    throttler = throttle.Throttler(
        max_cores=ctx.max_cores,
        gpus=plan.gpu_budget,
        poll_interval=_LOCAL_POLL_SECONDS if local else _SLURM_POLL_SECONDS,
    )
    try:
        jobs = _run_queue(engine, plan, ctx, throttler, inputs, sink)
    except BaseException:
        # Any job still active here means the stack is unwinding on an exception — a
        # ThrottleTimeoutError, a mid-batch JobSubmissionError, a KeyboardInterrupt.
        # Local jobs are real background processes owned by this interpreter, so
        # leaving them running would orphan compute that keeps competing for the
        # cores of whatever the user runs next. (SLURM jobs run on: the resume fence
        # waits for them on their leases, and finds one whose id never reached the ledger
        # by the batch's tag, on record since before the first was asked for — see
        # `lease_batch`.)
        slurm.terminate_local_jobs(throttler.active_jobs)
        # The local jobs just died with their leases' reason; the SLURM ones run on,
        # so their leases stay — they are what the resume fence reads once this
        # process, and the run lock it held, are gone. The exception in flight is the
        # batch's answer, so a release the output tree refuses is logged beside it.
        with io.cleanup():
            slurm.release_leases(ctx.step_dir, keep_slurm=True)
        raise
    slurm.release_leases(ctx.step_dir)
    return JobBatch(jobs=jobs)


def _intent(
    ctx: StepContext,
    plan: BatchPlan,
    jobs: Sequence[JobTriple],
    script_path: Path,
    *,
    batch: str | None,
    array: bool,
) -> str | None:
    """Identify this submission separately from later retries of the same inputs."""
    return execution.intent(
        ctx,
        jobs,
        script_path,
        local=plan.local,
        batch=batch,
        array=array,
        ntasks=plan.shape.ntasks,
        cpus_per_task=plan.shape.cpus_per_task,
        gpus=plan.shape.gpus,
        memory_mb=plan.memory_mb,
    )


def _check_receipt(job_id: str, active: Collection[str]) -> None:
    """Stop before two submissions share a charge or a poll result."""
    if job_id in active:
        # Keep the batch tag on disk so recovery can find both jobs by name.
        raise JobSubmissionError(f"scheduler returned duplicate active job ID {job_id}")


def _submit_one(
    engine: JobExecutable,
    plan: BatchPlan,
    ctx: StepContext,
    throttler: throttle.Throttler,
    job: JobTriple,
    batch: str | None,
) -> str:
    """Build one job's script, submit it, charge it to the budget; return its job id.

    :func:`_run_queue` has already established that the budget has room, which is also
    :meth:`~chemrefine.throttle.Throttler.assign_device`'s documented precondition — so this
    does not ask a second time. ``batch`` is the tag the batch is on record under, ``None``
    for one the plan runs locally.
    """
    inp, out, sid = job
    # Pin a free GPU per local job so concurrent CUDA jobs don't collide on device
    # 0; under SLURM the scheduler sets CUDA_VISIBLE_DEVICES itself.
    device = throttler.assign_device() if (plan.local and plan.shape.gpus) else None
    env = {"CUDA_VISIBLE_DEVICES": device} if device is not None else None
    script_path = inp.with_suffix(".slurm")
    slurm.build_script(
        job_name=inp.stem,
        ntasks=plan.shape.ntasks,
        cpus_per_task=plan.shape.cpus_per_task,
        memory_mb=plan.memory_mb,
        single_node=plan.single_node,
        slurm_header=plan.header,
        script_path=script_path,
        input_path=inp,
        output_dir=out.parent,
        scratch_dir=ctx.scratch_dir,
        run_block=engine.run_block(ctx, inp, out),
        engine=ctx.step_cfg.engine,
        operation=ctx.operation or "",
        step=ctx.step_cfg.step,
        structure_id=sid,
        step_label=ctx.step_cfg.dir_name(),
        output_globs=engine.output_globs,
        output_dirs=engine.output_dirs(ctx),
        extra_header_fields=engine.extra_header_fields(ctx),
    )
    # Pin the dispatch selected when accounting for GPUs and leasing this batch.
    attempt = _intent(ctx, plan, [job], script_path, batch=batch, array=False)
    job_id = slurm.submit(
        script_path, batch=batch, env=env, dispatch="local" if plan.local else "slurm"
    )
    _check_receipt(job_id, throttler.active_jobs)
    throttler.register(job_id, plan.shape.cores, gpus=plan.shape.gpus, device=device)
    execution.accepted(attempt, job_id, pid=slurm.local_pid(job_id) if plan.local else None)
    # Leased before anyone waits on it, so the record survives a driver that dies without
    # unwinding — the case the resume fence exists for. Registered first, so a local job
    # whose ledger write fails is in the set the unwind terminates; a SLURM one is on
    # record under the batch's tag whether or not this write lands.
    slurm.record_leases(ctx.step_dir, throttler.active_jobs, batch=batch)
    logger.info(
        "submitted %s as job %s (cores=%d, gpus=%d)",
        inp.name,
        job_id,
        plan.shape.cores,
        plan.shape.gpus,
    )
    return job_id


def _run_queue(
    engine: JobExecutable,
    plan: BatchPlan,
    ctx: StepContext,
    throttler: throttle.Throttler,
    inputs: StepInputs,
    sink: CompletionSink,
) -> dict[Path, str]:
    """Submit under the budget, handing each job to ``sink`` as it finishes.

    **The one submission loop.** Fill every free slot, wait for a completion, tell the sink,
    repeat — which is a plain batch when the sink asks for nothing and a streamed one when it
    does. The queue is a ``deque`` rather than a fixed sequence precisely so the sink can add
    to it: a structure that failed to converge asks for a re-run, and that re-run goes into
    the slot the failed job just freed instead of waiting for the rest of the batch.

    Follow-ups go to the **back** — original work is known to be needed, a follow-up is
    speculative, and the submission log then still reads in manifest order.

    Returns input path → job id. A structure that was re-run appears once, under its latest
    attempt: the mapping is an opaque handle (:class:`~chemrefine.state.JobBatch`) that
    nothing reads back.
    """
    pending: deque[JobTriple] = deque(inputs.files)
    # On record before the scheduler is asked for the first job: a job it accepts is named
    # by the batch's tag from that moment, whatever becomes of its id or of this driver.
    batch = slurm.lease_batch(ctx.step_dir) if pending and not plan.local else None
    jobs: dict[Path, str] = {}
    index: dict[str, JobTriple] = {}
    while pending or throttler.active_jobs:
        while pending and throttler.has_room(plan.shape.cores, gpus_needed=plan.shape.gpus):
            job = pending.popleft()
            jobs[job[0]] = job_id = _submit_one(engine, plan, ctx, throttler, job, batch)
            index[job_id] = job
        if pending and not throttler.active_jobs:
            # Unreachable: `pal` is clamped to `max_cores` and the GPU budget is checked
            # before the loop, so an empty throttler always has room and the inner loop
            # above will have submitted something. An assertion about this function, not a
            # complaint about the config — those were made above, with their own exit code.
            # Raising rather than breaking because the alternative is silence: the jobs
            # would never be submitted and the failure would surface two layers away, as a
            # missing result for a structure nobody can see was skipped.
            raise ChemRefineError(
                f"step {ctx.step_cfg.step}: {len(pending)} job(s) left unsubmitted with "
                f"nothing running — {plan.shape.cores} cores + {plan.shape.gpus} gpu(s) against a "
                f"budget of {throttler.max_cores} + {throttler.max_gpus}"
            )
        if pending:
            # The only account of *why* nothing is being submitted. Once per wait rather than
            # once per poll: the local cadence is 0.25 s, which would make it noise.
            logger.debug(
                "waiting on budget: cores %d+%d/%d, gpus %d+%d/%d",
                throttler.cores_in_use,
                plan.shape.cores,
                throttler.max_cores,
                throttler.gpus_in_use,
                plan.shape.gpus,
                throttler.max_gpus,
            )
        done = throttler.wait_for_completion(
            finished=slurm.finished_jobs, max_wait_seconds=ctx.job_timeout_seconds
        )
        # The sink can replace an input for a retry or fail while parsing another
        # result. Record every completed dispatch before any of those effects.
        execution.drained(done)
        for job_id in done:
            pending.extend(sink.on_complete(index.pop(job_id)))
    return jobs


def _array_wave(plan: BatchPlan, ctx: StepContext, remaining: int) -> tuple[int, int]:
    """Return the number of concurrent arrays and each array's positive task cap."""
    cores, gpus = plan.shape.cores, plan.shape.gpus
    slots = ctx.max_cores // cores
    if gpus and ctx.max_gpus is not None:
        slots = min(slots, ctx.max_gpus // gpus)
    # Preflight established that a whole job fits. Never round a zero share
    # up to one across all chunks, since each array can start independently.
    width = min(remaining, slots)
    wave = _decisions.ArrayWave((cores, gpus), ctx.max_cores, ctx.max_gpus, remaining)
    return _decisions.resource_choice(
        wave, (width, slots // width), (cores, gpus, ctx.max_cores, ctx.max_gpus, remaining)
    )


def _run_array(
    engine: JobExecutable, plan: BatchPlan, inputs: StepInputs, ctx: StepContext
) -> JobBatch:
    """Submit the whole batch as SLURM job array(s); block until they drain.

    SLURM enforces a separate ``%limit`` for every array. Share the CPU and explicit
    GPU budgets across concurrent arrays. If there are more chunks than slots, wait
    for the current group to drain before submitting another. One batch tag covers
    every group, including a job whose ID never reached the driver.

    The run block is rendered **once** against sentinel paths whose *names* are the bash
    variables the script resolves per task — every engine's ``run_block`` uses only
    ``.name``, so it composes unchanged. GPU placement is the scheduler's (``--gres`` in
    the cuda header), as on the per-job path.

    Takes the same :class:`BatchPlan` the queue path does, so an array runs under the
    header and core count the budget was checked against.
    """
    if not inputs.files:
        return JobBatch(jobs={})
    step_label = ctx.step_cfg.dir_name()
    # The shared array script + manifests live at the step dir; each task resolves its
    # own per-structure dir (dirname of its output) at runtime.
    output_dir = ctx.step_dir
    script_path = output_dir / f"{step_label}_array.slurm"
    slurm.build_array_script(
        step_label=step_label,
        ntasks=plan.shape.ntasks,
        cpus_per_task=plan.shape.cpus_per_task,
        memory_mb=plan.memory_mb,
        single_node=plan.single_node,
        slurm_header=plan.header,
        script_path=script_path,
        output_dir=output_dir,
        scratch_dir=ctx.scratch_dir,
        run_block=engine.run_block(ctx, Path("$INP_NAME"), Path("$OUT_NAME")),
        engine=ctx.step_cfg.engine,
        operation=ctx.operation or "",
        step=ctx.step_cfg.step,
        output_globs=engine.output_globs,
        output_dirs=engine.output_dirs(ctx),
        extra_header_fields=engine.extra_header_fields(ctx),
    )

    manifests = slurm.write_array_manifests(inputs.files, output_dir, step_label=step_label)
    jobs: dict[Path, str] = {}
    batch = None
    start = 0
    while start < len(manifests):
        width, limit = _array_wave(plan, ctx, len(manifests) - start)
        if batch is None:
            batch = slurm.lease_batch(output_dir)
        submitted: list[str] = []
        for manifest, chunk in manifests[start : start + width]:
            attempt = _intent(ctx, plan, chunk, script_path, batch=batch, array=True)
            parent_id = slurm.submit_array(
                script_path,
                n_tasks=len(chunk),
                max_concurrent=limit,
                manifest=manifest,
                batch=batch,
            )
            _check_receipt(parent_id, submitted)
            submitted.append(parent_id)
            execution.accepted(attempt, parent_id, pid=None)
            slurm.record_leases(output_dir, submitted, batch=batch)
            for inp, _out, _sid in chunk:
                jobs[inp] = parent_id
            logger.info(
                "submitted %s as array %s (%d tasks, cores=%d, max %d concurrent)",
                step_label,
                parent_id,
                len(chunk),
                plan.shape.cores,
                limit,
            )

        slurm.wait_for_jobs(
            set(submitted),
            poll_interval=_SLURM_POLL_SECONDS,
            poll=slurm.poll_jobs,
            max_wait_seconds=ctx.job_timeout_seconds,
        )
        execution.drained(submitted)
        start += width
    # A drained array's leases are spent; an *interrupted* wait skips this on purpose —
    # array jobs are all SLURM's, and their leases are the resume fence's evidence.
    slurm.release_leases(output_dir)
    return JobBatch(jobs=jobs)
