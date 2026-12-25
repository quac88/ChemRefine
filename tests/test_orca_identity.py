"""Fixed-frame ORCA identity checks against archived EnGrad results and adversarial edits."""

from __future__ import annotations

import io
import itertools
import json
import tarfile
from dataclasses import replace
from pathlib import Path

import numpy as np
import pytest
from ase import Atoms

from chemrefine.engines.orca.output.identity import verify_engrad, verify_input_echo
from chemrefine.io import read_xyz_frames
from chemrefine.state import Structure

_DATA = Path(__file__).parent / "data" / "e2e"


def _read(archive: tarfile.TarFile, name: str) -> bytes:
    stream = archive.extractfile(f"captured_outputs/step1_labels/{name}")
    assert stream is not None
    return stream.read()


def _recording(index: int) -> tuple[str, Atoms, Structure]:
    """Use independent stored labels, never the parser under test, as the expected results."""
    submitted = read_xyz_frames(_DATA / "cases" / "mlip_train" / "waters.xyz")[index]
    with tarfile.open(_DATA / "recordings" / "mlip_train.tar.xz") as archive:
        text = _read(archive, f"{index}/step1_{index}.out").decode()
        row = json.loads(_read(archive, "_cache/step.json"))["structures"][index]
        with np.load(io.BytesIO(_read(archive, "_cache/arrays.npz"))) as arrays:
            positions = slice(*arrays["position_offsets"][index : index + 2])
            forces = slice(*arrays["forces_offsets"][index : index + 2])
            result = Structure(
                id=row["id"],
                atoms=Atoms(row["symbols"], positions=arrays["positions"][positions]),
                energy_hartree=row["energy_hartree"],
                forces_ev_per_a=arrays["forces"][forces],
                converged=row["converged"],
                terminated_normally=row["terminated_normally"],
            )
    return text, submitted, result


@pytest.fixture(scope="module")
def water() -> tuple[str, Atoms, Structure]:
    return _recording(0)


@pytest.mark.parametrize("index", [0, 1])
def test_recorded_waters_keep_both_hydrogens_in_all_six_orders(index):
    text, submitted, result = _recording(index)
    for permutation in itertools.permutations(range(3)):
        source = submitted[list(permutation)]
        # Result row i came from input row p.index(i), even for a non-self-inverse p.
        assert verify_engrad(text, source, result, charge=0, multiplicity=1) == tuple(
            permutation.index(i) for i in range(3)
        )
        np.testing.assert_array_equal(source.positions, submitted.positions[list(permutation)])


def test_assignment_uses_exact_six_place_input_precision(water):
    text, source, result = water
    moved = source.copy()
    moved.positions[2, 0] += 4.9e-7
    moved.positions[0, 2] = -0.0
    assert verify_engrad(text, moved, result, charge=0, multiplicity=1) == (0, 1, 2)
    moved.positions[2, 0] += 2e-8
    with pytest.raises(ValueError, match="moved"):
        verify_engrad(text, moved, result, charge=0, multiplicity=1)


def test_identity_refuses_missing_ambiguous_or_repeated_atoms(water):
    text, submitted, result = water
    with pytest.raises(ValueError, match="atom count"):
        verify_engrad(text, submitted[:2], result, charge=0, multiplicity=1)
    collision = submitted.copy()
    collision.positions[2] = collision.positions[1] + 1e-8
    with pytest.raises(ValueError, match="Ambiguous"):
        verify_engrad(text, collision, result, charge=0, multiplicity=1)
    wrong = submitted.copy()
    wrong[1].symbol = "He"
    with pytest.raises(ValueError, match="unmatched"):
        verify_engrad(text, wrong, result, charge=0, multiplicity=1)
    # A duplicated printed H cannot borrow the other one's identity.
    repeated = text.replace("-0.240000    0.927000", " 0.958000    0.000000")
    repeated = repeated.replace("-0.453534    1.751776", " 1.810358    0.000000")
    with pytest.raises(ValueError, match="repeated"):
        verify_engrad(
            repeated,
            submitted,
            replace(result, atoms=submitted[[0, 1, 1]]),
            charge=0,
            multiplicity=1,
        )


def test_the_second_coordinate_table_can_disprove_a_same_element_permutation(water):
    text, submitted, result = water
    first, second = "0.958000    0.000000", "-0.240000    0.927000"
    swapped = (
        text.replace(first, "__H1_POSITION__")
        .replace(second, first)
        .replace("__H1_POSITION__", second, 1)
    )
    # The primary coordinates and current stored result agree, as do the symbols.
    # The indexed bohr table shows that the force labels belong in another order.
    with pytest.raises(ValueError, match="coordinates disagree"):
        verify_engrad(
            swapped,
            submitted,
            replace(result, atoms=submitted[[0, 2, 1]]),
            charge=0,
            multiplicity=1,
        )


def test_an_output_without_a_secondary_table_can_still_prove_a_unique_assignment(water):
    text, submitted, result = water
    prefix, _, tail = text.partition("CARTESIAN COORDINATES (A.U.)")
    _, _, after = tail.partition("INTERNAL COORDINATES (ANGSTROEM)")
    assert verify_engrad(prefix + after, submitted, result, charge=0, multiplicity=1) == (0, 1, 2)


def test_a_stored_label_must_match_the_actual_evaluation(water):
    text, submitted, result = water
    shifted = result.atoms.copy()
    shifted.positions[1, 0] += 1e-10
    for changed, expected in (
        (replace(result, converged=None), "convergence"),
        (replace(result, terminated_normally=False), "termination"),
        (replace(result, atoms=shifted), "geometry"),
        (replace(result, atoms=result.atoms[[1, 0, 2]]), "geometry"),
        (replace(result, energy_hartree=result.energy_hartree + 1e-10), "energy"),
        (replace(result, forces_ev_per_a=None), "forces"),
        (replace(result, forces_ev_per_a=-result.forces_ev_per_a), "forces"),
        (replace(result, forces_ev_per_a=result.forces_ev_per_a[[0, 2, 1]]), "forces"),
        (replace(result, forces_ev_per_a=result.forces_ev_per_a[0]), "forces"),
    ):
        with pytest.raises(ValueError, match=expected):
            verify_engrad(text, submitted, changed, charge=0, multiplicity=1)


@pytest.mark.parametrize(
    ("old", "new", "error"),
    [
        ("Energy+Gradient Calculation", "Single Point Calculation", "exactly one"),
        ("SCF CONVERGED AFTER", "SCF FAILED AFTER", "exactly one"),
        ("SCF CONVERGED AFTER", "SCF NOT CONVERGED\nSCF CONVERGED AFTER", "failed"),
        ("SCF CONVERGED AFTER", "SCF CONVERGED AFTER xxx", "convergence banner"),
        ("FINAL SINGLE POINT ENERGY", "FINAL SINGLE POINT ENERGY x", "Malformed"),
        (
            "FINAL SINGLE POINT ENERGY",
            "FINAL SINGLE POINT ENERGY\nFINAL SINGLE POINT ENERGY",
            "exactly one",
        ),
        ("****ORCA TERMINATED NORMALLY****", "ORCA TERMINATED NORMALLY", "banner"),
        ("! HF STO-3G EnGrad", "! HF STO-3G # EnGrad", "request"),
        ("! HF STO-3G EnGrad", "! HF STO-3G Opt EnGrad", "request"),
        ("xyzfile 0 1", "xyzfile -1 2", "input charge"),
        ("Charge          ....    0", "Charge          ....   -1", "Total Charge"),
        ("Mult            ....    1", "Mult            ....    3", "Multiplicity"),
        (
            "Number of atoms                             ...      3",
            "Number of atoms ... 4",
            "atom count",
        ),
        ("0.958000", "0.958", "six-decimal"),
        ("0.958000", "*****", "Unusable"),
        ("1 H     1.0000", "2 H     1.0000", "atomic-unit row label"),
        ("NO LB      ZA", "NO LB\nZA", "atomic-unit coordinate table"),
        ("CARTESIAN GRADIENT\n", "CARTESIAN GRADIENT xxx\n", "heading"),
        ("2   H   :", "3   H   :", "gradient row 2"),
        ("3   H   :", "3   O   :", "gradient row 3"),
        ("1   O   :", "0   O   :", "gradient row 1"),
        ("2   H   :", "2   H   : *****", "Unusable"),
        ("Difference to translation", "4 H : *****\nDifference to translation", "Extra"),
    ],
)
def test_malformed_or_contradictory_evidence_is_rejected(water, old, new, error):
    text, submitted, result = water
    assert old in text
    with pytest.raises(ValueError, match=error):
        verify_engrad(text.replace(old, new, 1), submitted, result, charge=0, multiplicity=1)


def test_two_complete_evaluations_are_ambiguous_even_if_identical(water):
    text, submitted, result = water
    with pytest.raises(ValueError, match="exactly one"):
        verify_engrad(text + text, submitted, result, charge=0, multiplicity=1)


def test_echoed_comment_is_never_evaluation_evidence(water):
    text, submitted, result = water
    text = text.replace("Cartesian gradient,", "CARTESIAN GRADIENT,", 1)
    assert verify_engrad(text, submitted, result, charge=0, multiplicity=1) == (0, 1, 2)
    with pytest.raises(ValueError, match="exactly one"):
        verify_engrad(
            text.replace("CARTESIAN GRADIENT\n", ""), submitted, result, charge=0, multiplicity=1
        )


def test_a_gradient_must_belong_to_the_energy_and_have_a_closing_rule(water):
    text, submitted, result = water
    early = "CARTESIAN GRADIENT\n" + text.replace("CARTESIAN GRADIENT", "")
    with pytest.raises(ValueError, match="out of order"):
        verify_engrad(early, submitted, result, charge=0, multiplicity=1)
    truncated = (
        text.partition("Difference to translation")[0] + "****ORCA TERMINATED NORMALLY****\n"
    )
    with pytest.raises(ValueError, match="Unclosed"):
        verify_engrad(truncated, submitted, result, charge=0, multiplicity=1)


def test_applied_state_is_checked_even_when_input_echo_is_absent(water):
    text, submitted, result = water
    body = text.partition("****END OF INPUT****")[2]
    assert verify_engrad(body, submitted, result, charge=0, multiplicity=1) == (0, 1, 2)
    with pytest.raises(ValueError, match="Multiplicity"):
        verify_engrad(body, submitted, result, charge=0, multiplicity=3)


def _rendered(index: int) -> str:
    """The input generated by ChemRefine, relocated to a different working directory."""
    template = _DATA / "cases" / "mlip_train" / "templates" / "step1.inp"
    return (
        template.read_text(encoding="utf-8").rstrip()
        + "\n\n%output\n  JSONPropFile True\nend\n\n"
        + f"* xyzfile 0 1 /relocated/{index}/step1_{index}_inp.xyz\n"
    )


@pytest.mark.parametrize("index", [0, 1])
def test_recorded_input_echo_survives_relocation_and_trailing_blank_lines(index):
    text, _, _ = _recording(index)
    rendered = _rendered(index)
    verify_input_echo(text, rendered)
    verify_input_echo(text, rendered.rstrip())
    verify_input_echo(text, rendered + "\n\n  \n")


@pytest.mark.parametrize(
    ("before", "after"),
    [
        ("HF", "PBE"),
        ("STO-3G", "def2-SVP"),
        ("JSONPropFile True", "JSONPropFile False"),
        ("step1_0_inp.xyz", "step1_1_inp.xyz"),
        ("xyzfile 0 1", "xyzfile -1 2"),
        ("xyzfile 0 1", "xyzfile 0 3"),
        ("xyzfile 0 1", "xyzfile 0"),
        ("* xyzfile", "* xyzfile 0 1 extra.xyz\n* xyzfile"),
    ],
)
def test_echo_comparison_preserves_every_setting_and_geometry_role(water, before, after):
    text, _, _ = water
    changed = _rendered(0).replace(before, after)
    with pytest.raises(ValueError, match=r"input echo|xyzfile|request"):
        verify_input_echo(text, changed)


def test_echo_must_be_complete_contiguous_and_unique(water):
    text, _, _ = water
    for broken in (
        text.partition("****END OF INPUT****")[2],
        text.replace("****END OF INPUT****", ""),
        text.replace("|  5>", "|  4>"),
        text + text,
    ):
        with pytest.raises(ValueError, match="input echo"):
            verify_input_echo(broken, _rendered(0))
    with pytest.raises(ValueError, match="xyzfile"):
        verify_input_echo(text, "")
