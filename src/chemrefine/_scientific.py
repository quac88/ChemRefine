"""Private evidence for a scientific handoff. No IDs are synthesized from file names."""

from __future__ import annotations

from typing import NamedTuple


class Provenance(NamedTuple):
    """Independent references for one calculation, including its exact attempt."""

    source: str
    geometry: str
    state: str
    settings: str
    evaluation: str
    attempt: str


class Label(NamedTuple):
    """Evaluated atom IDs and output-to-source row indices for one property."""

    provenance: Provenance | None
    atom_ids: tuple[str, ...]
    rows: tuple[int, ...]


class Pair(NamedTuple):
    """Energy and Cartesian force evidence, with absent properties kept separate."""

    energy: Label | None
    forces: Label | None


class Correspondence(NamedTuple):
    """One output-to-previous map over an established atom lineage."""

    label: Label
    order: tuple[int, ...]


class MolecularState(NamedTuple):
    """Complete isolated molecule, with element numbers in source and evaluated order."""

    source: bytes
    evaluated: bytes
    rows: tuple[int, ...]
    charge: int
    multiplicity: int

    def compatible(self) -> bool:
        """Check a producer-supplied row map and full-electron spin constraints."""
        from chemrefine import _decisions

        if type(self.charge) is not int or type(self.multiplicity) is not int:
            return False
        if not _permutation(self.rows, len(self.source)):
            return False
        electrons = sum(self.source) - self.charge
        unpaired = self.multiplicity - 1
        valid = (
            bool(self.source)
            and all(1 <= z <= 118 for z in self.source)
            and self.evaluated == bytes(self.source[i] for i in self.rows)
            and 0 <= unpaired <= electrons
            and (electrons - unpaired) % 2 == 0
        )
        if not -(2**63) <= self.charge < 2**63 or not 0 <= self.multiplicity < 2**64:
            return valid
        return _decisions.choose(self, valid)


def _permutation(rows: tuple[int, ...], count: int) -> bool:
    """Require one exact integer for each zero-based source position."""
    return (
        len(rows) == count and all(type(i) is int for i in rows) and set(rows) == set(range(count))
    )


def _valid(label: Label) -> bool:
    """Reject ambiguous identity even when both properties share the mistake."""
    ids = label.atom_ids
    return (
        bool(ids)
        and all(name.strip() for name in ids)
        and len(set(ids)) == len(ids)
        and _permutation(label.rows, len(ids))
    )


def compose(label: Label, order: tuple[int, ...]) -> Label:
    """Propagate an established permutation within an evaluation without moving any arrays."""
    from chemrefine import _decisions

    if not _valid(label) or not _permutation(order, len(label.rows)):
        raise ValueError("invalid atom correspondence")
    expected = (tuple(label.atom_ids[i] for i in order), tuple(label.rows[i] for i in order))
    ids, rows = _decisions.choose(Correspondence(label, order), expected)
    return Label(label.provenance, ids, rows)


def pair(energy: Label | None, forces: Label | None) -> str:
    """Assess a shared evaluation. An old result cannot prove identity from its shape."""
    from chemrefine import _decisions

    if energy is None:
        expected = "missing-energy"
    elif forces is None:
        expected = "missing-forces"
    elif (
        energy.provenance is None
        or forces.provenance is None
        or not all(v.strip() for proof in (energy.provenance, forces.provenance) for v in proof)
    ):
        expected = "unverified"
    elif energy != forces or not _valid(energy) or not _valid(forces):
        expected = "conflict"
    else:
        expected = "match"
    return _decisions.choose(Pair(energy, forces), expected)
