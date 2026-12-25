"""Validate GOAT's native evidence independently of a later filter or row assignment."""

from __future__ import annotations

import hashlib
from dataclasses import dataclass, replace
from pathlib import Path

import numpy as np
import pytest
from ase import Atoms
from replay import extract_case, recording

from chemrefine import cache, io
from chemrefine.engines.api import ParsedResult
from chemrefine.engines.orca.input import render_input
from chemrefine.engines.orca.output.ensembles import parse_goat_ensemble
from chemrefine.engines.orca.output.goat import verify_goat
from chemrefine.ids import require_template


@dataclass(frozen=True)
class _Job:
    output: Path
    submitted: Atoms
    rendered: str
    text: str
    charge: int = 0
    multiplicity: int = 1

    @property
    def sidecar(self) -> Path:
        return self.output.with_suffix(".finalensemble.xyz")

    def read(self) -> tuple[tuple[ParsedResult, ...], str]:
        native = verify_goat(
            rendered=self.rendered,
            text=self.text,
            out_path=self.output,
            submitted=self.submitted,
            charge=self.charge,
            multiplicity=self.multiplicity,
        )
        return native.frames, native.sidecar_sha256


@pytest.fixture
def job(tmp_path: Path) -> _Job:
    case = extract_case(recording("conformers"), tmp_path / "moved")
    output = case.captured / "step1_goat" / "0" / "step1_0.out"
    template = require_template(case.root / "templates" / "step1.inp", label="ORCA")
    rendered = render_input(
        template=template,
        xyz_path=output.parent / "step1_0_inp.xyz",
        charge=0,
        multiplicity=1,
        max_pal=1,
    )
    (seed,) = io.read_xyz_frames(case.root / "formic_acid.xyz")
    return _Job(output, seed, rendered, output.read_text(encoding="utf-8"))


def test_real_goat_keeps_every_conformer_and_the_original_unrounded_labels(job):
    assert "Reached the maximum number of global iterations (1)!" in job.text
    frames, digest = job.read()
    assert digest == hashlib.sha256(job.sidecar.read_bytes()).hexdigest()
    recorded = cache.load(job.output.parent.parent)
    assert recorded is not None
    assert len(frames) == 2
    for frame, expected in zip(frames, recorded.results.structures, strict=True):
        assert frame.symbols == tuple(expected.atoms.get_chemical_symbols())
        assert frame.energy_hartree == expected.energy_hartree
        np.testing.assert_array_equal(frame.positions, expected.atoms.positions)
        assert not frame.positions.flags.writeable
        assert frame.terminated_normally is True and frame.converged is None
        assert frame.forces_ev_per_a is None
    # Relocation and a permutation of the *submitted* molecule leave this proof valid.
    assert replace(job, submitted=job.submitted[[3, 1, 4, 2, 0]]).read()[1] == digest


def test_jump_inside_initial_optimization_cannot_be_hidden_by_the_final_ensemble(job):
    text = job.text.replace("0.011705    0.007324", "0.511705    0.007324", 1)
    with pytest.raises(ValueError, match="motion"):
        replace(job, text=text).read()


def test_goat_checks_actual_input_and_excludes_non_goat_jobs(job):
    altered = job.submitted.copy()
    altered.positions[0, 0] += 1e-6
    with pytest.raises(ValueError, match="moved"):
        replace(job, submitted=altered).read()
    for changed in (
        replace(job, charge=1),
        replace(job, multiplicity=3),
        replace(job, rendered=job.rendered.replace("MAXEN 10", "MAXEN 11")),
        replace(job, text=job.text.partition("****END OF INPUT****")[2]),
    ):
        with pytest.raises(ValueError, match="input echo"):
            changed.read()
    with pytest.raises(ValueError, match="explicit GOAT"):
        replace(
            job,
            text=job.text.replace("! GOAT XTB", "! SP XTB"),
            rendered=job.rendered.replace("! GOAT XTB", "! SP XTB"),
        ).read()


@pytest.mark.parametrize(
    ("before", "after", "message"),
    [
        ("Program Version 6.1.1", "Program Version 6.1.0", "6.1.1"),
        ("NAME = step1_0.inp", "NAME = another.inp", "job"),
        (
            "The coordinates will be read from file: /",
            "The coordinates will be read from file: /other/",
            "geometry",
        ),
        ("THE OPTIMIZATION HAS CONVERGED", "NOT CONVERGED", "completion"),
        ("****ORCA TERMINATED NORMALLY****", "error", "completion"),
        ("****ORCA TERMINATED NORMALLY****", "****ORCA TERMINATED NORMALLY****?", "completion"),
        (
            "****ORCA TERMINATED NORMALLY****",
            "SCF NOT CONVERGED\n****ORCA TERMINATED NORMALLY****",
            "completion",
        ),
        ("TOTAL RUN TIME:", "ORCA finished by error termination", "completion"),
        (
            "# Final ensemble info #",
            "# Final ensemble info #\n# Final ensemble info #",
            "completion",
        ),
        ("... default", "... REACT", "single fragment"),
        (
            "Number of fragments                        ... 1",
            "Number of fragments ... 2",
            "single fragment",
        ),
        (
            "Number of atoms                            ... 5",
            "Number of atoms ... 4",
            "single fragment",
        ),
        (
            "GEOMETRY OPTIMIZATION CYCLE   2",
            "GEOMETRY OPTIMIZATION CYCLE   3",
            "initial optimization",
        ),
        ("AFTER    8 CYCLES", "AFTER    7 CYCLES", "initial optimization"),
        ("  H    -0.615100", "  Li    -0.615100", "inventory"),
        ("-c 0 -u 0", "-c 0 -u 2", "xTB model"),
        ("Hamiltonian                  GFN2-xTB", "Hamiltonian GFN1-xTB", "xTB model"),
        ("net charge                          0", "net charge -1", "xTB model"),
        ("unpaired electrons                  0", "unpaired electrons 2", "xTB model"),
        ("convergence criteria satisfied after 12", "failed after 12", "xTB convergence"),
        ("GOAT Global Iter 1", "GOAT Global Iter 2", "global iteration"),
        ("global iterations (1)!", "global iterations (2)!", "global iteration"),
        ("# Final ensemble info #", "# Missing #", "completion"),
        ("Conformer     Energy", "Conformer     Score", "conformer table"),
        ("(kcal/mol)\n\t\t---", "(Eh)\n\t\t---", "units"),
        ("1     7.091", "0     7.091", "table row"),
        ("1     7.091", "1     7.092", "relative energies"),
        ("Conformers below 3 kcal/mol: 1", "Conformers below 3 kcal/mol: 2", "count disagree"),
        (
            "Lowest energy conformer    : -11.283007",
            "Lowest energy conformer : -11.283008",
            "minimum",
        ),
        ("Writing final ensemble to step1_0.", "Writing final ensemble to other.", "filename"),
    ],
)
def test_reject_contradictory_native_evidence(job, before, after, message):
    assert before in job.text
    with pytest.raises(ValueError, match=message):
        replace(job, text=job.text.replace(before, after, 1)).read()


@pytest.mark.parametrize(
    ("index", "new", "message"),
    [
        (7, "4", "frame 1"),
        (8, "-11.2717072264 converged=false", "frame 1"),
        (8, "-11.2717072264", "frame 1"),
        (8, "nan converged=true", "frame 1"),
        (8, "-11.2707072264 converged=true", "relative energies"),
        (9, "Na 1 2 3", "inventory"),
        (10, "O nan 2 3", "Non-finite"),
        (11, "X 1 2 3", "coordinate row"),
        (12, "H 0 0", "coordinate row"),
        (13, "H 1 2 3 extra", "coordinate row"),
    ],
)
def test_reject_damage_even_on_the_frame_removed_by_boltzmann(job, index, new, message):
    lines = job.sidecar.read_text().splitlines()
    lines[index] = new
    job.sidecar.write_text("\n".join(lines) + "\n")
    with pytest.raises(ValueError, match=message):
        job.read()


def test_goat_preserves_native_reordering_without_claiming_ancestry(job):
    frames, digest = job.read()
    lines = job.sidecar.read_text().splitlines()
    lines[9], lines[13] = lines[13], lines[9]
    job.sidecar.write_text("\n".join(lines) + "\n")
    moved, other = job.read()
    assert other != digest
    assert moved[1].symbols == ("H", "O", "O", "H", "C")
    np.testing.assert_array_equal(moved[1].positions, frames[1].positions[[4, 1, 2, 3, 0]])


def test_sidecar_missing_competing_truncated_or_containing_extra_data(job):
    original = job.sidecar.read_bytes()
    extra = job.sidecar.with_name("other.finalensemble.xyz")
    extra.write_bytes(original)
    with pytest.raises(ValueError, match="competing"):
        job.read()
    job.sidecar.unlink()
    with pytest.raises(ValueError, match="Missing"):
        job.read()
    extra.unlink()
    for data in (b"", original + original, original + b"5\n", original.rsplit(b"\n", 2)[0]):
        job.sidecar.write_bytes(data)
        with pytest.raises(ValueError, match="Incomplete"):
            job.read()


def test_another_ensemble_for_the_same_job_is_a_conflict(job):
    job.output.with_suffix(".solvator.solventbuild.xyz").write_bytes(job.sidecar.read_bytes())
    with pytest.raises(ValueError, match="competing"):
        job.read()


def test_single_conformer_requires_one_corresponding_summary_entry(job):
    lines = job.sidecar.read_bytes().splitlines(keepends=True)
    job.sidecar.write_bytes(b"".join(lines[:7]))
    assert len(parse_goat_ensemble(job.sidecar)) == 1
    with pytest.raises(ValueError, match="Incomplete"):
        job.read()
    line = next(s for s in job.text.splitlines() if "1     7.091" in s)
    frames, _ = replace(job, text=job.text.replace(line, "")).read()
    assert len(frames) == 1 and frames[0].energy_hartree == -11.2830074916


def test_duplicate_coordinates_do_not_prove_distinct_sites(job):
    lines = job.sidecar.read_text().splitlines()
    lines[13] = lines[12]
    job.sidecar.write_text("\n".join(lines) + "\n")
    with pytest.raises(ValueError, match="Coincident"):
        job.read()
