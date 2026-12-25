"""Verified molecular workflows. The ordinary pipeline and cache own the jobs.

A versioned companion record binds the imported identities to each step. Persist the
request before its first XYZ export, then verify every job before handing off results.
Loading never calls the scheduler, embeds a molecule or rewrites a report.
"""

from __future__ import annotations

from collections.abc import Iterator
from dataclasses import dataclass, field, replace
from pathlib import Path
from typing import Annotated, Literal, Self

import numpy as np
from pydantic import BaseModel, ConfigDict, Field, RootModel, model_validator

from chemrefine import __version__, cache, filtering, ids, io, pipeline, step
from chemrefine.config import Config, StepConfig
from chemrefine.engines.api import (
    AssemblyRoute,
    FixedGeometryForces,
    GeometryTracking,
    NativeAssembly,
    ScientificRoute,
    StructureArtifacts,
    get_engine,
)
from chemrefine.scientific.assembly import Fragment, Inventory, Placement, place, prepare_fragment
from chemrefine.scientific.inputs import Frame, check_electrons, read_frames, source_digests
from chemrefine.scientific.jobs import Job, Submission, check_result
from chemrefine.scientific.jobs import digest as _digest
from chemrefine.scientific.paths import Image, PathPoint, check_inputs, endpoint, read_path
from chemrefine.scientific.sampling import Sampling, displacement_jobs, verify_samples
from chemrefine.state import PathReader, PipelineState, StepContext, Structure

_FILENAME = "scientific.json"
_Vector = tuple[float, float, float]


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

    For row i, source_rows[i] indexes the original frame or is None for a new atom.
    The inventory traces these additions to their occurrences. atom_ids[i],
    positions_angstrom[i] and any forces_ev_per_a[i] describe the same atom.
    The evaluation ID binds both labels to the input, state and native output.
    """

    evaluation_id: str
    structure_id: str
    atom_ids: tuple[str, ...]
    source_rows: tuple[int | None, ...]
    positions_angstrom: tuple[_Vector, ...]
    energy_hartree: float
    forces_ev_per_a: tuple[_Vector, ...] | None
    xyz_sha256: str
    output_sha256: str
    # Omit absent fields in older records. Their content identities must remain stable.
    inventory: Inventory | None = Field(default=None, exclude_if=lambda value: value is None)

    sampling: Sampling | None = Field(default=None, exclude_if=lambda value: value is None)
    path_point: PathPoint | None = Field(default=None, exclude_if=lambda value: value is None)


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
class ReactionPath:
    """One complete path in native order and any refined saddle, independent of filtering."""

    input_id: str
    points: tuple[Evaluation, ...]
    saddle: Evaluation | None
    sidecars: tuple[tuple[str, str], ...]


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
    paths: tuple[ReactionPath, ...] = ()


def _state(
    frames: dict[str, Frame],
    selected: tuple[Evaluation, ...],
    charge: int,
    number: int,
    *,
    path_history: bool,
) -> PipelineState:
    """Project original atom metadata into evaluated order without mutating any seed."""
    structures = []
    for result in selected:
        inventory = result.inventory
        sample = result.sampling
        point = result.path_point
        spectrum = sample or point
        if inventory is None or not inventory.additions:
            frame = frames[inventory.root_id if inventory else result.structure_id]
            atoms = frame.as_atoms()[list(result.source_rows)]
            if frame.formal_charges is not None and (path_history or frame.charge != charge):
                atoms.arrays["source_formal_charge"] = atoms.arrays.pop("formal_charge")
        else:
            atoms = inventory.as_atoms(
                frames[inventory.root_id], result.source_rows, result.atom_ids
            )
        atoms.positions[:] = result.positions_angstrom
        forces = result.forces_ev_per_a
        structures.append(
            Structure(
                id=result.structure_id,
                atoms=atoms,
                energy_hartree=result.energy_hartree,
                forces_ev_per_a=None if forces is None else np.asarray(forces),
                parent_id=inventory.parent_id if inventory else None,
                converged=point.converged
                if point
                else (
                    None
                    if (
                        (
                            inventory
                            and inventory.additions
                            and inventory.additions[-1].step == number
                        )
                        or (sample and sample.conformer_index is not None)
                    )
                    else True
                ),
                resolved_from=sample.resolved_from if sample else None,
                frequencies=dict(spectrum.frequencies)
                if spectrum and spectrum.frequencies is not None
                else None,
                imaginary_freqs=dict(spectrum.imaginary_freqs)
                if spectrum and spectrum.imaginary_freqs is not None
                else None,
                gibbs_hartree=spectrum.gibbs_hartree if spectrum else None,
                enthalpy_hartree=spectrum.enthalpy_hartree if spectrum else None,
                energy_zpe_hartree=spectrum.energy_zpe_hartree if spectrum else None,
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
            {frame.structure_id: frame for frame in self.frames},
            self.selected,
            self.charge,
            len(self.steps),
            path_history=any(stage.paths for stage in self.steps),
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


_Version = Literal[
    "chemrefine.scientific/2",
    "chemrefine.scientific/3",
    "chemrefine.scientific/4",
    "chemrefine.scientific/5",
]


class _History(_Record):
    """One verified prefix with at most one outstanding set of jobs."""

    version: _Version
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


class _Document(RootModel[Annotated[_Manifest | _History, Field(discriminator="version")]]):
    """Read both on-disk formats through the same version discriminator."""


def _check_source(config: Config, frames: tuple[Frame, ...]) -> None:
    """Refuse to certify results from an input edited since the original import."""
    expected = {frame.source: frame.source_digest for frame in frames}
    if source_digests(config.input or config.default_input()) != expected:
        raise ValueError("Scientific source changed. Use a fresh output directory.")


def _read(config: Config) -> _Manifest | _History:
    """Read either record version without changing the run or interpreting stale IDs."""
    saved = _Document.model_validate_json((config.output_dir / _FILENAME).read_bytes()).root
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
    config: Config, cfg: StepConfig, state: PipelineState, reader: PathReader
) -> tuple[StepContext, GeometryTracking | FixedGeometryForces, ScientificRoute]:
    """Resolve the actual scientific task without importing a particular engine."""
    engine = get_engine(cfg.engine)
    if cfg.on_failure != "stop":
        raise ValueError("Expected a fixed-geometry or optimization step with on_failure=stop")
    if cfg.sample is not None and cfg.sample.energy_type != "electronic" and not cfg.nms:
        raise ValueError("Scientific workflows support only electronic energy selection")
    ctx = step.build_context(config, cfg, state, engine)
    if isinstance(engine, GeometryTracking):
        route = engine.scientific_route(ctx)
        if cfg.nms != (route.vibrations is not None):
            raise ValueError("Expected verified normal-mode sampling or a fixed-geometry step")
        if route.path and route.path.separate_reader:
            ctx = replace(ctx, path_reader=reader)
        return ctx, engine, route
    if not cfg.nms and isinstance(engine, FixedGeometryForces):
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


def _verify_assembly(
    ctx: StepContext,
    route: AssemblyRoute,
    fragment: Fragment,
    native: NativeAssembly,
    seed: Structure,
    cached: Iterator[Structure],
    frame: Frame,
    parent: Evaluation | None,
    request_id: str,
    xyz_digest: str,
    output_digest: str,
    scope: str,
) -> tuple[Evaluation, ...]:
    """Check every native child against the cache before applying any selection."""
    count = len(native.frames)
    child_ids = ids.allocate_child_ids([seed.id], [count])
    parent_id = seed.id if count > 1 else seed.parent_id
    prior = parent.inventory if parent else None
    inherited = Placement(
        parent.atom_ids if parent else frame.atom_ids,
        parent.source_rows if parent else tuple(range(len(frame.atom_ids))),
        prior
        or Inventory(
            root_id=frame.structure_id,
            parent_id=seed.parent_id,
            symbols=tuple(seed.atoms.get_chemical_symbols()),
            additions=(),
        ),
    )
    placements = place(
        route=route,
        fragment=fragment,
        native=native,
        step=ctx.step_cfg.step,
        seed=seed,
        root=frame,
        inherited=inherited,
        scope=scope,
        parent_id=parent_id,
    )
    verified = []
    for sid, value, placement in zip(child_ids, native.frames, placements, strict=True):
        child = next(cached, None)
        if (
            child is None
            or child.id != sid
            or child.parent_id != parent_id
            or child.resolved_from is not None
            or child.terminated_normally is not True
            or child.converged is not None
            or child.forces_ev_per_a is not None
            or child.energy_hartree != value.energy_hartree
            or tuple(child.atoms.get_chemical_symbols()) != value.symbols
            or not np.array_equal(child.atoms.positions, value.positions)
        ):
            raise ValueError(f"Cached assembly frame {sid} disagrees with its native evidence")
        check_electrons(value.symbols, native.charge, native.multiplicity)
        verified.append(
            Evaluation(
                evaluation_id=_digest(
                    f"{request_id}:{sid}:{output_digest}:{native.sidecar_sha256}".encode()
                ),
                structure_id=sid,
                atom_ids=placement.atom_ids,
                source_rows=placement.source_rows,
                positions_angstrom=tuple(map(tuple, value.positions.tolist())),
                energy_hartree=value.energy_hartree,
                forces_ev_per_a=None,
                xyz_sha256=xyz_digest,
                output_sha256=output_digest,
                inventory=placement.inventory,
            )
        )
    return tuple(verified)


def _verify_job(
    ctx: StepContext,
    engine: StructureArtifacts,
    route: ScientificRoute,
    seed: Structure,
    cached: Iterator[Structure],
    proof: _Receipt,
    index: int,
    frame: Frame,
    parent: Evaluation | None,
    fragments: dict[int, Fragment],
    scope: str,
    paths: list[ReactionPath],
) -> tuple[Evaluation, ...]:
    """Bind one job's full native result set to its exact input occurrence."""
    number = ctx.step_cfg.step
    job = Job(ctx, engine, route, seed, proof.rendered_sha256[index])
    if route.path:
        trace = read_path(job)
        for image in trace.results:
            check_result(next(cached, None), image.structure)

        def project(image: Image) -> Evaluation:
            return _evaluation(
                job,
                trace.submission,
                image.structure,
                image.inputs,
                frame,
                parent,
                proof.request_id,
                point=image.point,
            )

        points = tuple(map(project, trace.points))
        saddle = project(trace.saddle) if trace.saddle else None
        paths.append(ReactionPath(seed.id, points, saddle, trace.sidecars))
        return (saddle,) if saddle else points
    if route.conformers or route.vibrations:
        labels = {label: i for i, label in enumerate(seed.atoms.arrays["atom_id"])}
        return tuple(
            _evaluation(
                job,
                sample.submission,
                sample.structure,
                tuple(labels[label] for label in sample.structure.atoms.arrays["atom_id"]),
                frame,
                parent,
                proof.request_id,
                sample.sampling,
            )
            for sample in verify_samples(job, cached)
        )
    submission = job.read()
    seed = submission.seed
    if route.assembly is not None:
        series = route.assembly.read(submission.rendered, submission.native, job.paths[2])
        return _verify_assembly(
            ctx,
            route.assembly,
            fragments[number],
            series,
            seed,
            cached,
            frame,
            parent,
            proof.request_id,
            submission.xyz_sha256,
            submission.output_sha256,
            scope,
        )
    result = next(cached, None)
    if (
        result is None
        or result.id != seed.id
        or result.parent_id != seed.parent_id
        or result.resolved_from is not None
    ):
        raise ValueError("Expected one successful cached evaluation per source frame")
    order = route.verify(ctx, submission.rendered, submission.native, seed, result)
    if sorted(order) != list(range(len(seed.atoms))) or not np.array_equal(
        seed.atoms.numbers[list(order)], result.atoms.numbers
    ):
        raise ValueError(f"Incomplete atom correspondence for structure {seed.id}")
    inputs = tuple(submission.rows[i] for i in order)
    return (_evaluation(job, submission, result, inputs, frame, parent, proof.request_id),)


def _evaluation(
    job: Job,
    submission: Submission,
    result: Structure,
    inputs: tuple[int, ...],
    frame: Frame,
    parent: Evaluation | None,
    request_id: str,
    sampling: Sampling | None = None,
    point: PathPoint | None = None,
) -> Evaluation:
    """Compose evaluated rows through all upstream permutations and retained additions."""
    labels = parent.atom_ids if parent else frame.atom_ids
    rows = tuple(parent.source_rows[i] for i in inputs) if parent else inputs
    inventory = parent.inventory if parent else None
    evidence = submission.attempts + submission.output_sha256
    if sampling:
        evidence += sampling.evidence_sha256
    if point:
        evidence += point.evidence_sha256
    if inventory or sampling or point:
        inventory = Inventory(
            root_id=frame.structure_id,
            parent_id=result.parent_id,
            symbols=tuple(result.atoms.get_chemical_symbols()),
            additions=inventory.additions if inventory else (),
        )
    forces = result.forces_ev_per_a
    if (
        result.energy_hartree is None
        or (job.route.kind == "engrad" and forces is None)
        or (forces is not None and forces.shape != (len(rows), 3))
    ):
        raise ValueError(f"Missing energy or forces for structure {result.id}")
    return Evaluation(
        evaluation_id=_digest(f"{request_id}:{result.id}:{evidence}".encode()),
        structure_id=result.id,
        atom_ids=tuple(labels[i] for i in inputs),
        source_rows=rows,
        positions_angstrom=tuple(map(tuple, result.atoms.positions.tolist())),
        energy_hartree=result.energy_hartree,
        forces_ev_per_a=None if forces is None else tuple(map(tuple, forces.tolist())),
        xyz_sha256=submission.xyz_sha256,
        output_sha256=submission.output_sha256,
        inventory=inventory,
        sampling=sampling,
        path_point=point,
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
        self.fragments: dict[int, Fragment] = {}
        self.guest_symbols: tuple[str, ...] = ()
        self.assembly_state: tuple[int, int] | None = None
        self.jobs: dict[str, Job] = {}
        self.has_paths = False
        self.plan = tuple(self._intent(cfg) for cfg in config.steps)
        self.schema: _Version = (
            "chemrefine.scientific/3" if self.fragments else "chemrefine.scientific/2"
        )
        if any(item.kind in {"goat", "frequencies"} for item in self.plan):
            self.schema = "chemrefine.scientific/4"
        if self.has_paths:
            self.schema = "chemrefine.scientific/5"
        self.legacy = len(self.plan) == 1 and self.plan[0].kind == "engrad"
        if isinstance(saved, _Manifest) and not self.legacy:
            raise ValueError("Scientific settings changed. Use a fresh output directory.")
        if isinstance(saved, _History) and (
            self.plan != saved.plan or saved.version != self.schema
        ):
            raise ValueError("Scientific workflow settings changed. Use a fresh output directory.")

    def _intent(self, cfg: StepConfig) -> _Intent:
        """Pin the template and settings against a constant seed before any step runs."""
        ctx, engine, route = _route(self.config, cfg, self.state, self._path_results)
        if self.assembly_state:
            charge, multiplicity = self.assembly_state
            if (cfg.charge is None and charge != ctx.charge) or (
                cfg.multiplicity is None and multiplicity != ctx.multiplicity
            ):
                raise ValueError(
                    f"Step {cfg.step} must specify charge or multiplicity explicitly "
                    f"after assembly produced charge {charge}, multiplicity {multiplicity}"
                )
            self.assembly_state = (ctx.charge, ctx.multiplicity)
        for frame in self.frames:
            if cfg.step == 1:
                frame.require_isolated(charge=ctx.charge, multiplicity=ctx.multiplicity)
            else:
                # Guests can change parity. Neutral singlet solvent copies cannot.
                # Recheck the full, actual inventory at the step boundary.
                check_electrons(frame.symbols + self.guest_symbols, ctx.charge, ctx.multiplicity)
        if route.path:
            self.has_paths = True
            if cfg.step == 1:
                check_inputs(route.path, ctx)
            else:
                endpoint(route.path, ctx)
        if route.assembly:
            fragment = prepare_fragment(route.assembly, ctx.charge, ctx.multiplicity)
            self.fragments[cfg.step] = fragment
            self.assembly_state = (fragment.charge, fragment.multiplicity)
            if (
                route.assembly.count > 1
                and cfg.sample
                and (cfg.sample.method == "boltzmann" or cfg.sample.window_kcalmol is not None)
            ):
                raise ValueError(
                    "Solvent insertion stages cannot share a population or energy window"
                )
            if route.assembly.role == "guest" and fragment.template:
                self.guest_symbols += fragment.template.symbols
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
                version=self.schema,
                chemrefine_version=self.version,
                frames=self.frames,
                plan=self.plan,
                status=status,
                steps=tuple(self.proofs),
                digest="",
            )
            checksum = _digest(history.model_dump_json(exclude={"digest"}).encode())
            document = history.model_copy(update={"digest": checksum})
        io.write_tree_file(self.path, document.model_dump_json(indent=2), atomic=True)

    def _bind(
        self, cfg: StepConfig, state: PipelineState
    ) -> tuple[StepContext, GeometryTracking | FixedGeometryForces, ScientificRoute, _Receipt]:
        """Bind the exact parent evaluations, ordered after filtering, to the next request."""
        ctx, engine, route = _route(self.config, cfg, state, self._path_results)
        if route.path:
            previous = self.stages[-1].selected if self.stages else ()
            check_inputs(route.path, ctx, {v.structure_id: v.source_rows for v in previous})
        if self.fragments:
            for seed in state.structures:
                check_electrons(
                    tuple(seed.atoms.get_chemical_symbols()), ctx.charge, ctx.multiplicity
                )
            if cfg.sample and (
                cfg.sample.method == "boltzmann" or cfg.sample.window_kcalmol is not None
            ):
                compositions = {seed.atoms.get_chemical_formula() for seed in state.structures}
                if len(compositions) > 1:
                    raise ValueError(
                        "Population and energy-window selection require equal inventories"
                    )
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

    def _path_results(self, sid: str) -> tuple[Structure, ...]:
        """Read the actual band or directed path for an opt-in cache entry."""
        return tuple(image.structure for image in read_path(self.jobs[sid]).results)

    def before_step(self, cfg: StepConfig, state: PipelineState) -> PathReader | None:
        """Persist a new input boundary, or validate it before resuming an interrupted run."""
        self.state = state
        ctx, engine, route, proof = self._bind(cfg, state)
        self.jobs = {
            seed.id: Job(ctx, engine, route, seed, expected)
            for seed, expected in zip(state.structures, proof.rendered_sha256, strict=True)
        }
        if cfg.step > len(self.proofs):
            self.proofs.append(proof)
            self._save()
        elif proof.evaluations is None and _rendered_digests(ctx, route) != proof.rendered_sha256:
            raise ValueError("Pending job rendering changed. Use a fresh output directory.")

        return ctx.path_reader

    def verify_displacements(
        self, parent: Structure, children: tuple[Structure, ...], attempt: Path
    ) -> tuple[Structure, ...]:
        """Require the actual transient tensor and attach IDs before writing any child."""
        jobs = displacement_jobs(self.jobs[parent.id], parent, children, attempt)
        self.jobs.update((job.seed.id, job) for job in jobs)
        return tuple(job.seed for job in jobs)

    def verify_retry(self, best: Structure) -> Structure:
        """Trace either a primary or displaced seed through its archived attempts."""
        return self.jobs[best.id].retry(best)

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
            or cache.load_failure_records(ctx.step_dir)
        ):
            raise ValueError("Expected one successful cached evaluation per source frame")
        previous = {r.structure_id: r for r in self.stages[-1].selected} if self.stages else {}
        cached = iter(stored.results.structures)
        verified: list[Evaluation] = []
        paths: list[ReactionPath] = []
        for i, seed in enumerate(self.state.structures):
            parent = previous.get(seed.id)
            root = parent.inventory.root_id if parent and parent.inventory else seed.id
            verified.extend(
                _verify_job(
                    ctx,
                    engine,
                    route,
                    seed,
                    cached,
                    proof,
                    i,
                    self.by_id[root],
                    parent,
                    self.fragments,
                    self.source_id,
                    paths,
                )
            )
        if next(cached, None) is not None:
            raise ValueError("Unmatched cached structure after the last native frame")
        results = tuple(verified)
        if proof.evaluations is not None and proof.evaluations != results:
            raise ValueError("The scientific record and the verified evaluations disagree")
        by_id = {value.structure_id: value for value in results}
        survivors = filtering.apply(stored.results, cfg.sample)
        selected = tuple(by_id[s.id] for s in survivors.structures)
        output = self.fragments.get(cfg.step, ctx)
        self.stages.append(
            Stage(
                cfg.step,
                cfg.name,
                route.kind,
                output.charge,
                output.multiplicity,
                results,
                selected,
                cache_hit,
                tuple(paths),
            )
        )
        self.state = _state(
            self.by_id,
            selected,
            output.charge,
            cfg.step,
            path_history=any(stage.paths for stage in self.stages),
        )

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
    """Run or resume a sequence of verified molecular steps.

    Every step validates the native geometry and atom correspondence before the next
    step is admitted. A completed run is rechecked without submitting work.
    """
    with pipeline.run_lock(config.output_dir):
        pipeline.require_no_live_jobs(config)
        saved = _read(config) if io.file_there(config.output_dir / _FILENAME) else None
        return _Workflow(config, saved).execute(
            read_only=saved is not None and saved.status == "verified"
        )
