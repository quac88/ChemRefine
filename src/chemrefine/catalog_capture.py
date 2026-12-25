"""Read a single completed execution without locking, provisioning or repairing its tree."""

from __future__ import annotations

import hashlib
import re
from pathlib import Path
from typing import Any, TypedDict

from chemrefine import (
    cache,
    execution_history,
    ids,
    inspection,
    io,
    job_log,
    pipeline,
    scientific,
    slurm,
)
from chemrefine.catalog_models import (
    Attempt,
    Observation,
    PathGroup,
    ResultManifest,
    SourceFrame,
    Stage,
    Task,
)
from chemrefine.config import Config, StepConfig
from chemrefine.engines.api import (
    ArtifactEngine,
    OptionsDeclaring,
    OutputValidating,
    StructureArtifacts,
    get_step_engine,
    plan_inputs,
)
from chemrefine.errors import ChemRefineError, ConfigError
from chemrefine.state import PipelineState, StepInputs, Structure
from chemrefine.step import build_context

_Record = dict[str, Any]


def _require(condition: bool) -> None:
    """Refuse a partial or inconsistent snapshot without disclosing private values."""
    if not condition:
        raise ValueError("Inconsistent run evidence")


def _latest(config: Config) -> _Record:
    """Only the newest run may describe the current files, even after a failed retry."""
    summary = execution_history.history(config, limit=1)
    _require(bool(summary["runs"]) and not summary["pending"])
    latest = summary["runs"][0]
    _require(latest["status"] == "completed" and latest["ended_at"] is not None)
    detail = execution_history.history(config, run_id=latest["run_id"])
    run: _Record = detail["runs"][0]
    _require(not detail["pending"] and not pipeline.lock_status(config.output_dir).held)
    _require(
        run["attempt_count"] == len(run["attempts"])
        and run == {**latest, "attempts": run["attempts"]}
    )
    return run


def _effective(config: Config, run: _Record) -> Config:
    """Reconstruct execution-only overrides from history without looking up a profile."""
    _require(
        config.dispatch == run["dispatch"]
        or (
            run["profile"] is not None
            and config.dispatch == "auto"
            and run["dispatch"] in ("local", "slurm")
        )
    )
    config = Config.model_validate(
        config.model_copy(update={key: run[key] for key in ("dispatch", "max_cores", "max_gpus")})
    )
    _require(hashlib.sha256(config.model_dump_json().encode()).hexdigest() == run["config_sha256"])
    return config


def _task(row: _Record) -> Task:
    """Translate SQLite's optional integer flag without turning an unknown into false."""
    kept = row["scratch_kept"]
    _require(kept in (None, 0, 1))
    return Task(**{**row, "scratch_kept": None if kept is None else bool(kept)})


def _attempt(run: _Record, row: _Record) -> Attempt:
    """Project just the receipt fields that identify and describe one batch."""
    tasks = tuple(_task(task) for task in row["tasks"])
    _require(row["run_id"] == run["run_id"] and row["ended_at"] is not None)
    _require(
        row["task_count"] == len(tasks) and row["engine"] == run["steps"][row["step"] - 1]["engine"]
    )
    return Attempt(**{key: row[key] for key in Attempt.model_fields if key != "tasks"}, tasks=tasks)


def _sources(config: Config) -> tuple[Path, ...]:
    """Return exactly the declared sources in the seeder's natural order."""
    path = config.input or config.default_input()
    return tuple(io.gather_output_files(path, "*.xyz")) if io.dir_there(path) else (path,)


def _seeds(config: Config) -> PipelineState:
    """Read just coordinates using the pipeline's numbering, without generating a seed tree."""
    files = _sources(config)
    _require(bool(files) and all(file.suffix.lower() == ".xyz" for file in files))
    frames = (atoms for file in files for atoms in io.read_xyz_frames(file))
    return PipelineState(tuple(Structure(id=str(i), atoms=a) for i, a in enumerate(frames)))


def _label(value: object) -> str | None:
    """Select only short method and basis identifiers, never a file or nested options."""
    if isinstance(value, dict):
        value = value.get("name")
    return (
        value
        if isinstance(value, str) and re.fullmatch(r"[a-zA-Z0-9][a-zA-Z0-9._+()*,-]{0,63}", value)
        else None
    )


class _Method(TypedDict, total=False):
    """The only method labels that may leave the original engine context."""

    algorithm: str | None
    basis: str | None
    xc: str | None


def _method(step: StepConfig) -> _Method:
    """Index only allowlisted scientific labels resolved through the engine's own model."""
    engine = get_step_engine(step)
    if not isinstance(engine, OptionsDeclaring):
        return {}
    model = engine.options_cls.from_raw_lenient(step.options)
    labels = model.model_dump(mode="json", include={"algorithm", "method", "basis", "xc"})
    return {
        "algorithm": _label(labels.get("algorithm", labels.get("method"))),
        "basis": _label(labels.get("basis")),
        "xc": _label(labels.get("xc")),
    }


def _record(s: Structure, passthrough: bool = False) -> _Record:
    """Preserve native units, distinguishing missing tables from observed empty ones."""
    record = cache.structure_record(s)
    coords = tuple(map(tuple, record["positions"]))
    result: _Record = {
        "structure_id": s.id,
        "parent_id": s.parent_id,
        "symbols": tuple(record["symbols"]),
        "positions_angstrom": coords,
    }
    if not passthrough:
        forces = record["forces_ev_per_a"]
        result.update(
            energy_hartree=s.energy_hartree,
            resolved_from=s.resolved_from,
            converged=s.converged,
            terminated_normally=s.terminated_normally,
            forces_ev_per_a=None if forces is None else tuple(map(tuple, forces)),
            frequencies=None if s.frequencies is None else tuple(sorted(s.frequencies.items())),
            imaginary_freqs=None
            if s.imaginary_freqs is None
            else tuple(sorted(s.imaginary_freqs.items())),
            gibbs_hartree=s.gibbs_hartree,
            enthalpy_hartree=s.enthalpy_hartree,
            energy_zpe_hartree=s.energy_zpe_hartree,
        )
    return result


def _verified(
    ev: scientific.Evaluation, frames: dict[str, SourceFrame], s: Structure | None
) -> Observation:
    """Keep verified row correspondence, removing source locations even on inserted atoms."""
    inventory = ev.inventory
    frame = frames[inventory.root_id if inventory else ev.structure_id]
    if inventory:
        additions = tuple(a.model_copy(update={"source": a.role}) for a in inventory.additions)
        inventory = inventory.model_copy(update={"additions": additions})
    isotopes = frame.isotopes
    if isotopes is not None:
        isotopes = tuple(0 if row is None else isotopes[row] for row in ev.source_rows)
    if s is not None:
        fields = _record(s)
        _require(
            fields["structure_id"] == ev.structure_id
            and fields["energy_hartree"] == ev.energy_hartree
        )
    else:
        # Auxiliary path images are verified but never entered the candidate cache.
        if ev.path_point is None or inventory is None:
            raise ValueError("Incomplete path evidence")
        fields = ev.path_point.model_dump(include=set(Observation.model_fields))
        fields.update(symbols=inventory.symbols, parent_id=inventory.parent_id)
    return Observation.model_validate(
        {
            **fields,
            **ev.model_dump(exclude={"inventory", "path_point", "sampling"}),
            "inventory": inventory,
            "path_point": ev.path_point,
            "sampling": ev.sampling,
            "isotopes": isotopes,
            "cell_angstrom": frame.cell_angstrom,
            "pbc": frame.pbc,
        }
    )


def _scientific(
    stage: scientific.Stage, stored: cache.StepCache, frames: dict[str, SourceFrame]
) -> _Record:
    """Index occurrences by evidence ID, keeping the native image order and the saddle."""
    observations = [
        _verified(ev, frames, s)
        for ev, s in zip(stage.evaluations, stored.results.structures, strict=True)
    ]
    index = {ev.evaluation_id: i for i, ev in enumerate(stage.evaluations)}
    _require(len(index) == len(observations))

    def ordinal(ev: scientific.Evaluation) -> int:
        if ev.evaluation_id not in index:
            index[ev.evaluation_id] = len(observations)
            observations.append(_verified(ev, frames, None))
        return index[ev.evaluation_id]

    paths = tuple(
        PathGroup(
            input_id=path.input_id,
            points=tuple(map(ordinal, path.points)),
            saddle=None if path.saddle is None else ordinal(path.saddle),
            sidecars=path.sidecars,
        )
        for path in stage.paths
    )
    n = len(stage.evaluations)
    return {
        "kind": stage.kind,
        "charge": stage.charge,
        "multiplicity": stage.multiplicity,
        "observations": tuple(observations),
        "selected": tuple(index[ev.evaluation_id] for ev in stage.selected),
        "paths": paths,
        "evaluated": None if len(observations) == n else tuple(range(n)),
    }


def _ordinary(
    config: Config,
    step: StepConfig,
    parents: PipelineState,
    stored: cache.StepCache,
    inputs: StepInputs,
) -> tuple[_Record, PipelineState]:
    """Require current cache keys, successful native validation and identical parsed results."""
    engine = get_step_engine(step)
    _require(not isinstance(engine, ArtifactEngine) or isinstance(engine, OutputValidating))
    ctx, state = inspection.inspect_step(config, step, parents)
    if state is None:
        raise ValueError("Missing cached outputs")
    if isinstance(engine, StructureArtifacts):
        for inp, out, sid in inputs.files:
            _require(engine.artifact_paths(ctx, sid) == (inp, out))
            xyz = ids.input_geometry_path(ctx.step_dir, step.step, sid)
            expected = io.plain_xyz_text(
                parents.by_id[sid].atoms, comment=f"step {step.step} {sid} input"
            )
            _require(xyz.read_bytes() == expected.encode())
    if isinstance(engine, ArtifactEngine):
        _require(len(inputs.files) == 1 and inputs.files[0][1] == engine.artifact(ctx))
    parsed = engine.parse(inputs, ctx).structures
    results = stored.results.structures
    _require(
        list(map(cache.structure_record, parsed)) == list(map(cache.structure_record, results))
    )
    passthrough = isinstance(engine, ArtifactEngine) or all(
        parents.by_id.get(s.id) is s for s in parsed
    )
    index = {s.id: i for i, s in enumerate(results)}
    _require(len(index) == len(results))
    return {
        "charge": ctx.charge,
        "multiplicity": ctx.multiplicity,
        "passthrough": passthrough,
        "observations": tuple(Observation(**_record(s, passthrough)) for s in results),
        "selected": tuple(index[s.id] for s in state.structures),
    }, state


def _snapshot(
    config: Config, attempts: tuple[Attempt, ...]
) -> tuple[dict[Path, tuple[int, int, int, int]], list[StepInputs]]:
    """Fence the two reads with inode and change stamps, and bind jobs to submitted inputs."""
    stamps = {}
    manifests = []
    submitted = {(a.step, t.structure_id): t for a in attempts for t in a.tasks}
    root = config.output_dir.resolve(strict=True)
    proof = root / "scientific.json"

    def remember(path: Path, base: Path | None = None) -> None:
        _require(
            io.file_there(path)
            and (base is None or path.resolve(strict=True) == base / path.relative_to(base))
        )
        st = path.stat()
        stamps[path] = (st.st_ino, st.st_size, st.st_mtime_ns, st.st_ctime_ns)

    for source in _sources(config):
        remember(source)
    _require(not proof.is_symlink())
    if not io.absent(proof):
        remember(proof, root)
    for step in config.steps:
        engine = get_step_engine(step)
        template = build_context(config, step, PipelineState(), engine).template
        if template is not None:
            remember(template)
        folder = config.step_dir(step).absolute()
        _require(
            folder.parent == root
            and not slurm.load_leases(folder)
            and not cache.load_failure_records(folder)
        )
        remember(cache.manifest_path(folder), folder)
        remember(ids.cache_dir(folder) / "step.json", folder)
        remember(ids.cache_dir(folder) / "arrays.npz", folder)
        inputs = cache.load_manifest(folder)
        if inputs is None or not inputs.files:
            raise ValueError("Missing job evidence")
        manifests.append(inputs)
        for inp, out, sid in inputs.files:
            remember(inp, folder)
            remember(out, folder)
            if isinstance(engine, StructureArtifacts):
                remember(ids.input_geometry_path(folder, step.step, sid), folder)
            task = submitted.pop((step.step, sid), None)
            if task is not None and proof not in stamps:
                with inp.open("rb") as stream:
                    _require(hashlib.file_digest(stream, "sha256").hexdigest() == task.input_sha256)
                _require(task.exit_code in (None, 0) and not task.scratch_kept)
            log = job_log.runlog_path(out.parent, inp.stem)
            if (
                isinstance(engine, ArtifactEngine)
                or not io.absent(log)
                or (task is not None and task.exit_code is not None)
            ):
                remember(log, folder)
                footer = job_log.read_footer(log)
                _require(footer is not None and footer.exit_code == 0 and not footer.scratch_kept)
    _require(not submitted or proof in stamps)
    return stamps, manifests


def capture(config: Config, producer: str, label: str) -> ResultManifest:
    """Project the newest completed, matching execution into an immutable offline manifest.

    Work only on an idle tree. A scientific record must verify in full. Ordinary
    results require XYZ seeds and native outputs and never claim atom identity.
    """
    problem = "Expected an idle output tree and a completed execution matching this configuration."
    try:
        run = _latest(config)
        config = _effective(config, run)
        attempts = tuple(_attempt(run, a) for a in run["attempts"])
        problem = "Incomplete or stale evidence. Check the recorded inputs, outputs and caches."
        before, manifests = _snapshot(config, attempts)
        verified = (
            scientific.load(config)
            if config.output_dir.resolve() / "scientific.json" in before
            else None
        )
        frames = (
            {
                f.structure_id: SourceFrame.model_validate(
                    f.model_dump(include=set(SourceFrame.model_fields))
                )
                for f in verified.frames
            }
            if verified
            else {}
        )
        config = plan_inputs(config)
        parents = PipelineState() if verified else _seeds(config)
        from chemrefine.catalog_models import digest
        from chemrefine.role_bridge import bound_roles

        stages = []
        for step, summary, inputs in zip(config.steps, run["steps"], manifests, strict=True):
            directory = config.step_dir(step)
            stored = cache.load(directory)
            if stored is None:
                raise ValueError("Missing cache")
            _require(
                step.step == stored.step == summary["step"]
                and step.engine == stored.engine == summary["engine"]
            )
            _require(stored.fingerprint == cache.load_manifest_provenance(directory).fingerprint)
            if verified:
                values = _scientific(verified.steps[step.step - 1], stored, frames)
            else:
                values, parents = _ordinary(config, step, parents, stored, inputs)
            _require(len(values["selected"]) == summary["survivors"])
            stages.append(
                Stage(
                    number=step.step,
                    roles=bound_roles(config.role_plan, step.step),
                    engine=step.engine,
                    operation=stored.operation,
                    name=step.name,
                    fingerprint=stored.fingerprint,
                    cache_hit=summary["cache_hit"],
                    **_method(step),
                    **values,
                )
            )
        problem = "Run evidence changed during capture. Retry only after the output tree is idle."
        _require(_snapshot(config, attempts)[0] == before and _latest(config) == run)
        problem = "Invalid catalog metadata or nonportable result identifiers."
        return ResultManifest(
            plan_revision=digest(config.role_plan) if config.role_plan else None,
            producer=producer,
            label=label,
            run_id=run["run_id"],
            config_sha256=run["config_sha256"],
            action=run["action"],
            started_at=run["started_at"],
            ended_at=run["ended_at"],
            evidence="scientific" if verified else "cache",
            steps=tuple(stages),
            attempts=attempts,
            frames=tuple(frames.values()),
        )
    except (
        ChemRefineError,
        OSError,
        ValueError,
        TypeError,
        LookupError,
        AttributeError,
        RuntimeError,
        OverflowError,
    ):
        raise ConfigError(problem) from None
