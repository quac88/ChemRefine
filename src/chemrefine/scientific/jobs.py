"""Verify submitted jobs and any archived optimization segments before using results."""

from __future__ import annotations

import hashlib
from dataclasses import dataclass, replace
from pathlib import Path

import numpy as np

from chemrefine import ids, io
from chemrefine.engines.api import ParsedResult, ScientificRoute, StructureArtifacts
from chemrefine.state import StepContext, Structure


def digest(data: bytes) -> str:
    """Identify file contents independently of the location of the run tree."""
    return hashlib.sha256(data).hexdigest()


def _retry_seed(
    route: ScientificRoute,
    paths: tuple[Path, Path, Path],
    seed: Structure,
    comment: str,
    expected_input: str,
    *,
    include_current: bool = False,
    sealed: Path | None = None,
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
            if folder == sealed or (folder != xyz.parent and not io.file_there(folder / out.name)):
                # Preparation interrupted before there was an evaluation.
                # The next XYZ must still match the last proven geometry.
                continue
            submitted = (folder / xyz.name).read_bytes()
            rendered = (folder / inp.name).read_bytes()
            if (
                submitted != io.plain_xyz_text(seed.atoms, comment=comment).encode()
                or digest(rendered) != expected_input
            ):
                raise ValueError(f"Changed optimization restart input in {folder.name}")
            native = (folder / out.name).read_bytes()
            atoms, order = route.restart(rendered.decode(), native.decode(), seed.atoms)
            if sorted(order) != list(range(len(rows))) or not np.array_equal(
                seed.atoms.numbers[list(order)], atoms.numbers
            ):
                raise ValueError("Incomplete atom correspondence at optimization restart")
            rows = tuple(rows[i] for i in order)
            seed = Structure(id=seed.id, atoms=atoms, parent_id=seed.parent_id)
            evidence += digest(native)
    return seed, rows, evidence


@dataclass(frozen=True)
class Submission:
    """Exact submitted geometry and native result, with rows traced through retries."""

    seed: Structure
    rows: tuple[int, ...]
    attempts: str
    xyz_sha256: str
    rendered: str
    native: str
    output_sha256: str


@dataclass(frozen=True)
class Job:
    """One expected job at its canonical path or in a displacement directory."""

    ctx: StepContext
    engine: StructureArtifacts
    route: ScientificRoute
    seed: Structure
    expected_input: str

    @property
    def paths(self) -> tuple[Path, Path, Path]:
        """The input XYZ, rendered input and primary output in that order."""
        xyz = ids.input_geometry_path(self.ctx.step_dir, self.ctx.step_cfg.step, self.seed.id)
        return xyz, *self.engine.artifact_paths(self.ctx, self.seed.id)

    @property
    def comment(self) -> str:
        """The geometry writer labels a submitted XYZ by step and structure."""
        return f"step {self.ctx.step_cfg.step} {self.seed.id} input"

    def read(self, sealed: Path | None = None) -> Submission:
        """Validate retries and the last submission, including a sealed round one."""
        paths = self.paths
        seed, rows, attempts = _retry_seed(
            self.route, paths, self.seed, self.comment, self.expected_input, sealed=sealed
        )
        xyz, rendered, native = (
            (sealed / path.name if sealed else path).read_bytes() for path in paths
        )
        if xyz != io.plain_xyz_text(seed.atoms, comment=self.comment).encode():
            raise ValueError(f"Submitted geometry changed for structure {seed.id}")
        if digest(rendered) != self.expected_input:
            raise ValueError(f"Rendered job input changed for structure {seed.id}")
        return Submission(
            seed, rows, attempts, digest(xyz), rendered.decode(), native.decode(), digest(native)
        )

    def retry(self, best: Structure) -> Structure:
        """Trace an exhausted job before moving its files or preparing another attempt."""
        last, rows, _ = _retry_seed(
            self.route,
            self.paths,
            self.seed,
            self.comment,
            self.expected_input,
            include_current=True,
        )
        if not np.array_equal(last.atoms.positions, best.atoms.positions) or not np.array_equal(
            last.atoms.numbers, best.atoms.numbers
        ):
            raise ValueError(f"Cannot verify the retry geometry for {best.id}")
        atoms = self.seed.atoms[list(rows)]
        atoms.positions[:] = last.atoms.positions
        return replace(best, atoms=atoms)


def annotate_result(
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


def check_result(actual: Structure | None, expected: Structure, *, modes: bool = False) -> None:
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
        raise ValueError(f"Cached or transient result {expected.id} disagrees with native evidence")
