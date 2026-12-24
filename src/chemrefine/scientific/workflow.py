"""One opt-in force-label workflow. The ordinary pipeline and cache own the jobs.

A small, versioned companion record binds the imported identities to the exact files.
The first atomic write precedes any XYZ export. The second certifies the native result
and its correspondence with the cache. Loading requires both sources of evidence and
never calls the scheduler, embeds a molecule or rewrites a report.
"""

from __future__ import annotations

import hashlib
from dataclasses import dataclass
from typing import Literal, Self

import numpy as np
from pydantic import BaseModel, ConfigDict, Field, model_validator

from chemrefine import __version__, cache, filtering, ids, io, pipeline, step
from chemrefine.config import Config
from chemrefine.engines.api import FixedGeometryForces, get_engine
from chemrefine.scientific.inputs import Frame, read_frames, source_digests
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
    """One verified energy and force array, in the evaluated Cartesian row order.

    For output row i, source_rows[i] indexes the original frame. atom_ids[i],
    positions_angstrom[i] and forces_ev_per_a[i] always describe the same atom.
    The evaluation ID binds both labels to the input, state and native output.
    """

    evaluation_id: str
    structure_id: str
    atom_ids: tuple[str, ...]
    source_rows: tuple[int, ...]
    positions_angstrom: tuple[_Vector, ...]
    energy_hartree: float
    forces_ev_per_a: tuple[_Vector, ...]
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
class Run:
    """All verified labels and the subset selected by the configured sample rule."""

    frames: tuple[Frame, ...]
    charge: int
    multiplicity: int
    evaluations: tuple[Evaluation, ...]
    selected: tuple[Evaluation, ...]
    cache_hit: bool

    def as_state(self) -> PipelineState:
        """Return fresh selected structures, with atom_id and other arrays in result order."""
        frames = {frame.structure_id: frame for frame in self.frames}
        structures = []
        for result in self.selected:
            atoms = frames[result.structure_id].as_atoms()[list(result.source_rows)]
            atoms.positions[:] = result.positions_angstrom
            structures.append(
                Structure(
                    id=result.structure_id,
                    atoms=atoms,
                    energy_hartree=result.energy_hartree,
                    forces_ev_per_a=np.asarray(result.forces_ev_per_a),
                    converged=True,
                    terminated_normally=True,
                )
            )
        return PipelineState(tuple(structures))


def _context(config: Config, frames: tuple[Frame, ...]) -> tuple[StepContext, FixedGeometryForces]:
    """Validate the supported scope before any prepare, submit or cache adoption."""
    if len(config.steps) != 1:
        raise ValueError("Scientific records require exactly one energy and force step")
    cfg = config.steps[0]
    engine = get_engine(cfg.engine)
    if not isinstance(engine, FixedGeometryForces) or cfg.nms or cfg.on_failure != "stop":
        raise ValueError(
            "Expected a fixed-geometry force engine, no sampling of modes, on_failure=stop"
        )
    if cfg.sample is not None and cfg.sample.energy_type != "electronic":
        raise ValueError("Fixed-geometry force jobs support only electronic energy selection")
    seeds = []
    for i, frame in enumerate(frames):
        if frame.structure_id != str(i):
            raise ValueError("Scientific frames must follow the original input order")
        frame.require_isolated(
            charge=cfg.effective_charge(config.charge),
            multiplicity=cfg.effective_multiplicity(config.multiplicity),
        )
        seeds.append(Structure(id=frame.structure_id, atoms=frame.as_atoms()))
    return step.build_context(config, cfg, PipelineState(tuple(seeds)), engine), engine


def _rendered_digests(ctx: StepContext, engine: FixedGeometryForces) -> tuple[str, ...]:
    """Bind the actual rendering, including any template-dependent resource settings."""
    render = engine.force_input_renderer(ctx)
    return tuple(
        _digest(render(ids.input_geometry_path(ctx.step_dir, ctx.step_cfg.step, seed.id)).encode())
        for seed in ctx.prev_state.structures
    )


def _prepare(config: Config) -> _Manifest:
    """Capture an import and predict the exact engine inputs before the first export."""
    frames = read_frames(config.input or config.default_input())
    ctx, engine = _context(config, frames)
    if cache.has_results(ctx.step_dir) or io.file_there(cache.manifest_path(ctx.step_dir)):
        raise ValueError("Existing jobs lack an identity record. Use a fresh output directory.")
    request = _Request(
        engine=ctx.step_cfg.engine,
        chemrefine_version=__version__,
        charge=ctx.charge,
        multiplicity=ctx.multiplicity,
        fingerprint=step.derive_step_key(ctx, ctx.step_cfg, engine).fingerprint,
        frames=frames,
        rendered_sha256=_rendered_digests(ctx, engine),
    )
    return _Manifest(
        version="chemrefine.scientific/1",
        status="prepared",
        request=request,
        request_id=_digest(request.model_dump_json().encode()),
        evaluations=None,
    )


def _check_request(config: Config, saved: _Manifest) -> tuple[StepContext, FixedGeometryForces]:
    """Validate the original import, including labels absent from ordinary step keys."""
    request = saved.request
    if saved.request_id != _digest(request.model_dump_json().encode()):
        raise ValueError("Scientific input record changed")
    expected = {frame.source: frame.source_digest for frame in request.frames}
    if source_digests(config.input or config.default_input()) != expected:
        raise ValueError("Scientific source changed. Use a fresh output directory.")
    ctx, engine = _context(config, request.frames)
    if (ctx.step_cfg.engine, ctx.charge, ctx.multiplicity) != (
        request.engine,
        request.charge,
        request.multiplicity,
    ) or step.derive_step_key(ctx, ctx.step_cfg, engine).fingerprint != request.fingerprint:
        raise ValueError("Scientific settings changed. Use a fresh output directory.")
    return ctx, engine


def _verify_one(
    ctx: StepContext,
    engine: FixedGeometryForces,
    seed: Structure,
    result: Structure,
    saved: _Manifest,
    index: int,
) -> Evaluation:
    """Join one successful cached evaluation to the exact submitted and native rows."""
    number = ctx.step_cfg.step
    xyz = ids.input_geometry_path(ctx.step_dir, number, seed.id).read_bytes()
    expected = io.plain_xyz_text(seed.atoms, comment=f"step {number} {seed.id} input")
    if xyz != expected.encode():
        raise ValueError(f"Submitted geometry changed for structure {seed.id}")
    inp, out = engine.artifact_paths(ctx, seed.id)
    rendered = inp.read_bytes()
    if _digest(rendered) != saved.request.rendered_sha256[index]:
        raise ValueError(f"Rendered job input changed for structure {seed.id}")
    native = out.read_bytes()
    rows = engine.verify_force_rows(ctx, rendered.decode(), native.decode(), seed, result)
    frame = saved.request.frames[index]
    if sorted(rows) != list(range(len(frame.atom_ids))):
        raise ValueError(f"Incomplete atom correspondence for structure {seed.id}")
    forces = result.forces_ev_per_a
    if result.energy_hartree is None or forces is None or forces.shape != (len(rows), 3):
        raise ValueError(f"Missing energy or forces for structure {seed.id}")
    output_digest = _digest(native)
    return Evaluation(
        evaluation_id=_digest(f"{saved.request_id}:{seed.id}:{output_digest}".encode()),
        structure_id=seed.id,
        atom_ids=tuple(frame.atom_ids[i] for i in rows),
        source_rows=rows,
        positions_angstrom=tuple(map(tuple, result.atoms.positions.tolist())),
        energy_hartree=result.energy_hartree,
        forces_ev_per_a=tuple(map(tuple, forces.tolist())),
        xyz_sha256=_digest(xyz),
        output_sha256=output_digest,
    )


def _verify(config: Config, saved: _Manifest, *, cache_hit: bool) -> Run:
    """Verify the full unfiltered set, then project the current filter by structure ID."""
    ctx, engine = _check_request(config, saved)
    stored = cache.load(ctx.step_dir)
    if (
        stored is None
        or stored.fingerprint != saved.request.fingerprint
        or stored.parent_ids != tuple(s.id for s in ctx.prev_state.structures)
        or tuple(s.id for s in stored.results.structures) != stored.parent_ids
        or any(
            s.parent_id is not None or s.resolved_from is not None
            for s in stored.results.structures
        )
        or cache.load_failure_records(ctx.step_dir)
    ):
        raise ValueError("Expected one successful cached evaluation per source frame")
    results = tuple(
        _verify_one(ctx, engine, seed, result, saved, i)
        for i, (seed, result) in enumerate(
            zip(ctx.prev_state.structures, stored.results.structures, strict=True)
        )
    )
    if saved.evaluations is not None and saved.evaluations != results:
        raise ValueError("The scientific record and the verified evaluations disagree")
    by_id = {value.structure_id: value for value in results}
    survivors = filtering.apply(stored.results, ctx.step_cfg.sample)
    return Run(
        frames=saved.request.frames,
        charge=ctx.charge,
        multiplicity=ctx.multiplicity,
        evaluations=results,
        selected=tuple(by_id[s.id] for s in survivors.structures),
        cache_hit=cache_hit,
    )


def load(config: Config) -> Run:
    """Reopen a complete run read-only, without submission, embedding or cache repair.

    Pass a configuration resolved at the current location of the project. Legacy
    runs have no verified mapping and remain accessible through the ordinary readers.
    """
    saved = _Manifest.model_validate_json((config.output_dir / _FILENAME).read_bytes())
    if saved.evaluations is None:
        raise ValueError("The scientific run has no verified results")
    return _verify(config, saved, cache_hit=True)


def run(config: Config) -> Run:
    """Run or resume one fixed-geometry force step, with verified atom identities.

    Use a fresh output directory on first opt-in. Only this entry point creates
    scientific.json. A completed run is verified before reuse. An incomplete run
    can resume through the ordinary locked pipeline if its inputs still match.
    """
    path = config.output_dir / _FILENAME
    with pipeline.run_lock(config.output_dir):
        pipeline.require_no_live_jobs(config)
        if io.file_there(path):
            saved = _Manifest.model_validate_json(path.read_bytes())
            if saved.evaluations is not None:
                return _verify(config, saved, cache_hit=True)
            ctx, engine = _check_request(config, saved)
            if _rendered_digests(ctx, engine) != saved.request.rendered_sha256:
                raise ValueError("Pending job rendering changed. Use a fresh output directory.")
        else:
            saved = _prepare(config)
            io.write_tree_file(path, saved.model_dump_json(indent=2), atomic=True)
        (outcome,) = pipeline.run_from_frames(config, (f.as_atoms() for f in saved.request.frames))
        result = _verify(config, saved, cache_hit=outcome.cache_hit)
        completed = saved.model_copy(
            update={"status": "verified", "evaluations": result.evaluations}
        )
        io.write_tree_file(path, completed.model_dump_json(indent=2), atomic=True)
        return result
