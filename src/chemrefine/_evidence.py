"""Opt-in bridge from verified scientific workflow receipts to labelled inputs.

The producer verifies native jobs and supplies the document digest and selected
evaluation IDs independently. Never search for files or use an embedded checksum
as proof of where the document came from.
"""

from __future__ import annotations

import hashlib
from collections.abc import Iterator, Sequence
from contextlib import contextmanager
from contextvars import ContextVar
from dataclasses import dataclass
from typing import TYPE_CHECKING, Annotated, Literal, NamedTuple, TypeAlias

import numpy as np
from pydantic import BaseModel, ConfigDict, Field, TypeAdapter

from chemrefine import _scientific as s
from chemrefine.errors import ConfigError

if TYPE_CHECKING:
    from chemrefine.state import Structure


class Binding(NamedTuple):
    """Expected and observed fingerprints, then (structure, evaluation) pairs."""

    expected: str
    observed: str
    available: tuple[tuple[str, str], ...]
    selected: tuple[tuple[str, str], ...]

    def indices(self) -> list[int] | None:
        """Select each revision at most once and preserve the requested order."""
        from chemrefine import _decisions

        positions = {rev: i for i, (_, rev) in enumerate(self.available)}
        revisions = {rev for _, rev in self.selected}
        valid = (
            self.expected
            and self.expected == self.observed
            and self.selected
            and len(positions) == len(self.available)
            and len(revisions) == len(self.selected)
            and all(sid and rev for sid, rev in self.available)
            and all(
                rev in positions and self.available[positions[rev]][0] == sid
                for sid, rev in self.selected
            )
        )
        indices = [positions[rev] for _, rev in self.selected] if valid else None
        return _decisions.choose(self, indices)


class Inventory(NamedTuple):
    """Original and newly introduced atoms, projected into evaluated order."""

    source: tuple[str, ...]
    additions: tuple[str, ...]
    evaluated: tuple[str, ...]
    rows: tuple[int | None, ...]

    def indices(self) -> list[int] | None:
        """Map to the complete inventory without assigning a new atom a seed row."""
        from chemrefine import _decisions

        if any(
            i is not None and (type(i) is not int or not 0 <= i < len(self.source))
            for i in self.rows
        ):
            return None
        atoms = self.source + self.additions
        at = {atom: i for i, atom in enumerate(atoms)}
        originals = {atom: i for i, atom in enumerate(self.source)}
        valid = (
            self.source
            and len(self.rows)
            == len(self.evaluated)
            == len(atoms)
            == len(at)
            == len(set(self.evaluated))
            and all(atom and "\x00" not in atom for atom in atoms)
            and all(
                atom in at and originals.get(atom) == row
                for atom, row in zip(self.evaluated, self.rows, strict=True)
            )
        )
        indices = [at[atom] for atom in self.evaluated] if valid else None
        return _decisions.choose(self, indices)


_Digest: TypeAlias = Annotated[str, Field(pattern=r"^[0-9a-f]{64}$")]
_Vector: TypeAlias = tuple[float, float, float]


class _Fields(BaseModel):
    """Only the consumer's fields. The producer owns the full schema and native checks."""

    model_config = ConfigDict(strict=True, allow_inf_nan=False, defer_build=True)


class _Atoms(_Fields):
    """An ordered set of atom labels with known elements."""

    atom_ids: tuple[str, ...]
    symbols: tuple[str, ...]


class _Frame(_Atoms):
    """The original source frame."""

    structure_id: str
    source_digest: _Digest
    source_index: int = Field(ge=0)


class _Assembly(_Fields):
    """Inserted fragments in placement order, including their new labels."""

    root_id: str
    parent_id: str | None
    symbols: tuple[str, ...]
    additions: tuple[_Atoms, ...]


class _Sampling(_Fields):
    """Original child identity if a child replaced its parent."""

    resolved_from: str | None = None


class _Evaluation(_Fields):
    """Labels from a single job attempt in evaluated row order."""

    evaluation_id: _Digest
    structure_id: str
    atom_ids: tuple[str, ...]
    source_rows: tuple[int | None, ...]
    positions_angstrom: tuple[_Vector, ...]
    energy_hartree: float
    forces_ev_per_a: tuple[_Vector, ...] | None
    output_sha256: _Digest
    inventory: _Assembly | None = None
    sampling: _Sampling | None = None


class _State(_Fields):
    """The requested electronic state."""

    charge: int
    multiplicity: int


class _Request(_State):
    """Single-stage request in version one."""

    frames: tuple[_Frame, ...]
    fingerprint: str


class _Stage(_Fields):
    """Evaluations and their shared request identity."""

    request_id: _Digest
    evaluations: tuple[_Evaluation, ...]


class _Single(_Stage):
    """Verified single-stage receipt."""

    version: Literal["chemrefine.scientific/1"]
    status: Literal["verified"]
    request: _Request


class _Plan(_State):
    """One requested operation in workflow order."""

    number: int
    kind: str


class _Step(_Stage):
    """One completed stage in workflow order."""

    fingerprint: str


class _History(_Fields):
    """Verified workflow, including assembly, sampling and path records."""

    version: Literal[
        "chemrefine.scientific/2",
        "chemrefine.scientific/3",
        "chemrefine.scientific/4",
        "chemrefine.scientific/5",
    ]
    status: Literal["verified"]
    frames: tuple[_Frame, ...]
    plan: tuple[_Plan, ...]
    steps: tuple[_Step, ...]


@dataclass(frozen=True)
class Receipt:
    """Bind an independently pinned document to one verified producer selection.

    The selected evaluation IDs follow survivor order. Charge and multiplicity
    come from the verified output stage. Docking can change the electronic state
    relative to the input plan.
    """

    document: bytes
    sha256: str
    step: int
    fingerprint: str
    selected: tuple[str, ...]
    charge: int
    multiplicity: int

    def labels(self, structures: Sequence[Structure]) -> tuple[s.Pair, ...]:
        """Compare the actual inputs before granting any label a provenance."""
        try:
            if hashlib.sha256(self.document).hexdigest() != self.sha256:
                raise ValueError("unexpected scientific document")
            data = TypeAdapter(_Single | _History).validate_json(self.document)
            if type(self.step) is not int or self.step < 1:
                raise ValueError("invalid step")
            record: _Stage
            if isinstance(data, _Single):
                if self.step != 1:
                    raise ValueError("wrong single step")
                frames, record = data.request.frames, data
                observed = data.request.fingerprint
                requested = data.request.charge, data.request.multiplicity
            else:
                if len(data.steps) != len(data.plan) or self.step > len(data.steps):
                    raise ValueError("incomplete workflow")
                plan = data.plan[self.step - 1]
                if plan.number != self.step:
                    raise ValueError("wrong stage")
                frames, record = data.frames, data.steps[self.step - 1]
                observed = data.steps[self.step - 1].fingerprint
                requested = plan.charge, plan.multiplicity
                if plan.kind in {"docker", "solvator"}:
                    requested = self.charge, self.multiplicity
            roots = {f.structure_id: f for f in frames}
            if len(roots) != len(frames) or requested != (self.charge, self.multiplicity):
                raise ValueError("ambiguous source or state")
            available = tuple((ev.structure_id, ev.evaluation_id) for ev in record.evaluations)
            wanted = tuple((r.id, rev) for r, rev in zip(structures, self.selected, strict=True))
            indices = Binding(self.fingerprint, observed, available, wanted).indices()
            if indices is None:
                raise ValueError("missing or stale evaluation")
            return tuple(
                self._pair(roots, record.request_id, record.evaluations[index], row)
                for index, row in zip(indices, structures, strict=True)
            )
        except (KeyError, ValueError) as exc:
            raise ConfigError(
                f"scientific evidence does not match selected inputs at step {self.step}"
            ) from exc

    def _pair(
        self, roots: dict[str, _Frame], request: str, ev: _Evaluation, row: Structure
    ) -> s.Pair:
        """Check every Cartesian row against its independent property record."""
        from ase.data import atomic_numbers

        inv = ev.inventory
        frame = roots[inv.root_id if inv else ev.structure_id]
        extra = inv.additions if inv else ()
        groups = (frame, *extra)
        labels = tuple(atom for group in extra for atom in group.atom_ids)
        if any(len(g.atom_ids) != len(g.symbols) for g in groups) or any(
            not name.strip() for name in ev.atom_ids
        ):
            raise ValueError("invalid source rows")
        order = Inventory(frame.atom_ids, labels, ev.atom_ids, ev.source_rows).indices()
        source = bytes(atomic_numbers[symbol] for group in groups for symbol in group.symbols)
        numbers = bytes(row.atoms.numbers.tolist())
        if (
            order is None
            or not s.MolecularState(
                source, numbers, tuple(order), self.charge, self.multiplicity
            ).compatible()
        ):
            raise ValueError("inconsistent atom inventory or state")
        ids = row.atoms.arrays.get("atom_id")
        positions = np.asarray(ev.positions_angstrom, dtype="<f8")
        forces = row.forces_ev_per_a
        # Equality alone would let True stand for 1.0 or a one-element
        # array stand for a scalar in a verified training pair.
        energy = row.energy_hartree
        if (
            isinstance(energy, bool)
            or not isinstance(energy, (int, float, np.integer, np.floating))
            or (forces is not None and forces.dtype.kind not in "iuf")
        ):
            raise ValueError("invalid numeric labels")
        if (
            (ids is not None and tuple(ids.tolist()) != ev.atom_ids)
            or (inv is not None and inv.symbols != tuple(row.atoms.get_chemical_symbols()))
            or row.parent_id != (inv.parent_id if inv else None)
            or row.resolved_from != (ev.sampling.resolved_from if ev.sampling else None)
            or not np.array_equal(positions, row.atoms.positions)
            # Scalar comparison can round the reference down to float32.
            or not np.array_equal(energy, ev.energy_hartree)
            or (forces is None) != (ev.forces_ev_per_a is None)
            or (
                forces is not None
                and (
                    forces.shape != positions.shape
                    or not np.array_equal(forces, np.asarray(ev.forces_ev_per_a))
                )
            )
        ):
            raise ValueError("selected values or lineage changed")
        proof = s.Provenance(
            f"{frame.source_digest}:{frame.source_index}",
            hashlib.sha256(numbers + positions.tobytes()).hexdigest(),
            f"{self.charge}:{self.multiplicity}",
            request,
            ev.evaluation_id,
            ev.output_sha256,
        )
        label = s.Label(proof, ev.atom_ids, tuple(order))
        return s.Pair(label, None if forces is None else label)


_active: ContextVar[Receipt | None] = ContextVar("scientific_receipt", default=None)


def current() -> Receipt | None:
    """Supply explicitly scoped evidence to the training split, if any."""
    return _active.get()


@contextmanager
def using(receipt: Receipt) -> Iterator[None]:
    """Check a particular verified selection when the trainer consumes its labels."""
    token = _active.set(receipt)
    try:
        yield
    finally:
        _active.reset(token)
