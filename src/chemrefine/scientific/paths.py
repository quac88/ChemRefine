"""Check endpoint correspondence and retain native path order independently of selection."""

from __future__ import annotations

import json
import re
from dataclasses import dataclass, replace
from typing import cast

from ase import Atoms
from pydantic import BaseModel, ConfigDict

from chemrefine import ids, io
from chemrefine.engines.api import NativePoint, PathRoute
from chemrefine.scientific.inputs import Frame, read_frames
from chemrefine.scientific.jobs import Job, Submission, annotate_result, digest
from chemrefine.state import StepContext, Structure


class PathPoint(BaseModel):
    """Order and physical coordinates on one path, before filtering or energy sorting.

    Coordinate atom IDs identify the scanned bond, angle or dihedral in the
    submitted geometry. Native ordinals and mode numbers retain their own bases.
    """

    model_config = ConfigDict(frozen=True, extra="forbid", strict=True, allow_inf_nan=False)

    input_id: str
    branch: str
    marker: str | None
    ordinal: int
    coordinate: float | None
    target: float | None
    unit: str | None
    coordinate_atom_ids: tuple[str, ...]
    mode_index: int | None
    metric: str | None
    evidence_sha256: str
    converged: bool | None
    frequencies: tuple[tuple[int, float], ...] | None
    imaginary_freqs: tuple[tuple[int, float], ...] | None
    gibbs_hartree: float | None
    enthalpy_hartree: float | None
    energy_zpe_hartree: float | None


@dataclass(frozen=True)
class Image:
    """A native path point in evaluated order, with its submitted row indices."""

    structure: Structure
    inputs: tuple[int, ...]
    point: PathPoint


@dataclass(frozen=True)
class Trace:
    """Ordered observations from one submitted structure and any subsequent refinement."""

    submission: Submission
    points: tuple[Image, ...]
    saddle: Image | None
    sidecars: tuple[tuple[str, str], ...]

    @property
    def results(self) -> tuple[Image, ...]:
        """Only a compound search's refined candidate participates in step selection."""
        return (self.saddle,) if self.saddle is not None else self.points


def endpoint(route: PathRoute, ctx: StepContext) -> Frame | None:
    """Read and validate the product that the engine consumes directly from its template."""
    product = route.product
    if product is None:
        return None
    if product.suffix.lower() not in {".xyz", ".extxyz"} or not io.file_there(product):
        raise ValueError("A band requires an existing product XYZ file")
    frames = read_frames(product)
    if len(frames) != 1:
        raise ValueError("A band requires exactly one product geometry")
    frame = frames[0]
    if frame.source_format == "extxyz":
        from ase.io.extxyz import key_val_str_to_dict

        fields = str(key_val_str_to_dict(frame.comment)["Properties"]).split(":")
        if fields[:6] != ["species", "S", "1", "pos", "R", "3"]:
            raise ValueError("A product XYZ requires symbol and Cartesian coordinates first")
    state = re.fullmatch(r"\s*([+-]?\d+)\s+(\d+)\s*", frame.comment)
    if state and (int(state[1]), int(state[2])) != (ctx.charge, ctx.multiplicity):
        raise ValueError("The band endpoints must have the same charge and multiplicity")
    frame.require_isolated(charge=ctx.charge, multiplicity=ctx.multiplicity)
    return frame


def check_inputs(
    route: PathRoute,
    ctx: StepContext,
    prior_rows: dict[str, tuple[int | None, ...]] | None = None,
) -> None:
    """Validate the actual selected parents before starting any job of this step."""
    product = endpoint(route, ctx)
    for seed in ctx.prev_state.structures:
        if any(i < 0 or i >= len(seed.atoms) for i in route.indices):
            raise ValueError("Scan coordinate refers to an atom outside the submitted geometry")
        if product:
            _check_product(seed.atoms, product)
            if (
                prior_rows
                and not product.authored_atom_ids
                and not (product.atom_maps and all(product.atom_maps))
                and any(
                    old != row and product.symbols.count(product.symbols[row]) > 1
                    for row, old in enumerate(prior_rows[seed.id])
                )
            ):
                raise ValueError(
                    "Reordered or added atoms of the same element require explicit product "
                    "atom IDs or complete atom maps in the submitted order"
                )


def _check_product(atoms: Atoms, product: Frame) -> None:
    """Enforce native common row order and any explicit cross-endpoint assignments."""
    if tuple(atoms.get_chemical_symbols()) != product.symbols:
        raise ValueError("Band endpoints require identical elements in corresponding rows")
    if product.authored_atom_ids and tuple(atoms.arrays["atom_id"]) != product.atom_ids:
        raise ValueError("Product atom IDs disagree with the submitted endpoint order")
    if (
        product.atom_maps is not None
        and tuple(atoms.arrays.get("atom_map", ())) != product.atom_maps
    ):
        raise ValueError("Endpoint atom maps disagree in submitted order")


def read_path(job: Job) -> Trace:
    """Re-read every native image and trace its rows back to this job's original seed."""
    route = cast(PathRoute, job.route.path)
    submitted = job.read()
    product = endpoint(route, job.ctx)
    if product:
        _check_product(job.seed.atoms, product)
    native = route.read(
        submitted.rendered,
        submitted.native,
        job.paths[2],
        submitted.seed.atoms,
        product.as_atoms() if product else None,
    )
    if not native.points and native.saddle is None:
        raise ValueError("No verified path points or saddle")
    proof = digest(
        json.dumps(
            (submitted.output_sha256, native.sidecars, product.source_digest if product else None)
        ).encode()
    )
    labels = job.seed.atoms.arrays["atom_id"]

    def project(item: NativePoint, sid: str, parent: str | None) -> Image:
        seed = replace(job.seed, id=sid, parent_id=parent)
        value = item.value
        result = annotate_result(seed, submitted, value, item.rows)
        point = PathPoint(
            input_id=job.seed.id,
            ordinal=item.ordinal,
            branch=item.branch,
            marker=item.marker,
            coordinate=item.coordinate,
            target=item.target,
            unit=item.unit,
            coordinate_atom_ids=tuple(str(labels[i]) for i in item.atoms),
            mode_index=native.mode_index,
            metric=native.metric,
            evidence_sha256=proof,
            converged=value.converged,
            frequencies=None
            if value.frequencies is None
            else tuple(sorted(value.frequencies.items())),
            imaginary_freqs=None
            if value.imaginary_freqs is None
            else tuple(sorted(value.imaginary_freqs.items())),
            gibbs_hartree=value.gibbs_hartree,
            enthalpy_hartree=value.enthalpy_hartree,
            energy_zpe_hartree=value.energy_zpe_hartree,
        )
        return Image(result, tuple(submitted.rows[i] for i in item.rows), point)

    count = len(native.points)
    parent = job.seed.id if count > 1 else job.seed.parent_id
    names = ids.allocate_child_ids([job.seed.id], [count])
    points = tuple(
        project(item, sid, parent) for item, sid in zip(native.points, names, strict=True)
    )
    saddle = project(native.saddle, job.seed.id, job.seed.parent_id) if native.saddle else None
    return Trace(submitted, points, saddle, native.sidecars)
