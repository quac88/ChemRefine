"""Trace conformers and normal-mode displacements through the ordinary sampling jobs."""

from __future__ import annotations

from collections.abc import Iterator
from dataclasses import dataclass, replace
from pathlib import Path
from typing import Literal, cast

import numpy as np
from ase import Atoms
from pydantic import BaseModel, ConfigDict

from chemrefine import ids, io, nms
from chemrefine.correspondence import conformer_rows
from chemrefine.engines.api import ConformerReader, NmsCapableEngine, ParsedResult, VibrationReader
from chemrefine.scientific.jobs import Job, Submission, digest
from chemrefine.state import Structure


class Displacement(BaseModel):
    """One signed displacement in the verified frequency parent's Cartesian row order."""

    model_config = ConfigDict(frozen=True, extra="forbid", strict=True, allow_inf_nan=False)

    mode_index: int
    direction: Literal["pos", "neg"]
    atom_ids: tuple[str, ...]
    positions_angstrom: tuple[tuple[float, float, float], ...]


class Sampling(BaseModel):
    """Evidence for a sampled result, including the frequency data kept by the cache."""

    model_config = ConfigDict(frozen=True, extra="forbid", strict=True, allow_inf_nan=False)

    input_id: str
    evidence_sha256: str
    conformer_index: int | None = None
    displacement: Displacement | None = None
    resolved_from: str | None = None
    frequencies: tuple[tuple[int, float], ...] | None = None
    imaginary_freqs: tuple[tuple[int, float], ...] | None = None
    gibbs_hartree: float | None = None
    enthalpy_hartree: float | None = None
    energy_zpe_hartree: float | None = None


@dataclass(frozen=True)
class Sample:
    """An annotated native structure, its supporting submission and its lineage."""

    structure: Structure
    submission: Submission
    sampling: Sampling


def _annotate(
    seed: Structure, submitted: Submission, value: ParsedResult, order: tuple[int, ...]
) -> Structure:
    """Carry the input atom arrays into the native geometry and normal-mode row order."""
    if sorted(order) != list(range(len(seed.atoms))):
        raise ValueError(f"Incomplete atom correspondence for sample {seed.id}")
    atoms = seed.atoms[[submitted.rows[i] for i in order]]
    if tuple(atoms.get_chemical_symbols()) != value.symbols:
        raise ValueError(f"Changed elements in atom correspondence for sample {seed.id}")
    atoms.positions[:] = value.positions
    return Structure(
        id=seed.id,
        parent_id=seed.parent_id,
        atoms=atoms,
        energy_hartree=value.energy_hartree,
        forces_ev_per_a=value.forces_ev_per_a,
        terminated_normally=value.terminated_normally,
        converged=value.converged,
        gibbs_hartree=value.gibbs_hartree,
        enthalpy_hartree=value.enthalpy_hartree,
        energy_zpe_hartree=value.energy_zpe_hartree,
        frequencies=value.frequencies,
        imaginary_freqs=value.imaginary_freqs,
        normal_modes=value.normal_modes,
    )


def _check(actual: Structure | None, expected: Structure, *, modes: bool = False) -> None:
    """Validate every retained result field and the transient tensor before displacement."""
    if (
        actual is None
        or actual.id != expected.id
        or actual.parent_id != expected.parent_id
        or actual.resolved_from != expected.resolved_from
        or actual.terminated_normally != expected.terminated_normally
        or actual.converged != expected.converged
        or actual.energy_hartree != expected.energy_hartree
        or actual.gibbs_hartree != expected.gibbs_hartree
        or actual.enthalpy_hartree != expected.enthalpy_hartree
        or actual.energy_zpe_hartree != expected.energy_zpe_hartree
        or actual.frequencies != expected.frequencies
        or actual.imaginary_freqs != expected.imaginary_freqs
        or not np.array_equal(actual.atoms.numbers, expected.atoms.numbers)
        or not np.array_equal(actual.atoms.positions, expected.atoms.positions)
        or not np.array_equal(
            np.asarray(actual.forces_ev_per_a), np.asarray(expected.forces_ev_per_a)
        )
        or (
            modes
            and not np.array_equal(
                np.asarray(actual.normal_modes), np.asarray(expected.normal_modes)
            )
        )
    ):
        raise ValueError(f"Sampling result {expected.id} disagrees with native evidence")


def _conformers(job: Job, reader: ConformerReader) -> Iterator[Sample]:
    """Prove every native ensemble row independently, even on rejected conformers."""
    submitted = job.read()
    seed = job.seed
    native = reader(submitted.rendered, submitted.native, job.paths[2], seed.atoms)
    frames = native.frames
    children = ids.allocate_child_ids([seed.id], [len(frames)])
    parent = seed.id if len(frames) > 1 else seed.parent_id
    for index, (sid, value) in enumerate(zip(children, frames, strict=True)):
        rows = conformer_rows(native.reference, Atoms(value.symbols, positions=value.positions))
        structure = _annotate(replace(seed, id=sid, parent_id=parent), submitted, value, rows)
        evidence = Sampling(
            input_id=seed.id, evidence_sha256=native.sidecar_sha256, conformer_index=index
        )
        yield Sample(structure, submitted, evidence)


def _frequency(job: Job, submitted: Submission) -> Structure:
    """Compose the final tensor row map with every verified restart segment."""
    reader = cast(VibrationReader, job.route.vibrations)
    value, order = reader(submitted.rendered, submitted.native, submitted.seed.atoms)
    return _annotate(job.seed, submitted, value, order)


def _options(job: Job) -> nms.NmsOptions:
    """Use the same effective target, random seed and ranking policy as the scheduler."""
    return nms.resolved_options(cast(NmsCapableEngine, job.engine), job.ctx)


def _child_job(job: Job, parent: Submission, seed: Structure, attempt: Path) -> Job:
    """Bind the child to the parent's exact input with only its geometry path replaced.

    Relative suffixes permit read-only checks after the entire project moves.
    No absolute path from a recorded input is opened.
    """
    ctx = replace(job.ctx, step_dir=attempt)
    xyz = ids.input_geometry_path(attempt, ctx.step_cfg.step, seed.id)
    old = str(job.paths[0].relative_to(job.ctx.step_dir))
    new = str(xyz.relative_to(job.ctx.step_dir))
    prefix, _, suffix = parent.rendered.rpartition(old)
    rendered = prefix + new + suffix
    return Job(ctx, job.engine, job.route, seed, digest(rendered.encode()))


def displacement_jobs(
    job: Job, parent: Structure, children: tuple[Structure, ...], attempt: Path
) -> tuple[Job, ...]:
    """Verify the frequency parent and both signs before any child job is prepared."""
    submitted = job.read()
    verified = _frequency(job, submitted)
    _check(parent, verified, modes=True)
    planned = nms.planned_children(verified, _options(job))
    for actual, expected in zip(children, planned, strict=True):
        _check(actual, expected)
    return tuple(_child_job(job, submitted, seed, attempt) for seed in planned)


def _check_promotion(job: Job, child: Job, result: Structure) -> None:
    """A promotion must retain the actual winning submission and its final geometry."""
    for canonical, source in zip(job.paths, child.paths, strict=True):
        if canonical.read_bytes() != source.read_bytes():
            raise ValueError(f"Changed promoted job file {canonical.name}")
    xyz = ids.structure_artifact_path(job.ctx.step_dir, job.ctx.step_cfg.step, result.id, "xyz")
    if (
        xyz.read_bytes()
        != io.plain_xyz_text(result.atoms, comment=f"NMS-resolved {result.id}").encode()
    ):
        raise ValueError(f"Changed promoted geometry for {result.id}")


def _vibrations(job: Job) -> Iterator[Sample]:
    """Replay the displacement plan and selection from native files without installing it."""
    opts = _options(job)
    directory = job.ctx.step_dir / job.seed.id
    record = nms.recorded_winner(directory, opts)
    submitted = job.read(record[0] if record else None)
    parent = _frequency(job, submitted)
    children = nms.planned_children(parent, opts)
    runs: dict[str, tuple[Job, Submission]] = {}
    results: list[Structure] = []
    evidence = submitted.attempts + submitted.output_sha256
    if children:
        attempt = ids.latest_attempt_dir(directory)
        if attempt is None:
            raise ValueError(f"Missing displacement attempt for {parent.id}")
        for seed in children:
            child = _child_job(job, submitted, seed, attempt)
            run = child.read()
            results.append(_frequency(child, run))
            runs[seed.id] = (child, run)
            evidence += run.xyz_sha256 + child.expected_input + run.attempts + run.output_sha256
    for result in nms.verified_survivors(parent, results, job.ctx, opts):
        winner = result.resolved_from
        if winner != (record[1] if record else None):
            raise ValueError(f"Unproven normal-mode promotion for {parent.id}")
        displacement = None
        run = submitted
        if runs:
            child, run = runs[winner or result.id]
            if winner:
                _check_promotion(job, child, result)
            # Only decode a suffix we just generated from the verified mode table.
            _, mode, sign = child.seed.id.rsplit("_", 2)
            displacement = Displacement(
                mode_index=int(mode[1:]),
                direction=cast(Literal["pos", "neg"], sign),
                atom_ids=tuple(child.seed.atoms.arrays["atom_id"].tolist()),
                positions_angstrom=tuple(map(tuple, child.seed.atoms.positions.tolist())),
            )
        if result.frequencies is None or result.imaginary_freqs is None:
            raise ValueError(f"Missing verified vibration table for {result.id}")
        yield Sample(
            result,
            run,
            Sampling(
                input_id=parent.id,
                evidence_sha256=digest(evidence.encode()),
                displacement=displacement,
                resolved_from=winner,
                frequencies=tuple(sorted(result.frequencies.items())),
                imaginary_freqs=tuple(sorted(result.imaginary_freqs.items())),
                gibbs_hartree=result.gibbs_hartree,
                enthalpy_hartree=result.enthalpy_hartree,
                energy_zpe_hartree=result.energy_zpe_hartree,
            ),
        )


def verify_samples(job: Job, cached: Iterator[Structure]) -> Iterator[Sample]:
    """Compare the full native result sequence with the ordinary unfiltered cache."""
    samples = _conformers(job, job.route.conformers) if job.route.conformers else _vibrations(job)
    for sample in samples:
        _check(next(cached, None), sample.structure)
        yield sample
