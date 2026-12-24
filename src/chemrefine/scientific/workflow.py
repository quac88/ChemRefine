"""Verified, fixed-inventory molecular workflows. The ordinary pipeline and cache own the jobs.

A versioned companion record binds the imported identities to each step. Persist the
request before its first XYZ export, then verify every job before handing off results.
Loading never calls the scheduler, embeds a molecule or rewrites a report.
"""

from __future__ import annotations

import hashlib
from dataclasses import dataclass, field, replace
from pathlib import Path
from typing import Annotated, Literal, Self

import numpy as np
from pydantic import BaseModel, ConfigDict, Field, TypeAdapter, model_validator

from chemrefine import __version__, cache, filtering, ids, io, pipeline, step
from chemrefine.config import Config, StepConfig
from chemrefine.engines.api import (
    FixedGeometryForces,
    GeometryTracking,
    ScientificRoute,
    StructureArtifacts,
    get_engine,
)
from chemrefine.scientific.inputs import Frame, check_electrons, read_frames, source_digests
from chemrefine.state import PipelineState, StepContext, Structure

_FILENAME = "scientific.json"
_Vector = tuple[float, float, float]


def _digest(data: bytes) -> str:
    """Identify file contents independently of the location of the run tree."""
    return hashlib.sha256(data).hexdigest()


class _Record(BaseModel):
    """Immutable, finite scientific data with no implicit extra fields."""

    model_config = ConfigDict(frozen=True, extra="forbid", strict=True, allow_inf_nan=False)


class _Request(_Record):
    """Source and expected serialized job identity, in original frame order."""

    engine: str
    chemrefine_version: str
    charge: int
    multiplicity: int
    fingerprint: str
    frames: tuple[Frame, ...] = Field(min_length=1)
    rendered_sha256: tuple[str, ...]


class Evaluation(_Record):
    """One verified energy and optional forces in evaluated Cartesian row order.

    For output row i, source_rows[i] indexes the original frame. atom_ids[i],
    positions_angstrom[i] and any forces_ev_per_a[i] describe the same atom.
    The evaluation ID binds both labels to the input, state and native output.
    """

    evaluation_id: str
    structure_id: str
    atom_ids: tuple[str, ...]
    source_rows: tuple[int, ...]
    positions_angstrom: tuple[_Vector, ...]
    energy_hartree: float
    forces_ev_per_a: tuple[_Vector, ...] | None
    xyz_sha256: str
    output_sha256: str


class _Manifest(_Record):
    """A missing result set identifies an interrupted or still unverified run."""

    version: Literal["chemrefine.scientific/1"]
    status: Literal["prepared", "verified"]
    request: _Request
    request_id: str
    evaluations: tuple[Evaluation, ...] | None

    @model_validator(mode="after")
    def check_evidence(self) -> Self:
        """Never treat a damaged completed record as permission to resume."""
        if (self.evaluations is None) != (self.status == "prepared"):
            raise ValueError("Scientific status and evaluation presence disagree")
        if len(self.request.rendered_sha256) != len(self.request.frames):
            raise ValueError("Expected one rendered input per frame")
        return self


@dataclass(frozen=True)
class Stage:
    """Verified results before and after one step's selection, in the respective orders."""

    number: int
    name: str | None
    kind: str
    charge: int
    multiplicity: int
    evaluations: tuple[Evaluation, ...]
    selected: tuple[Evaluation, ...]
    cache_hit: bool = field(compare=False)


def _state(
    frames: dict[str, Frame], selected: tuple[Evaluation, ...], charge: int
) -> PipelineState:
    """Project original atom metadata into evaluated order without mutating any seed."""
    structures = []
    for result in selected:
        frame = frames[result.structure_id]
        atoms = frame.as_atoms()[list(result.source_rows)]
        if frame.formal_charges is not None and frame.charge != charge:
            atoms.arrays["source_formal_charge"] = atoms.arrays.pop("formal_charge")
        atoms.positions[:] = result.positions_angstrom
        forces = result.forces_ev_per_a
        structures.append(
            Structure(
                id=result.structure_id,
                atoms=atoms,
                energy_hartree=result.energy_hartree,
                forces_ev_per_a=None if forces is None else np.asarray(forces),
                converged=True,
                terminated_normally=True,
            )
        )
    return PipelineState(tuple(structures))


@dataclass(frozen=True)
class Run:
    """The original inputs, verified step history and final-step result view."""

    frames: tuple[Frame, ...]
    charge: int
    multiplicity: int
    evaluations: tuple[Evaluation, ...]
    selected: tuple[Evaluation, ...]
    cache_hit: bool
    steps: tuple[Stage, ...] = ()

    def as_state(self) -> PipelineState:
        """Return fresh selected structures, with atom_id and other arrays in result order."""
        return _state(
            {frame.structure_id: frame for frame in self.frames}, self.selected, self.charge
        )


class _Intent(_Record):
    """Settings known before any job, including those for unfinished steps."""

    number: int
    name: str | None
    engine: str
    kind: str
    charge: int
    multiplicity: int
    settings_id: str


class _Receipt(_Record):
    """The inputs actually admitted to a step, plus the completed results if available."""

    request_id: str
    fingerprint: str
    rendered_sha256: tuple[str, ...]
    parents: tuple[str, ...]
    evaluations: tuple[Evaluation, ...] | None


class _History(_Record):
    """One verified prefix with at most one outstanding set of jobs."""

    version: Literal["chemrefine.scientific/2"]
    chemrefine_version: str
    frames: tuple[Frame, ...] = Field(min_length=1)
    plan: tuple[_Intent, ...]
    steps: tuple[_Receipt, ...] = Field(min_length=1)
    status: Literal["prepared", "verified"]
    digest: str

    @model_validator(mode="after")
    def check_prefix(self) -> Self:
        """Only the last prepared step may be missing results."""
        if len(self.steps) > len(self.plan) or any(s.evaluations is None for s in self.steps[:-1]):
            raise ValueError("Invalid scientific step sequence")
        complete = len(self.steps) == len(self.plan) and self.steps[-1].evaluations is not None
        if complete != (self.status == "verified"):
            raise ValueError("Scientific workflow status and step evidence disagree")
        return self


_DOCUMENT = TypeAdapter(Annotated[_Manifest | _History, Field(discriminator="version")])


def _check_source(config: Config, frames: tuple[Frame, ...]) -> None:
    """Refuse to certify results from an input edited since the original import."""
    expected = {frame.source: frame.source_digest for frame in frames}
    if source_digests(config.input or config.default_input()) != expected:
        raise ValueError("Scientific source changed. Use a fresh output directory.")


def _read(config: Config) -> _Manifest | _History:
    """Read either record version without changing the run or interpreting stale IDs."""
    saved = _DOCUMENT.validate_json((config.output_dir / _FILENAME).read_bytes())
    if isinstance(saved, _Manifest):
        if saved.request_id != _digest(saved.request.model_dump_json().encode()):
            raise ValueError("Scientific input record changed")
        frames = saved.request.frames
    else:
        if saved.digest != _digest(saved.model_dump_json(exclude={"digest"}).encode()):
            raise ValueError("Scientific workflow record changed")
        frames = saved.frames
    _check_source(config, frames)
    return saved


def _route(
    config: Config, cfg: StepConfig, state: PipelineState
) -> tuple[StepContext, GeometryTracking | FixedGeometryForces, ScientificRoute]:
    """Resolve the actual scientific task without importing a particular engine."""
    engine = get_engine(cfg.engine)
    if cfg.nms or cfg.on_failure != "stop":
        raise ValueError("Expected a fixed-geometry or optimization step with on_failure=stop")
    if cfg.sample is not None and cfg.sample.energy_type != "electronic":
        raise ValueError("Scientific workflows support only electronic energy selection")
    ctx = step.build_context(config, cfg, state, engine)
    if isinstance(engine, GeometryTracking):
        return ctx, engine, engine.scientific_route(ctx)
    if isinstance(engine, FixedGeometryForces):
        return (
            ctx,
            engine,
            ScientificRoute("engrad", engine.force_input_renderer(ctx), engine.verify_force_rows),
        )
    raise ValueError(f"Step {cfg.step} has no verified fixed-geometry or optimization adapter")


def _rendered_digests(ctx: StepContext, route: ScientificRoute) -> tuple[str, ...]:
    """Bind the actual rendering, including any template-dependent resource settings."""
    return tuple(
        _digest(
            route.render(ids.input_geometry_path(ctx.step_dir, ctx.step_cfg.step, s.id)).encode()
        )
        for s in ctx.prev_state.structures
    )


def _retry_seed(
    route: ScientificRoute,
    paths: tuple[Path, Path, Path],
    seed: Structure,
    comment: str,
    expected_input: str,
    *,
    include_current: bool = False,
) -> tuple[Structure, tuple[int, ...], str]:
    """Prove each archived optimization segment leading to a changed restart geometry."""
    xyz, inp, out = paths
    rows = tuple(range(len(seed.atoms)))
    evidence = ""
    if route.restart is not None:
        # Equal coordinates need not mean equal identities after a series of
        # movements and row permutations. Follow every completed segment.
        folders = ids.attempt_dirs_newest_first(xyz.parent)
        if include_current:
            folders.insert(0, xyz.parent)
        for folder in reversed(folders):
            if folder != xyz.parent and not io.file_there(folder / out.name):
                # Preparation interrupted before there was an evaluation.
                # The next XYZ must still match the last proven geometry.
                continue
            submitted = (folder / xyz.name).read_bytes()
            rendered = (folder / inp.name).read_bytes()
            if (
                submitted != io.plain_xyz_text(seed.atoms, comment=comment).encode()
                or _digest(rendered) != expected_input
            ):
                raise ValueError(f"Changed optimization restart input in {folder.name}")
            native = (folder / out.name).read_bytes()
            atoms, order = route.restart(rendered.decode(), native.decode(), seed.atoms)
            if sorted(order) != list(range(len(rows))) or not np.array_equal(
                seed.atoms.numbers[list(order)], atoms.numbers
            ):
                raise ValueError("Incomplete atom correspondence at optimization restart")
            rows = tuple(rows[i] for i in order)
            seed = Structure(id=seed.id, atoms=atoms)
            evidence += _digest(native)
    return seed, rows, evidence


def _verify_one(
    ctx: StepContext,
    engine: StructureArtifacts,
    route: ScientificRoute,
    seed: Structure,
    result: Structure,
    proof: _Receipt,
    index: int,
    frame: Frame,
    parent: Evaluation | None,
) -> Evaluation:
    """Compose output-to-input rows with the previous stage's output-to-source rows."""
    number = ctx.step_cfg.step
    xyz_path = ids.input_geometry_path(ctx.step_dir, number, seed.id)
    xyz = xyz_path.read_bytes()
    inp, out = engine.artifact_paths(ctx, seed.id)
    comment = f"step {number} {seed.id} input"
    seed, submitted_rows, attempts = _retry_seed(
        route, (xyz_path, inp, out), seed, comment, proof.rendered_sha256[index]
    )
    if xyz != io.plain_xyz_text(seed.atoms, comment=comment).encode():
        raise ValueError(f"Submitted geometry changed for structure {seed.id}")
    rendered = inp.read_bytes()
    if _digest(rendered) != proof.rendered_sha256[index]:
        raise ValueError(f"Rendered job input changed for structure {seed.id}")
    native = out.read_bytes()
    order = route.verify(ctx, rendered.decode(), native.decode(), seed, result)
    if sorted(order) != list(range(len(frame.atom_ids))) or not np.array_equal(
        seed.atoms.numbers[list(order)], result.atoms.numbers
    ):
        raise ValueError(f"Incomplete atom correspondence for structure {seed.id}")
    rows = tuple(submitted_rows[i] for i in order)
    if parent is not None:
        rows = tuple(parent.source_rows[i] for i in rows)
    forces = result.forces_ev_per_a
    if (
        result.energy_hartree is None
        or (route.kind == "engrad" and forces is None)
        or (forces is not None and forces.shape != (len(rows), 3))
    ):
        raise ValueError(f"Missing energy or forces for structure {seed.id}")
    output_digest = _digest(native)
    return Evaluation(
        evaluation_id=_digest(f"{proof.request_id}:{seed.id}:{attempts}{output_digest}".encode()),
        structure_id=seed.id,
        atom_ids=tuple(frame.atom_ids[i] for i in rows),
        source_rows=rows,
        positions_angstrom=tuple(map(tuple, result.atoms.positions.tolist())),
        energy_hartree=result.energy_hartree,
        forces_ev_per_a=None if forces is None else tuple(map(tuple, forces.tolist())),
        xyz_sha256=_digest(xyz),
        output_sha256=output_digest,
    )


class _Workflow:
    """Bind work under the pipeline lock and replay the same checks on read-only load."""

    def __init__(self, config: Config, saved: _Manifest | _History | None):
        """Preflight every step before dispatch, even ones whose inputs are not known yet."""
        self.config = config
        self.path = config.output_dir / _FILENAME
        self.proofs: list[_Receipt] = []
        self.stages: list[Stage] = []
        self.version = __version__
        if isinstance(saved, _Manifest):
            request = saved.request
            self.version = request.chemrefine_version
            self.frames = request.frames
            self.proofs.append(
                _Receipt(
                    fingerprint=request.fingerprint,
                    request_id=saved.request_id,
                    rendered_sha256=request.rendered_sha256,
                    parents=(),
                    evaluations=saved.evaluations,
                )
            )
        elif isinstance(saved, _History):
            self.version = saved.chemrefine_version
            self.frames = saved.frames
            self.proofs.extend(saved.steps)
        else:
            self.frames = read_frames(config.input or config.default_input())

        if any(f.structure_id != str(i) for i, f in enumerate(self.frames)):
            raise ValueError("Scientific frames must follow the original input order")
        self.by_id = {f.structure_id: f for f in self.frames}
        self.source_id = _digest(
            self.version.encode() + b"".join(f.model_dump_json().encode() for f in self.frames)
        )
        self.state = PipelineState(
            tuple(Structure(id=f.structure_id, atoms=f.as_atoms()) for f in self.frames)
        )
        self.initial = self.state
        self.plan = tuple(self._intent(cfg) for cfg in config.steps)
        self.legacy = len(self.plan) == 1 and self.plan[0].kind == "engrad"
        if isinstance(saved, _Manifest) and not self.legacy:
            raise ValueError("Scientific settings changed. Use a fresh output directory.")
        if isinstance(saved, _History) and self.plan != saved.plan:
            raise ValueError("Scientific workflow settings changed. Use a fresh output directory.")

    def _intent(self, cfg: StepConfig) -> _Intent:
        """Pin the template and settings against a constant seed before any step runs."""
        ctx, engine, route = _route(self.config, cfg, self.state)
        for frame in self.frames:
            if cfg.step == 1:
                frame.require_isolated(charge=ctx.charge, multiplicity=ctx.multiplicity)
            else:
                # A later step may evaluate a different charge or spin on the same nuclei.
                check_electrons(frame.symbols, ctx.charge, ctx.multiplicity)
        if cfg.step > len(self.proofs) and (
            cache.has_results(ctx.step_dir) or io.file_there(cache.manifest_path(ctx.step_dir))
        ):
            raise ValueError("Existing jobs lack an identity record. Use a fresh output directory.")
        return _Intent(
            number=cfg.step,
            name=cfg.name,
            engine=cfg.engine,
            kind=route.kind,
            charge=ctx.charge,
            multiplicity=ctx.multiplicity,
            settings_id=step.derive_step_key(ctx, cfg, engine).fingerprint,
        )

    def _request(self, proof: _Receipt) -> _Request:
        """Keep version-one input bytes and evaluation IDs stable for a lone force step."""
        first = self.plan[0]
        return _Request(
            engine=first.engine,
            chemrefine_version=self.version,
            charge=first.charge,
            multiplicity=first.multiplicity,
            fingerprint=proof.fingerprint,
            frames=self.frames,
            rendered_sha256=proof.rendered_sha256,
        )

    def _save(self) -> None:
        """Publish the complete verified prefix and any prepared step atomically."""
        complete = len(self.proofs) == len(self.plan) and self.proofs[-1].evaluations is not None
        status: Literal["verified", "prepared"] = "verified" if complete else "prepared"
        if self.legacy:
            proof = self.proofs[0]
            document: _Manifest | _History = _Manifest(
                version="chemrefine.scientific/1",
                status=status,
                request=self._request(proof),
                request_id=proof.request_id,
                evaluations=proof.evaluations,
            )
        else:
            history = _History(
                version="chemrefine.scientific/2",
                chemrefine_version=self.version,
                frames=self.frames,
                plan=self.plan,
                status=status,
                steps=tuple(self.proofs),
                digest="",
            )
            digest = _digest(history.model_dump_json(exclude={"digest"}).encode())
            document = history.model_copy(update={"digest": digest})
        io.write_tree_file(self.path, document.model_dump_json(indent=2), atomic=True)

    def _bind(
        self, cfg: StepConfig, state: PipelineState
    ) -> tuple[StepContext, GeometryTracking | FixedGeometryForces, ScientificRoute, _Receipt]:
        """Bind the exact parent evaluations, ordered after filtering, to the next request."""
        ctx, engine, route = _route(self.config, cfg, state)
        intent = self.plan[cfg.step - 1]
        reference = replace(ctx, prev_state=self.initial)
        if step.derive_step_key(reference, cfg, engine).fingerprint != intent.settings_id:
            raise ValueError("Scientific settings changed during execution")
        fingerprint = step.derive_step_key(ctx, cfg, engine).fingerprint
        parents = tuple(r.evaluation_id for r in self.stages[-1].selected) if self.stages else ()
        old = self.proofs[cfg.step - 1] if cfg.step <= len(self.proofs) else None
        rendered = old.rendered_sha256 if old is not None else _rendered_digests(ctx, route)
        proof = _Receipt(
            fingerprint=fingerprint,
            rendered_sha256=rendered,
            parents=parents,
            request_id="",
            evaluations=old.evaluations if old is not None else None,
        )
        if self.legacy:
            material = self._request(proof).model_dump_json()
        else:
            material = (
                self.source_id
                + intent.model_dump_json()
                + proof.model_dump_json(exclude={"evaluations"})
            )
        proof = proof.model_copy(update={"request_id": _digest(material.encode())})
        if old is not None and proof != old:
            raise ValueError(
                f"Scientific settings changed or input selection changed at step {cfg.step}"
            )
        return ctx, engine, route, proof

    def before_step(self, cfg: StepConfig, state: PipelineState) -> None:
        """Persist a new input boundary, or validate it before resuming an interrupted run."""
        self.state = state
        ctx, _, route, proof = self._bind(cfg, state)
        if cfg.step > len(self.proofs):
            self.proofs.append(proof)
            self._save()
        elif proof.evaluations is None and _rendered_digests(ctx, route) != proof.rendered_sha256:
            raise ValueError("Pending job rendering changed. Use a fresh output directory.")

    def verify_retry(self, best: Structure) -> Structure:
        """Trace the exhausted job before the lifecycle moves its files or resubmits it."""
        cfg = self.config.steps[len(self.stages)]
        ctx, engine, route, proof = self._bind(cfg, self.state)
        seed = self.state.by_id[best.id]
        index = next(i for i, s in enumerate(self.state.structures) if s.id == best.id)
        xyz = ids.input_geometry_path(ctx.step_dir, cfg.step, best.id)
        last, rows, _ = _retry_seed(
            route,
            (xyz, *engine.artifact_paths(ctx, best.id)),
            seed,
            f"step {cfg.step} {best.id} input",
            proof.rendered_sha256[index],
            include_current=True,
        )
        if not np.array_equal(last.atoms.positions, best.atoms.positions) or not np.array_equal(
            last.atoms.numbers, best.atoms.numbers
        ):
            raise ValueError(f"Cannot verify the retry geometry for {best.id}")
        atoms = seed.atoms[list(rows)]
        atoms.positions[:] = last.atoms.positions
        return replace(best, atoms=atoms)

    def after_step(self, cfg: StepConfig, outcome: step.StepOutcome) -> PipelineState:
        """Verify the whole result set before the next step receives a single survivor."""
        _check_source(self.config, self.frames)
        self._verify(cfg, cache_hit=outcome.cache_hit)
        index = cfg.step - 1
        if self.proofs[index].evaluations is None:
            self.proofs[index] = self.proofs[index].model_copy(
                update={"evaluations": self.stages[index].evaluations}
            )
            self._save()
        return self.state

    def _verify(self, cfg: StepConfig, *, cache_hit: bool) -> None:
        """Verify the complete canonical cache and fresh native evidence in input order."""
        ctx, engine, route, proof = self._bind(cfg, self.state)
        stored = cache.load(ctx.step_dir)
        if (
            stored is None
            or stored.fingerprint != proof.fingerprint
            or stored.parent_ids != tuple(s.id for s in self.state.structures)
            or tuple(s.id for s in stored.results.structures) != stored.parent_ids
            or any(
                s.parent_id is not None or s.resolved_from is not None
                for s in stored.results.structures
            )
            or cache.load_failure_records(ctx.step_dir)
        ):
            raise ValueError("Expected one successful cached evaluation per source frame")
        previous = {r.structure_id: r for r in self.stages[-1].selected} if self.stages else {}
        results = tuple(
            _verify_one(
                ctx,
                engine,
                route,
                seed,
                result,
                proof,
                i,
                self.by_id[seed.id],
                previous.get(seed.id),
            )
            for i, (seed, result) in enumerate(
                zip(self.state.structures, stored.results.structures, strict=True)
            )
        )
        if proof.evaluations is not None and proof.evaluations != results:
            raise ValueError("The scientific record and the verified evaluations disagree")
        by_id = {value.structure_id: value for value in results}
        survivors = filtering.apply(stored.results, cfg.sample)
        selected = tuple(by_id[s.id] for s in survivors.structures)
        self.stages.append(
            Stage(
                cfg.step,
                cfg.name,
                route.kind,
                ctx.charge,
                ctx.multiplicity,
                results,
                selected,
                cache_hit,
            )
        )
        self.state = _state(self.by_id, selected, ctx.charge)

    def execute(self, *, read_only: bool) -> Run:
        """Replay completed steps without any writes, or resume through the locked executor."""
        if read_only:
            for cfg in self.config.steps:
                self._verify(cfg, cache_hit=True)
        else:
            overrides = {
                i: step.StepMode.CACHE_ONLY
                for i, proof in enumerate(self.proofs, 1)
                if proof.evaluations is not None
            }
            pipeline.run_from_frames(
                self.config,
                (s.atoms for s in self.state.structures),
                step.RunPlan(overrides=overrides),
                observer=self,
            )
        final = self.stages[-1]
        return Run(
            frames=self.frames,
            charge=final.charge,
            multiplicity=final.multiplicity,
            evaluations=final.evaluations,
            selected=final.selected,
            cache_hit=all(s.cache_hit for s in self.stages),
            steps=tuple(self.stages),
        )


def load(config: Config) -> Run:
    """Reopen a complete run read-only, without submission, embedding or cache repair."""
    saved = _read(config)
    if saved.status != "verified":
        raise ValueError("The scientific run has no verified results")
    return _Workflow(config, saved).execute(read_only=True)


def run(config: Config) -> Run:
    """Run or resume a sequence of verified, fixed-inventory molecular steps.

    Every step validates the native geometry and atom correspondence before the next
    step is admitted. A completed run is rechecked without submitting work.
    """
    with pipeline.run_lock(config.output_dir):
        pipeline.require_no_live_jobs(config)
        saved = _read(config) if io.file_there(config.output_dir / _FILENAME) else None
        return _Workflow(config, saved).execute(
            read_only=saved is not None and saved.status == "verified"
        )
