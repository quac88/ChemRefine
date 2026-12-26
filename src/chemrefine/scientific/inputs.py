"""Read-only molecular imports for the opt-in, fixed-inventory scientific route.

The source digest covers the bytes parsed, before centering, rounding or rendering.
Atom IDs identify local occurrences. Even equal labels in two independently imported
frames are not evidence that a particular nucleus moved between them.
"""

from __future__ import annotations

import csv
import hashlib
import re
import shlex
from collections.abc import Iterator
from io import StringIO
from pathlib import Path
from typing import Any, Literal, Self

import numpy as np
from ase import Atoms
from ase.data import atomic_numbers
from pydantic import BaseModel, ConfigDict, Field, model_validator

from chemrefine import io

_Vector = tuple[float, float, float]


def check_electrons(symbols: tuple[str, ...], charge: int, multiplicity: int) -> None:
    """Check the spin range and parity for an isolated molecule's full electron count."""
    electrons = sum(atomic_numbers[s] for s in symbols) - charge
    if not 0 <= multiplicity - 1 <= electrons or (electrons - multiplicity + 1) % 2:
        raise ValueError("charge and multiplicity are incompatible with the electron count")


class Frame(BaseModel):
    """One immutable seed, with zero-based source ordinal and a run-local label.

    Atom-indexed tuples follow the coordinate rows. Zero in an isotope or atom-map
    column means unspecified. An optional mass override in u is independent of the
    isotope label. Plain XYZ assumes Å and an isolated calculation. The comment
    preserves the distinction between defaults and explicit source metadata.
    For SMILES, added_hydrogens distinguishes hydrogens appended by AddHs
    from explicitly written hydrogen atoms retained during parsing.
    """

    model_config = ConfigDict(frozen=True, extra="forbid", allow_inf_nan=False, strict=True)

    structure_id: str = Field(min_length=1)
    source: str = Field(min_length=1)
    source_digest: str = Field(pattern=r"^[0-9a-f]{64}$")
    source_index: int = Field(ge=0)
    atom_ids: tuple[str, ...]
    symbols: tuple[str, ...]
    positions_angstrom: tuple[_Vector, ...]
    source_format: Literal["xyz", "extxyz", "smiles"] = "xyz"
    comment: str = ""
    smiles: str | None = None
    authored_atom_ids: bool = False
    isotopes: tuple[int, ...] | None = None
    masses: tuple[float, ...] | None = None
    origin_groups: tuple[str, ...] | None = None
    atom_maps: tuple[int, ...] | None = None
    formal_charges: tuple[int, ...] | None = None
    added_hydrogens: tuple[bool, ...] | None = None
    pbc: tuple[bool, bool, bool] = (False, False, False)
    cell_angstrom: tuple[_Vector, _Vector, _Vector] | None = None
    charge: int | None = None
    multiplicity: int | None = Field(default=None, ge=1)

    @model_validator(mode="after")
    def check_rows(self) -> Self:
        """Check linked columns on import and when reopening a saved record."""
        if self.source != Path(self.source).name or self.source == "..":
            raise ValueError("source must be a file basename")
        n = len(self.symbols)
        if not n or any(not atomic_numbers.get(s) for s in self.symbols):
            raise ValueError("expected nonempty rows with valid element symbols")
        for column in (
            self.atom_ids,
            self.positions_angstrom,
            self.isotopes,
            self.masses,
            self.origin_groups,
            self.atom_maps,
            self.formal_charges,
            self.added_hydrogens,
        ):
            if column is not None and len(column) != n:
                raise ValueError("expected one entry per atom in every supplied column")
        if len(set(self.atom_ids)) != n or any(not a.strip() for a in self.atom_ids):
            raise ValueError("atom IDs must be nonblank and unique within a frame")
        if any("\x00" in label for label in (*self.atom_ids, *(self.origin_groups or ()))):
            raise ValueError("atom IDs and origin groups cannot contain NUL characters")
        if self.formal_charges is not None and sum(self.formal_charges) != self.charge:
            raise ValueError("formal charges must sum to the reported charge")
        if self.charge is not None and self.multiplicity is not None and not any(self.pbc):
            check_electrons(self.symbols, self.charge, self.multiplicity)
        if self.added_hydrogens and any(
            added and symbol != "H"
            for symbol, added in zip(self.symbols, self.added_hydrogens, strict=True)
        ):
            raise ValueError("only a hydrogen can be marked as an added H")
        if self.atom_maps:
            labels = [x for x in self.atom_maps if x]
            if len(set(labels)) != len(labels) or any(x < 0 for x in labels):
                raise ValueError("atom map numbers must be unique and positive when assigned")
        if self.isotopes and min(self.isotopes) < 0:
            raise ValueError("isotope numbers cannot be negative")
        if self.masses and min(self.masses) <= 0:
            raise ValueError("atomic masses must be positive")
        if any(self.pbc):
            cell = np.asarray(self.cell_angstrom)
            if self.cell_angstrom is None or np.linalg.matrix_rank(cell[list(self.pbc)]) != sum(
                self.pbc
            ):
                raise ValueError("periodic axes require independent cell vectors")
        return self

    def as_atoms(self) -> Atoms:
        """Return independent mutable geometry and metadata arrays in the original order."""
        atoms = Atoms(
            symbols=self.symbols,
            positions=self.positions_angstrom,
            cell=self.cell_angstrom,
            pbc=self.pbc,
            masses=self.masses,
        )
        atoms.new_array("atom_id", np.asarray(self.atom_ids))
        for key, values in (
            ("isotope", self.isotopes),
            ("origin_group", self.origin_groups),
            ("atom_map", self.atom_maps),
            ("formal_charge", self.formal_charges),
            ("added_hydrogen", self.added_hydrogens),
        ):
            if values is not None:
                atoms.new_array(key, np.asarray(values))
        return atoms

    def require_isolated(self, *, charge: int, multiplicity: int) -> None:
        """Refuse unsupported or conflicting inputs before a plain molecular job."""
        if type(charge) is not int or type(multiplicity) is not int:
            raise ValueError("charge and multiplicity must be integers")
        if any(self.pbc):
            raise ValueError("a periodic input cannot be rendered as an isolated molecule")
        if any(self.isotopes or ()) or self.masses is not None:
            raise ValueError("plain job XYZ cannot preserve explicit isotopes or masses")
        if self.charge is not None and charge != self.charge:
            raise ValueError(
                f"requested charge {charge} conflicts with source charge {self.charge}"
            )
        if self.multiplicity is not None and multiplicity != self.multiplicity:
            raise ValueError(f"requested multiplicity conflicts with source {self.multiplicity}")
        check_electrons(self.symbols, charge, multiplicity)
        # Disconnected fragments can be embedded on top of one another. Use
        # the job writer's actual precision, including the signed-zero case.
        rows = io.plain_xyz_text(self.as_atoms()).splitlines()[2:]
        if len({tuple(map(float, row.split()[1:])) for row in rows}) != len(rows):
            raise ValueError("coincident atoms in the rendered XYZ require distinct positions")


def _sources(path: Path) -> tuple[Path, ...]:
    """Follow the seeder's natural order for directories of lowercase .xyz files."""
    if io.dir_there(path):
        files = tuple(io.gather_output_files(path, "*.xyz"))
        if not files:
            raise ValueError(f"no .xyz files in {path}")
        return files
    if path.suffix.lower() not in {".xyz", ".extxyz", ".csv"}:
        raise ValueError(f"expected XYZ, Extended XYZ or SMILES CSV, got {path}")
    return (path,)


def source_digests(path: Path) -> dict[str, str]:
    """Identify original inputs for relocation checks, without parsing or embedding."""
    return {file.name: hashlib.sha256(file.read_bytes()).hexdigest() for file in _sources(path)}


def read_frames(path: Path) -> tuple[Frame, ...]:
    """Import ordered frames without writing to the source directory or run tree.

    The directory rule matches the existing seeder. Blank CSV rows retain their
    ordinal but contribute no structure. Invalid nonblank rows fail this import.
    """
    frames: list[Frame] = []
    for file in _sources(path):
        data = file.read_bytes()
        frames.extend(iter_frames(file.name, data, offset=len(frames)))
    return tuple(frames)


def iter_frames(name: str, data: bytes, *, offset: int = 0) -> Iterator[Frame]:
    """Read the same file bytes in a desktop upload or an on-disk collection."""
    file = Path(name)
    count = 0
    digest = hashlib.sha256(data).hexdigest()
    text = data.decode("utf-8-sig")
    reader = _smiles if file.suffix.lower() == ".csv" else _xyz
    try:
        for index, fields in reader(text):
            symbols = fields["symbols"]
            if "atom_ids" not in fields:
                scope = hashlib.sha256(f"{file.name}:{digest}:{index}".encode()).hexdigest()
                fields["atom_ids"] = tuple(f"{scope}:{i}" for i in range(len(symbols)))
            yield Frame(
                structure_id=str(offset + count),
                source=file.name,
                source_digest=digest,
                source_index=index,
                **fields,
            )
            count += 1
    except (ValueError, csv.Error, OverflowError) as exc:
        raise ValueError(f"{file.name}: {exc}") from exc
    if not count:
        raise ValueError(f"no molecular frames in {file.name}")


def _smiles(text: str) -> Iterator[tuple[int, dict[str, Any]]]:
    """Bind annotations and coordinates to the same embedded molecule before rounding."""
    from rdkit import Chem

    rows = csv.reader(StringIO(text), strict=True)
    header = [name.strip().casefold() for name in next(rows, [])]
    header = ["charge" if name == "net_charge" else name for name in header]
    if header.count("smiles") != 1:
        raise ValueError("expected one smiles column")
    if header.count("charge") > 1 or header.count("multiplicity") > 1:
        raise ValueError("ambiguous CSV charge or multiplicity columns")
    for index, row in enumerate(rows):
        if not row:
            continue
        if len(row) != len(header):
            raise ValueError(f"unexpected CSV column count in row {index}")
        values = dict(zip(header, row, strict=True))
        raw = values["smiles"].strip()
        if not raw:
            continue
        state: dict[str, int] = {}
        for name in ("charge", "multiplicity"):
            value = values.get(name, "").strip()
            if value:
                if not re.fullmatch(r"[+-]?[0-9]+", value):
                    raise ValueError(f"SMILES row {index}: expected integer {name}")
                state[name] = int(value)
        try:
            mol, original_count = io.embed_smiles_molecule(raw, preserve_explicit_h=True)
        except (ValueError, RuntimeError) as exc:
            raise ValueError(f"SMILES row {index}: {exc}") from exc
        charge = Chem.GetFormalCharge(mol)
        if state.get("charge", charge) != charge:
            raise ValueError(f"SMILES row {index}: CSV charge conflicts with graph charge {charge}")
        groups = {
            atom: str(group)
            for group, fragment in enumerate(Chem.GetMolFrags(mol))
            for atom in fragment
        }
        yield (
            index,
            {
                "source_format": "smiles",
                "smiles": raw,
                "symbols": tuple(a.GetSymbol() for a in mol.GetAtoms()),
                "positions_angstrom": tuple(map(tuple, mol.GetConformer().GetPositions().tolist())),
                "charge": charge,
                "multiplicity": state.get("multiplicity"),
                "atom_maps": tuple(a.GetAtomMapNum() for a in mol.GetAtoms()),
                "isotopes": tuple(a.GetIsotope() for a in mol.GetAtoms()),
                "formal_charges": tuple(a.GetFormalCharge() for a in mol.GetAtoms()),
                "added_hydrogens": tuple(a.GetIdx() >= original_count for a in mol.GetAtoms()),
                "origin_groups": tuple(groups[i] for i in range(mol.GetNumAtoms())),
            },
        )


def _xyz(text: str) -> Iterator[tuple[int, dict[str, Any]]]:
    """Read a frame's own header and declared column layout from the same byte snapshot."""
    lines = text.splitlines()
    offset = index = 0
    while offset < len(lines):
        if not lines[offset].strip():
            offset += 1
            continue
        count = int(lines[offset])
        end = offset + count + 2
        if count < 1 or end > len(lines):
            raise ValueError(f"incomplete or empty XYZ frame {index}")
        rows = [
            shlex.split(line) if re.search(r"""(?:^|\s)["']""", line) else line.split()
            for line in lines[offset + 2 : end]
        ]
        yield index, _xyz_fields(lines[offset + 1], rows)
        index += 1
        offset = end


# Lexical IDs keep leading zeroes. ASE's ordinary XYZ reader ignores extra
# tokens, so validate the row width before accepting any indexed property.
_COLUMNS = {
    "atom_id": "atom_ids",
    "atom_ids": "atom_ids",
    "id": "atom_ids",
    "origin_group": "origin_groups",
    "isotope": "isotopes",
    "isotopes": "isotopes",
    "mass": "masses",
    "masses": "masses",
    "atom_map": "atom_maps",
}

_HEADER = re.compile(
    r"(?:^|\s)(units?|charge|net_charge|multiplicity|Lattice|pbc|Properties)\s*=",
    re.IGNORECASE,
)


def _xyz_fields(comment: str, rows: list[list[str]]) -> dict[str, Any]:
    """Decode a narrow Extended XYZ profile with named, scalar metadata columns."""
    from ase.io.extxyz import key_val_str_to_dict

    # ASE keeps only the final value of a repeated declaration, which could
    # hide a conflicting boundary, unit or charge.
    names = _HEADER.findall(comment)
    if len(set(names)) != len(names) or {"unit", "units"} <= set(names):
        raise ValueError("ambiguous XYZ header with repeated declarations")
    header = key_val_str_to_dict(comment)
    for name in names:
        if name not in header or name not in {
            "units",
            "unit",
            "charge",
            "net_charge",
            "multiplicity",
            "Lattice",
            "pbc",
            "Properties",
        }:
            raise ValueError(f"unrecognized XYZ header declaration {name}")
    units = header.get("units", header.get("unit", "angstrom"))
    if str(units).casefold() not in {"angstrom", "angstroms", "å"}:
        raise ValueError(f"unsupported XYZ units {units!r}, expected angstrom")
    columns = str(header.get("Properties", "species:S:1:pos:R:3")).split(":")
    if len(columns) % 3:
        raise ValueError("invalid Extended XYZ Properties declaration")
    offsets: dict[str, int] = {}
    width = 0
    for name, kind, size in zip(columns[::3], columns[1::3], columns[2::3], strict=True):
        key = _COLUMNS.get(name, name)
        if key in offsets:
            raise ValueError(f"duplicate or ambiguous XYZ column {name}")
        if key == "species":
            valid = (kind, size) == ("S", "1")
        elif key == "pos":
            valid = (kind, size) == ("R", "3")
        else:
            kinds = {"atom_ids": "SI", "origin_groups": "SI", "masses": "R"}
            valid = name in _COLUMNS and kind in tuple(kinds.get(key, "I")) and size == "1"
        if not valid:
            raise ValueError(f"unsupported Extended XYZ property {name}:{kind}:{size}")
        offsets[key] = width
        width += int(size)
    if not {"species", "pos"} <= offsets.keys() or any(len(row) != width for row in rows):
        raise ValueError("XYZ requires species, positions and exactly the declared columns")
    start = offsets["pos"]
    fields: dict[str, Any] = {
        "source_format": "extxyz" if "Properties" in header else "xyz",
        "symbols": tuple(row[offsets["species"]].capitalize() for row in rows),
        "positions_angstrom": tuple(tuple(map(float, row[start : start + 3])) for row in rows),
        "comment": comment,
    }
    for key, offset in offsets.items():
        if key in {"species", "pos"}:
            continue
        convert = {"isotopes": int, "atom_maps": int, "masses": float}.get(key, str)
        fields[key] = tuple(convert(row[offset]) for row in rows)
    fields["authored_atom_ids"] = "atom_ids" in fields
    for name, key in (
        ("charge", "charge"),
        ("net_charge", "charge"),
        ("multiplicity", "multiplicity"),
    ):
        if name in header:
            value = header[name]
            if key in fields or type(value) is bool or not isinstance(value, (int, np.integer)):
                raise ValueError(f"ambiguous or invalid {key} in XYZ header")
            fields[key] = int(value)
    # ASE transposes the Extended XYZ lattice. Frame stores one lattice vector per row.
    lattice = header.get("Lattice")
    if lattice is not None:
        fields["cell_angstrom"] = tuple(map(tuple, lattice.T.tolist()))
    pbc = header.get("pbc", lattice is not None)
    fields["pbc"] = (pbc,) * 3 if isinstance(pbc, bool) else tuple(np.atleast_1d(pbc).tolist())
    return fields
