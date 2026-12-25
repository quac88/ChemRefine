"""Portable, versioned scientific observations without a live execution capability."""

from __future__ import annotations

import hashlib
import json
from typing import Annotated, Any, Literal, Self

from ase.data import atomic_numbers
from pydantic import BaseModel, ConfigDict, Field, model_validator

from chemrefine import __version__
from chemrefine.scientific import Frame, Inventory, PathPoint, Sampling

Digest = Annotated[str, Field(pattern=r"^[0-9a-f]{64}$")]
Identifier = Annotated[str, Field(pattern=r"^[0-9a-f]{32}$")]
Producer = Annotated[str, Field(pattern=r"^[A-Za-z0-9][A-Za-z0-9_.-]{0,63}$")]
_Label = Annotated[str, Field(min_length=1, max_length=256)]
_Vector = tuple[float, float, float]
_Cell = tuple[_Vector, _Vector, _Vector]
_Modes = tuple[tuple[int, float], ...]
_Index = Annotated[int, Field(ge=0)]


def canonical(value: object) -> bytes:
    """Stable encoding, independent of mapping order and installer locale."""
    return json.dumps(value, sort_keys=True, separators=(",", ":"), allow_nan=False).encode()


def digest(value: object) -> str:
    """Identify a versioned value, without granting authority over it."""
    return hashlib.sha256(canonical(value)).hexdigest()


class _Record(BaseModel):
    """Keep published data closed, immutable and free of implicit numeric conversions."""

    model_config = ConfigDict(
        strict=True, extra="forbid", frozen=True, allow_inf_nan=False, hide_input_in_errors=True
    )


class Task(_Record):
    """One ordered calculation input under its original submission."""

    task_index: _Index
    structure_id: _Label
    input_sha256: Digest
    exit_code: int | None
    scratch_kept: bool | None = None


class Attempt(_Record):
    """An execution occurrence, with no host, scheduler or account identifiers."""

    attempt_id: Identifier
    step: int = Field(ge=1)
    ntasks: int = Field(ge=1)
    cpus_per_task: int = Field(ge=1)
    gpus: _Index
    state: Literal["drained", "inactive", "confirmed_inactive"]
    script_sha256: Digest
    tasks: tuple[Task, ...] = Field(min_length=1)
    is_array: bool = False
    local: bool | None = None
    memory_mb: int | None = Field(default=None, ge=0)

    @model_validator(mode="after")
    def _check_tasks(self) -> Self:
        """Do not silently reorder an array's task mapping."""
        if any(t.task_index != i for i, t in enumerate(self.tasks)):
            raise ValueError("Task positions must start at zero and be consecutive.")
        return self


class SourceFrame(_Record):
    """Scoped original atom identity and source digest without filenames or comments."""

    structure_id: _Label
    source_digest: Digest
    source_index: _Index
    atom_ids: tuple[_Label, ...]
    symbols: tuple[str, ...]
    positions_angstrom: tuple[_Vector, ...]
    source_format: Literal["xyz", "extxyz", "smiles"] = "xyz"
    authored_atom_ids: bool = False
    atom_maps: tuple[int, ...] | None = None
    isotopes: tuple[int, ...] | None = None
    formal_charges: tuple[int, ...] | None = None
    added_hydrogens: tuple[bool, ...] | None = None
    masses: tuple[float, ...] | None = None
    origin_groups: tuple[_Label, ...] | None = None
    pbc: tuple[bool, bool, bool] = (False, False, False)
    cell_angstrom: _Cell | None = None
    charge: int | None = None
    multiplicity: int | None = None

    @model_validator(mode="after")
    def _check_frame(self) -> Self:
        """Reuse the scientific reader's atom, isotope, state and boundary invariants."""
        Frame.model_validate({"source": "frame", **self.model_dump()})
        return self


class Observation(_Record):
    """A single occurrence. Equal coordinates do not imply equivalent results."""

    structure_id: _Label
    symbols: tuple[str, ...] = Field(min_length=1)
    positions_angstrom: tuple[_Vector, ...]
    energy_hartree: float | None = None
    parent_id: _Label | None = None
    resolved_from: _Label | None = None
    converged: bool | None = None
    terminated_normally: bool | None = None
    forces_ev_per_a: tuple[_Vector, ...] | None = None
    frequencies: _Modes | None = None
    imaginary_freqs: _Modes | None = None
    gibbs_hartree: float | None = None
    enthalpy_hartree: float | None = None
    energy_zpe_hartree: float | None = None
    atom_ids: tuple[_Label, ...] | None = None
    source_rows: tuple[_Index | None, ...] | None = None
    evaluation_id: Digest | None = None
    xyz_sha256: Digest | None = None
    output_sha256: Digest | None = None
    inventory: Inventory | None = None
    sampling: Sampling | None = None
    path_point: PathPoint | None = None
    cell_angstrom: _Cell | None = None
    pbc: tuple[bool, bool, bool] = (False, False, False)
    isotopes: tuple[int, ...] | None = None

    @model_validator(mode="after")
    def _check_columns(self) -> Self:
        """Reject inconsistent rows before arrays or labels enter the store."""
        n = len(self.symbols)
        if any(not atomic_numbers.get(symbol) for symbol in self.symbols):
            raise ValueError("Unknown element.")
        for column in (
            self.positions_angstrom,
            self.forces_ev_per_a,
            self.atom_ids,
            self.source_rows,
            self.isotopes,
        ):
            if column is not None and len(column) != n:
                raise ValueError("Observation rows do not match the atom count.")
        if self.atom_ids and len(set(self.atom_ids)) != n:
            raise ValueError("Repeated atom identity in one occurrence.")
        if any(self.pbc) and self.cell_angstrom is None:
            raise ValueError("Periodic observations need a cell.")
        for modes in (self.frequencies, self.imaginary_freqs):
            if modes and len(dict(modes)) != len(modes):
                raise ValueError("Repeated mode index.")
        return self


class PathGroup(_Record):
    """A path lists occurrence ordinals, including images that did not survive selection."""

    input_id: _Label
    points: tuple[_Index, ...]
    saddle: _Index | None = None
    sidecars: tuple[tuple[_Label, Digest], ...] = ()


class Stage(_Record):
    """Calculation context shared by observations in one step, in native order."""

    number: int = Field(ge=1)
    engine: _Label
    operation: _Label | None = None
    name: _Label | None = None
    charge: int
    multiplicity: int = Field(ge=1)
    fingerprint: str = Field(pattern=r"^[a-f0-9]{16,64}$")
    cache_hit: bool
    observations: tuple[Observation, ...] = Field(min_length=1)
    selected: tuple[_Index, ...]
    kind: _Label | None = None
    algorithm: _Label | None = None
    basis: _Label | None = None
    xc: _Label | None = None
    paths: tuple[PathGroup, ...] = ()
    evaluated: tuple[_Index, ...] | None = None
    passthrough: bool = False
    roles: tuple[Annotated[str, Field(pattern=r"^T(?:0[1-9]|[1-5][0-9]|6[01])$")], ...] = Field(
        default=(), exclude_if=lambda items: not items
    )

    @model_validator(mode="after")
    def _check_order(self) -> Self:
        """Check that every selected evaluation and path belongs to this step."""
        n = len(self.observations)
        admitted = set(range(n) if self.evaluated is None else self.evaluated)
        if (
            not admitted
            or (self.evaluated is not None and len(admitted) != len(self.evaluated))
            or max(admitted) >= n
            or not set(self.selected) <= admitted
            or len(set(self.selected)) != len(self.selected)
        ):
            raise ValueError("Invalid evaluation or selection ordinal.")
        for group in self.paths:
            last = group.saddle if group.saddle is not None else -1
            if max((*group.points, last)) not in range(n):
                raise ValueError("Invalid path ordinal.")
        return self


def _validate_text(value: Any) -> None:
    """Bound free text even inside nested scientific records. Paths stay private."""
    if isinstance(value, dict):
        for field in value.values():
            _validate_text(field)
    elif isinstance(value, list):
        for item in value:
            _validate_text(item)
    elif isinstance(value, str) and (
        not value.isprintable()
        or len(value) > 512
        or value.startswith(("/", "~"))
        or "\\" in value
        or "../" in value
        or "://" in value
        or "crn:v1:" in value
    ):
        raise ValueError(
            "Use portable scientific identifiers, without paths or account references."
        )


class ResultManifest(_Record):
    """One result snapshot from one completed invocation. No code or recovery inputs."""

    version: Literal["chemrefine.results/1"] = "chemrefine.results/1"
    chemrefine_version: _Label = __version__
    producer: Producer
    label: str = Field(min_length=1, max_length=128)
    run_id: Identifier
    config_sha256: Digest
    action: Literal[
        "run", "pipeline", "resume", "rerun", "rerun-errors", "rebuild-cache", "rebuild-nms"
    ]
    started_at: float = Field(ge=0)
    ended_at: float = Field(ge=0)
    evidence: Literal["scientific", "cache"]
    steps: tuple[Stage, ...] = Field(min_length=1)
    attempts: tuple[Attempt, ...] = ()
    frames: tuple[SourceFrame, ...] = ()
    plan_revision: Digest | None = Field(default=None, exclude_if=lambda value: value is None)

    @model_validator(mode="after")
    def _check_run(self) -> Self:
        """Check closure of the execution references and the claimed evidence type."""
        if self.label.strip() != self.label or "/" in self.label:
            raise ValueError("Use a short label without surrounding spaces or path separators.")
        if self.ended_at < self.started_at:
            raise ValueError("Completion predates the start.")
        if len({a.attempt_id for a in self.attempts}) != len(self.attempts) or any(
            a.step > len(self.steps) for a in self.attempts
        ):
            raise ValueError("Conflicting attempt or missing step.")
        frames = {f.structure_id: f for f in self.frames}
        if len(frames) != len(self.frames) or bool(frames) != (self.evidence == "scientific"):
            raise ValueError("Missing, duplicate or unexpected source frames.")
        for i, stage in enumerate(self.steps, 1):
            if stage.number != i:
                raise ValueError("Step numbers must start at one and be consecutive.")
            for row in stage.observations:
                facts = (
                    row.xyz_sha256,
                    row.output_sha256,
                    row.evaluation_id,
                    row.source_rows,
                    row.atom_ids,
                )
                if frames:
                    if None in facts or row.energy_hartree is None:
                        raise ValueError("Scientific observations require complete evidence.")
                    _check_atoms(frames, row)
                elif any(
                    fact is not None
                    for fact in (*facts, row.path_point, row.inventory, row.sampling)
                ):
                    raise ValueError("A cached result cannot claim verified identities.")
        _validate_text(self.model_dump(mode="json", exclude={"version"}))
        return self

    @property
    def revision(self) -> str:
        """Bind the scientific records and every occurrence to this exact snapshot."""
        return digest(self.model_dump(mode="json"))

    def summary(self) -> dict[str, Any]:
        """Return portable counts and a final-step energy only where directly recorded."""
        last = self.steps[-1]
        energies = [o.energy_hartree for o in last.observations if o.energy_hartree is not None]
        return {
            "revision": self.revision,
            "producer": self.producer,
            "label": self.label,
            "run_id": self.run_id,
            "action": self.action,
            "started_at": self.started_at,
            "ended_at": self.ended_at,
            "evidence": self.evidence,
            "steps": len(self.steps),
            "observations": sum(len(step.observations) for step in self.steps),
            "attempts": len(self.attempts),
            "engines": list(dict.fromkeys(step.engine for step in self.steps)),
            "selected": sum(len(step.selected) for step in self.steps),
            "minimum_energy_hartree": None if last.passthrough else min(energies, default=None),
        }


def _check_atoms(frames: dict[str, SourceFrame], row: Observation) -> None:
    """Check one-to-one original and inserted atom correspondence, without geometrical guesses."""
    inv = row.inventory
    frame = frames.get(inv.root_id if inv else row.structure_id)
    if frame is None or (inv and inv.symbols != row.symbols):
        raise ValueError("Missing root frame or inconsistent inventory.")
    added = (
        {}
        if inv is None
        else {
            name: element
            for fragment in inv.additions
            for name, element in zip(fragment.atom_ids, fragment.symbols, strict=True)
        }
    )
    original = list(zip(frame.atom_ids, frame.symbols, strict=True))
    actual = list(zip(row.atom_ids or (), row.symbols, strict=True))
    rows = row.source_rows or ()
    if (
        sorted(i for i in rows if i is not None) != list(range(len(original)))
        or any(
            (added.get(name) != symbol if i is None else original[i] != (name, symbol))
            for (name, symbol), i in zip(actual, rows, strict=True)
        )
        or len(original) + len(added) != len(actual)
    ):
        raise ValueError("Atom labels or row mapping disagree with the source.")
