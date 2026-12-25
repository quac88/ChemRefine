"""Identity transfer for independent guest poses and cumulative solvent additions."""

from __future__ import annotations

import hashlib
import json
import re
from collections import Counter
from dataclasses import dataclass
from typing import Literal

import numpy as np
from ase import Atoms
from pydantic import BaseModel, ConfigDict

from chemrefine import io
from chemrefine.correspondence import retained_rows, retained_water_rows
from chemrefine.engines.api import AssemblyRoute, NativeAssembly
from chemrefine.scientific.inputs import Frame, check_electrons, read_frames
from chemrefine.state import Structure


class Addition(BaseModel):
    """One new fragment occurrence, including its first observed rows and native evidence.

    Atom IDs belong to the placed copy. Any labels supplied on the template describe
    the source file, not a proven mapping of interchangeable atoms after placement.
    """

    model_config = ConfigDict(frozen=True, extra="forbid", strict=True)

    instance_id: str
    role: Literal["guest", "solvent"]
    step: int
    input_id: str
    ordinal: int
    source: str
    source_digest: str | None
    template_atom_ids: tuple[str, ...] | None
    template_symbols: tuple[str, ...]
    sidecar_sha256: str
    symbols: tuple[str, ...]
    atom_ids: tuple[str, ...]


class Inventory(BaseModel):
    """Root seed, current structure lineage and retained additions in placement order."""

    model_config = ConfigDict(frozen=True, extra="forbid", strict=True)

    root_id: str
    parent_id: str | None
    symbols: tuple[str, ...]
    additions: tuple[Addition, ...]

    def as_atoms(
        self,
        root: Frame,
        source_rows: tuple[int | None, ...],
        atom_ids: tuple[str, ...],
    ) -> Atoms:
        """Build independent arrays without truncating new IDs to the seed's string width."""
        atoms = Atoms(self.symbols, cell=root.cell_angstrom, pbc=root.pbc)
        atoms.new_array("atom_id", np.asarray(atom_ids))
        groups = {atom: a.instance_id for a in self.additions for atom in a.atom_ids}
        original = root.origin_groups or (f"seed:{root.structure_id}",) * len(root.symbols)
        atoms.new_array(
            "origin_group",
            np.asarray(
                [
                    groups[label] if row is None else original[row]
                    for row, label in zip(source_rows, atom_ids, strict=True)
                ]
            ),
        )
        # These are source annotations. An inserted atom has no source-frame
        # formal charge or hydrogen-generation flag. Keep that absence explicit.
        for name, column, missing in (
            ("atom_map", root.atom_maps, 0),
            ("isotope", root.isotopes, 0),
            ("source_formal_charge", root.formal_charges, None),
            ("added_hydrogen", root.added_hydrogens, None),
        ):
            if column is not None:
                atoms.new_array(
                    name, np.asarray([missing if i is None else column[i] for i in source_rows])
                )
        return atoms


@dataclass(frozen=True)
class Fragment:
    """Validated external template, if any, and the state of the resulting assembly."""

    template: Frame | None
    charge: int
    multiplicity: int
    guest_multiplicity: int | None = None


def prepare_fragment(route: AssemblyRoute, charge: int, multiplicity: int) -> Fragment:
    """Validate a single template occurrence or a built-in neutral solvent before dispatch."""
    path = route.template_path
    if path is None:
        return Fragment(None, charge, multiplicity)
    if path.suffix.lower() not in {".xyz", ".extxyz"} or not io.file_there(path):
        raise ValueError(f"Expected an existing {route.role} XYZ file: {path}")
    frames = read_frames(path)
    if len(frames) != 1:
        raise ValueError(f"Expected one {route.role} structure in {path}")
    frame = frames[0]
    # Unlike the host, a referenced fragment goes straight to the native reader.
    # Extended fields are safe only after the four ordinary XYZ columns.
    if frame.source_format == "extxyz":
        from ase.io.extxyz import key_val_str_to_dict

        fields = str(key_val_str_to_dict(frame.comment)["Properties"]).split(":")
        if fields[:6] != ["species", "S", "1", "pos", "R", "3"]:
            raise ValueError("External fragments require the symbol and XYZ coordinates first")
    state = re.fullmatch(r"\s*([+-]?\d+)\s+(\d+)\s*", frame.comment)
    q = route.charge if route.charge is not None else 0
    mult = route.multiplicity if route.multiplicity is not None else 1
    if state:
        q, mult = int(state[1]), int(state[2])
        if route.charge not in (None, q) or route.multiplicity not in (None, mult):
            raise ValueError("Conflicting fragment state in template and XYZ comment")
    frame.require_isolated(charge=q, multiplicity=mult)
    if route.role == "solvent" and (q != 0 or mult != 1):
        raise ValueError("Explicit solvent requires a neutral singlet solvent molecule")
    if mult != 1 and multiplicity != 1:
        raise ValueError("The combined spin of two open-shell fragments is ambiguous")
    return Fragment(frame, charge + q, max(multiplicity, mult), mult)


@dataclass(frozen=True)
class Placement:
    """An evaluated assembly in native row order with the original seed projection."""

    atom_ids: tuple[str, ...]
    source_rows: tuple[int | None, ...]
    inventory: Inventory


def _check_inventory(
    route: AssemblyRoute, fragment: Fragment, native: NativeAssembly
) -> tuple[str, ...]:
    """Return the expected inventory of each increment after checking request and evidence."""
    if (native.charge, native.multiplicity) != (fragment.charge, fragment.multiplicity):
        raise ValueError("The reported assembly charge or multiplicity disagrees with the request")
    if route.count != native.count:
        raise ValueError("Unexpected number of guest or solvent molecules")
    if route.role == "guest":
        if fragment.template is None or native.guest_multiplicity != fragment.guest_multiplicity:
            raise ValueError("Missing guest template or inconsistent guest spin")
        return fragment.template.symbols
    check_electrons(native.addition, 0, 1)
    if fragment.template and Counter(native.addition) != Counter(fragment.template.symbols):
        raise ValueError("The printed solvent composition differs from the template")
    return native.addition


def place(
    *,
    route: AssemblyRoute,
    fragment: Fragment,
    native: NativeAssembly,
    step: int,
    seed: Structure,
    root: Frame,
    inherited: Placement,
    scope: str,
    parent_id: str | None,
) -> tuple[Placement, ...]:
    """Track every pose or cumulative insertion, including those later filtered out.

    For an independent pose, start again from the host. For a growing cluster, reorder
    the previous geometry into solute-first order by its proven correspondence so
    only the original solute stays fixed. Newly arriving sites receive IDs once.
    """
    expected = Counter(_check_inventory(route, fragment, native))
    template = fragment.template
    source = template.source if template else str(native.solvent)
    results: list[Placement] = []
    prior_atoms = seed.atoms
    prior_ids, prior_rows = inherited.atom_ids, inherited.source_rows
    additions = inherited.inventory.additions
    cumulative = route.role == "solvent"
    for ordinal, value in zip(native.ordinals, native.frames, strict=True):
        atoms = Atoms(value.symbols, positions=value.positions)
        if cumulative and len(prior_atoms) > len(seed.atoms) and expected == {"O": 1, "H": 2}:
            mapping = retained_water_rows(prior_atoms, atoms, fixed=len(seed.atoms))
        else:
            mapping = retained_rows(prior_atoms, atoms, fixed=len(seed.atoms) if cumulative else 0)
        new = tuple(i for i, row in enumerate(mapping) if row is None)
        symbols = tuple(value.symbols[i] for i in new)
        if not new or Counter(symbols) != expected:
            raise ValueError(f"Unexpected {route.role} inventory at step {step}, stage {ordinal}")
        # Stable within a run, independent of energy rank and output directory.
        key = (
            scope,
            step,
            seed.id,
            route.role,
            ordinal,
            native.sidecar_sha256,
            template.source_digest if template else source,
        )
        instance = hashlib.sha256(json.dumps(key).encode()).hexdigest()
        new_ids = tuple(f"{route.role}:{instance}:{i}" for i in range(len(new)))
        if set(new_ids).intersection(prior_ids):
            raise ValueError("An inserted atom ID would collide with an existing label")
        addition = Addition(
            instance_id=instance,
            role=route.role,
            step=step,
            input_id=seed.id,
            ordinal=ordinal,
            source=source,
            source_digest=template.source_digest if template else None,
            template_symbols=template.symbols if template else native.addition,
            template_atom_ids=template.atom_ids
            if template and template.authored_atom_ids
            else None,
            sidecar_sha256=native.sidecar_sha256,
            symbols=symbols,
            atom_ids=new_ids,
        )
        # The native rows may interleave additions with existing atoms.
        incoming = iter(new_ids)
        current_ids = tuple(next(incoming) if i is None else prior_ids[i] for i in mapping)
        current_rows = tuple(None if i is None else prior_rows[i] for i in mapping)
        inventory = Inventory(
            root_id=root.structure_id,
            parent_id=parent_id,
            symbols=value.symbols,
            additions=(*additions, addition),
        )
        results.append(Placement(current_ids, current_rows, inventory))
        if cumulative:
            kept = sorted((j, i) for i, j in enumerate(mapping) if j is not None)
            prior_atoms = atoms[[i for _, i in kept] + list(new)]
            prior_ids += new_ids
            prior_rows += (None,) * len(new_ids)
            additions = inventory.additions
    return tuple(results)
