"""ORCA assembly identity evidence against archived DOCKER and SOLVATOR jobs."""

from __future__ import annotations

import hashlib
from dataclasses import dataclass, replace
from pathlib import Path

import numpy as np
import pytest
from replay import ReplayCase, extract_case, recording

from chemrefine import cache
from chemrefine.engines.api import NativeAssembly
from chemrefine.engines.orca.input import render_input
from chemrefine.engines.orca.output.assembly import verify_assembly
from chemrefine.ids import require_template


@dataclass(frozen=True)
class _Job:
    kind: str
    output: Path
    sidecar: Path
    rendered: str
    text: str
    charge: int

    def read(self) -> NativeAssembly:
        return verify_assembly(
            kind=self.kind,
            rendered=self.rendered,
            text=self.text,
            out_path=self.output,
            charge=self.charge,
            multiplicity=1,
        )

    def changed(self, before: str, after: str) -> _Job:
        assert before in self.text
        return replace(
            self,
            text=self.text.replace(before, after),
            rendered=self.rendered.replace(before, after),
        )


def _job(case: ReplayCase, kind: str, identifier: str) -> _Job:
    """Render from the moved input tree, retaining the archived output and filenames."""
    step, name, charge = (1, "dock", 0) if kind == "docker" else (2, "solvate", -1)
    base = f"step{step}_{identifier}"
    folder = case.captured / f"step{step}_{name}" / identifier
    output = folder / f"{base}.out"
    (sidecar,) = folder.glob("*.xyz")
    template = require_template(case.root / "templates" / f"step{step}.inp", label="ORCA")
    rendered = render_input(
        xyz_path=folder / f"{base}_inp.xyz", template=template, charge=charge, multiplicity=1
    )
    return _Job(kind, output, sidecar, rendered, output.read_text(encoding="utf-8"), charge)


@pytest.fixture
def case(tmp_path):
    return extract_case(recording("host_guest"), tmp_path / "case")


@pytest.fixture
def dock(case):
    return _job(case, "docker", "0")


@pytest.fixture
def water(case):
    return _job(case, "solvator", "0-0")


@pytest.mark.parametrize(
    ("kind", "identifier", "offset"),
    [("docker", "0", 0), ("solvator", "0-0", 0), ("solvator", "0-1", 2)],
)
def test_all_unfiltered_frames_match_the_independent_archived_cache(case, kind, identifier, offset):
    job = _job(case, kind, identifier)
    result = job.read()
    archived = cache.load(job.output.parent.parent)
    assert archived is not None
    assert result.sidecar_sha256 == hashlib.sha256(job.sidecar.read_bytes()).hexdigest()
    assert (result.charge, result.multiplicity) == (-1, 1)
    assert len(result.frames) == 2
    for frame, expected in zip(
        result.frames, archived.results.structures[offset : offset + 2], strict=True
    ):
        assert frame.symbols == tuple(expected.atoms.get_chemical_symbols())
        np.testing.assert_array_equal(frame.positions, expected.atoms.positions)
        assert frame.energy_hartree == expected.energy_hartree
        assert frame.terminated_normally is True and frame.converged is None
        assert frame.forces_ev_per_a is None and not frame.positions.flags.writeable
    if kind == "docker":
        # The optimized file is pose 2 then 1. The log prints pose 1 then 2.
        assert result.ordinals == (2, 1)
        assert result.guest_multiplicity == 1 and result.solvent is None
        assert result.count == 1 and result.addition == ()
    else:
        assert result.ordinals == (1, 2)
        assert result.guest_multiplicity is None and result.solvent == "WATER"
        assert result.count == 2 and result.addition == ("O", "H", "H")


def test_assembly_requires_the_correct_job_and_echo(dock):
    for job in (
        replace(dock, kind="other"),
        replace(dock, kind="solvator"),
        replace(dock, charge=-1),
        replace(dock, text=dock.text.partition("****END OF INPUT****")[2]),
        replace(dock, rendered=dock.rendered.replace("cl.xyz", "br.xyz")),
        replace(dock, text=dock.text.replace("/templates/cl.xyz", "/stale/cl.xyz")),
        replace(dock, rendered=dock.rendered.replace("QUICK", "NORMAL")),
        replace(dock, text=dock.text + dock.text),
    ):
        with pytest.raises(ValueError):
            job.read()


def test_guest_charge_may_be_reported_from_the_guest_file(dock):
    from_comment = dock.changed("GuestCharge -1", "# GuestCharge 0")
    result = from_comment.read()
    assert result.charge == -1 and result.guest_multiplicity == 1


@pytest.mark.parametrize(
    ("old", "new", "reason"),
    [
        ("Program Version 6.1.1", "Program Version 6.0.1", "6.1.1"),
        ("NAME = step1_0.inp", "NAME = different.inp", "job names"),
        ("****ORCA-DOCKER TERMINATED NORMALLY****", "", "completion"),
        ("****ORCA TERMINATED NORMALLY****", "", "completion"),
        (
            "Reading guests from file             /",
            "Reading guests from file             /moved/",
            "file disagrees",
        ),
        (
            "Docking approach                     independent",
            "Docking approach  cumulative",
            "independent",
        ),
        (
            "Number of structures read from file  1",
            "Number of structures read from file  2",
            "one guest",
        ),
        (
            "Guest structure                      .... structure number 1",
            "Guest structure .... structure number 1\nGuest structure .... structure number 2",
            "guest structure",
        ),
        ("step1_0.docker.struc1.all.optimized.xyz", "wrong.xyz", "filename"),
        ("GuestCharge -1", "GuestCharge 0", "guest or final"),
        ("GuestCharge -1", "GuestCharge -1 GuestMult 3", "guest or final"),
        (
            "Final charge and multiplicity        .... (-1 , 1)",
            "Final charge and multiplicity .... (0 , 1)",
            "guest or final",
        ),
        ("(Eh)               (kcal/mol)      (min)", "(eV)   (kcal/mol) (min)", "units"),
        ("1       -9.875308", "2       -9.875308", "table row"),
        (
            "Time for   2 geometry optimizations:",
            "Time for   3 geometry optimizations:",
            "Incomplete",
        ),
        ("1       -9.875308", "1       1000.000000", "failed"),
    ],
)
def test_reject_contradictory_docking_logs(dock, old, new, reason):
    with pytest.raises(ValueError, match=reason):
        dock.changed(old, new).read()


@pytest.mark.parametrize(
    ("old", "new", "reason"),
    [
        (
            "Solvent chosen:                                WATER",
            "Solvent chosen: ETHANOL",
            "solvent disagrees",
        ),
        (
            "Solvent                        WATER",
            "Solvent                        ACETONE",
            "continuum",
        ),
        (".... docking", ".... stochastic", "placement scores"),
        ("step2_0-0.solvator.xyz", "stale.solvator.xyz", "final filename"),
        ("nsolv 2", "nsolv 3", "insertion sequence"),
        (".... 2 molecules", ".... 3 molecules", "insertion sequence"),
        (".... 3 atoms", ".... 2 atoms", "atom count"),
        (
            "net charge                         -1",
            "net charge                          0",
            "final state",
        ),
        (
            "unpaired electrons                  0",
            "unpaired electrons                  2",
            "final state",
        ),
        ("1    8 O      1, 5, 8", "1    7 O      1, 5, 8", "element table"),
        ("1, 5, 8", "1, 5, 11", "atom range"),
        ("1, 5, 8", "1, 5, 8-", "atom range"),
        ("1, 5, 8", "1, 5, 5", "Duplicate"),
        ("1, 5, 8", "1, 5", "inventory"),
        ("criteria satisfied", "criteria failed", "convergence"),
        ("1    -15.074949", "1    -15.074948", "frame energy"),
        ("FINAL SINGLE POINT ENERGY", "INCOMPLETE", "terminal xTB"),
        (
            "FINAL SINGLE POINT ENERGY       -20.162269338040",
            "FINAL SINGLE POINT ENERGY    " + "9" * 400 + ".0",
            "Invalid xTB single point",
        ),
    ],
)
def test_reject_unsupported_or_incomplete_solvation_evidence(water, old, new, reason):
    with pytest.raises(ValueError, match=reason):
        water.changed(old, new).read()


def test_custom_solvent_file_is_distinct_from_the_continuum(water):
    """Only the whole project, including the referenced solvent file, may move."""
    from chemrefine.engines.orca.output.identity import input_echo

    echo = input_echo(water.text)
    assert echo
    original = Path(echo.rstrip().split()[-1]).parents[3] / "templates/water.xyz"
    relocated = water.output.parents[3] / "templates/water.xyz"
    job = water.changed("nsolv 2", f'nsolv 2 solventfile "{original}"')
    job = replace(job, rendered=job.rendered.replace(str(original), str(relocated)))
    with pytest.raises(ValueError, match="assembly file"):
        job.read()
    job = job.changed(
        "Solvent chosen:                                WATER",
        f"Solvent structure read from file:              {original}",
    )
    moved = job
    with pytest.raises(ValueError, match="input echo"):
        replace(job, rendered=job.rendered.replace("templates/water.xyz", "other/water.xyz")).read()
    assert moved.read().solvent == "water.xyz"
    without_continuum = moved.changed(" ALPB(WATER)", "")
    assert without_continuum.read().solvent == "water.xyz"
    with pytest.raises(ValueError, match="Ambiguous"):
        moved.changed("Solvent radius:", "Solvent chosen: WATER\nSolvent radius:").read()


def test_a_single_water_has_one_iteration_and_one_frame(water):
    job = water.changed("nsolv 2", "nsolv 1").changed(".... 2 molecules", ".... 1 molecules")
    job = job.changed("         2    -20.162164    -1.376426      1.634188      0.07", "")
    job = job.changed("1, 5, 8", "1, 5").changed("2, 3, 6, 7, 9, 10", "2-3, 6-7")
    job.sidecar.write_text(job.sidecar.read_text().partition("\n10\n")[0] + "\n")
    assembly = job.read()
    assert assembly.count == 1 and assembly.ordinals == (1,)
    assert assembly.frames[0].energy_hartree == -15.074949


@pytest.mark.parametrize(
    ("before", "after", "reason"),
    [
        ("1 Eopt=", "2 Eopt=", "pose label"),
        ("2 Eopt=", "3 Eopt=", "pose label"),
        ("2 Eopt=", "bad Eopt=", "pose label"),
        ("-9.8753122440", "-9.8753152440", "disagrees"),
        ("-9.8753122440", "1000.0000000000", "failed"),
        ("-12.320465", "0.000000", "disagrees"),
        ("O  -0.17782894076343053191", "O  nan", "Non-finite"),
        ("O  -0.17782894076343053191", "Xx  0", "coordinate row"),
        ("Cl 1.43470859136447770332", "F 0", "inventory"),
        ("4\n2 Eopt", "6\n2 Eopt", "coordinate row"),
    ],
)
def test_reject_untrusted_docking_frames(dock, before, after, reason):
    raw = dock.sidecar.read_text()
    assert before in raw
    dock.sidecar.write_text(raw.replace(before, after, 1))
    with pytest.raises(ValueError, match=reason):
        dock.read()


def test_invalid_first_solvent_frame_without_any_solute(water):
    lines = water.sidecar.read_text().splitlines()
    water.sidecar.write_text("\n".join(["3", lines[1], *lines[6:]]))
    with pytest.raises(ValueError, match="no solute"):
        water.read()


def test_no_partial_or_additional_frames_may_be_silently_skipped(dock):
    raw = dock.sidecar.read_text()
    for broken in ("", raw.split("\n4\n")[0], raw[: raw.rfind("\nCl ")], raw + raw):
        dock.sidecar.write_text(broken)
        with pytest.raises(ValueError, match=r"Missing|Truncated|extra"):
            dock.read()


@pytest.mark.parametrize(
    "suffix", ["docker.struc1.allopt.xyz", "docker.struc2.all.optimized.xyz", "solventbuild.xyz"]
)
def test_conflicting_sidecars_are_never_adopted(dock, suffix):
    dock.output.with_suffix("." + suffix).write_bytes(dock.sidecar.read_bytes())
    with pytest.raises(ValueError, match="competing"):
        dock.read()


def test_equal_docking_energies_do_not_merge_distinct_poses(dock):
    """A tie does not erase either pose number or replace the sidecar's ordering."""
    tied = dock.changed("-9.875308", "-9.875312").changed("-12.317926", "-12.320465")
    data = dock.sidecar.read_text()
    tied.sidecar.write_text(
        data.replace("-9.8753081978", "-9.8753122440").replace("-12.317926", "-12.320465")
    )
    observed = tied.read()
    assert observed.ordinals == (2, 1)
    first, second = observed.frames
    assert first.energy_hartree == second.energy_hartree
    assert not np.array_equal(first.positions, second.positions)


def test_the_final_solvent_single_point_contributes_no_construction_labels(water):
    observed = water.read()
    other = water.changed("-20.162269338040", "-20.160000000000")
    # Reorder the atom indices in the independent single point while preserving
    # the inventory. The frame order and energies must come from the build file.
    other = other.changed("1, 5, 8", "1, 4, 8").changed("17 Cl     4", "17 Cl     5")
    reread = other.read()
    for actual, before in zip(reread.frames, observed.frames, strict=True):
        assert actual.energy_hartree == before.energy_hartree
        np.testing.assert_array_equal(actual.positions, before.positions)
        assert actual.forces_ev_per_a is None


def test_stochastic_solvent_template_disallows_energy_rank_even_with_old_native_log(water):
    with pytest.raises(ValueError, match="clustermode"):
        water.changed("nsolv 2", "nsolv 2 ClusterMode Stochastic").read()
