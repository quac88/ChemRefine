"""Check scientific single points and optimizations against native ORCA evidence."""

from __future__ import annotations

import tarfile
from dataclasses import replace
from pathlib import Path

import numpy as np
import pytest
from ase import Atoms
from synthetic import synthetic_gradient_block

from chemrefine.engines.orca.inspect import scientific_kind
from chemrefine.engines.orca.output import parse_dft_from_text
from chemrefine.engines.orca.output.identity import (
    verify_calculation,
    verify_input_echo,
    verify_restart,
)
from chemrefine.quantities import HARTREE_PER_BOHR_TO_EV_PER_A
from chemrefine.state import Structure

_DATA = Path(__file__).parent / "data"


@pytest.mark.parametrize(
    ("template", "kind"),
    [
        ("! HF STO-3G", "sp"),
        ("! sp B3LYP def2-SVP # Opt", "sp"),
        ("  !EnGrad HF STO-3G", "engrad"),
        ("! HF SP EnGrad", "engrad"),
        ("! HF EnGrad\n%freq Temp 298.15 end", "engrad"),
        ("! HF Opt\n%geom MaxIter 24 end", "opt"),
        ("!B3LYP TightOPT def2-SVP", "opt"),
        ("! r2SCAN-3c COpt\n%pal nprocs 2 end", "opt"),
    ],
)
def test_supported_requests(template, kind):
    assert scientific_kind(template) == kind


@pytest.mark.parametrize(
    "template",
    [
        "# ! Opt",
        "! HF Freq",
        "! HF NumFreq Opt",
        "! HF OptTS",
        "! XTB2 Opt",
        "! GFN2-xTB",
        "! HF ExtOpt Opt",
        "! HF SP Opt",
        "! HF EnGrad Opt",
        "! HF NEB-TS",
        "! HF GOAT",
        "! HF MD",
        "! HF IRC",
        "! HF NMS",
        "! HF NumGrad",
        "! HF Opt\n%geom Scan B 0 1 = 0.8, 1.2, 4 end end",
        "! HF\n$new_job\n! HF",
        "! SP\n* xyzfile 0 1 preexisting.xyz",
        "! Opt\n%coords end",
    ],
)
def test_unsupported_requests_never_fall_back_to_sp(template):
    with pytest.raises(ValueError, match="EnGrad"):
        scientific_kind(template)


@pytest.mark.parametrize("explicit", [False, True])
def test_archived_ionization_energy_uses_the_doublet_and_prior_geometry(explicit):
    """Check a real implicit HF single point, then the equivalent explicit request."""
    archive = _DATA / "e2e" / "recordings" / "conformers.tar.xz"
    member = "captured_outputs/step3_ionise/0-0_m9_neg/step3_0-0_m9_neg.out"
    with tarfile.open(archive) as tar:
        stream = tar.extractfile(member)
        assert stream is not None
        output = stream.read().decode()
    request = (
        "! HF STO-3G\n\n%output\n  JSONPropFile True\nend\n\n* xyzfile 1 2 step3_0-0_m9_neg_inp.xyz"
    )
    geometry = Atoms(
        "COOHH",
        positions=[
            [-0.042204, 0.041695, -0.000011],
            [1.150404, 0.045263, 0.000004],
            [-0.814781, 1.114857, -0.000005],
            [-0.669431, -0.862752, 0.000004],
            [-0.279692, 1.927143, -0.000003],
        ],
    )
    result = Structure(
        "0-0_m9_neg",
        geometry,
        energy_hartree=-185.943885568792,
        converged=True,
        terminated_normally=True,
    )
    if explicit:
        request = request.replace("! HF", "! SP HF")
        output = output.replace("! HF", "! SP HF")
    submitted = geometry[[0, 2, 1, 4, 3]]
    assert verify_calculation(request, output, submitted, result, charge=1, multiplicity=2) == (
        0,
        2,
        1,
        4,
        3,
    )
    with pytest.raises(ValueError, match="input charge"):
        verify_calculation(request, output, submitted, result, charge=0, multiplicity=1)
    with pytest.raises(ValueError, match="Unexpected ORCA gradient"):
        verify_calculation(
            request, output + "\nCARTESIAN GRADIENT\n", submitted, result, charge=1, multiplicity=2
        )
    with pytest.raises(ValueError, match="EnGrad"):
        verify_input_echo(output, request)


@pytest.fixture(scope="module")
def ammonia():
    """Isolate the converged optimization from a recorded ORCA Opt+Freq calculation.

    Remove the subsequent frequency job and its keyword only. All optimization
    cycles, electronic evaluations, geometry tables and gradients are unmodified.
    """
    original = (_DATA / "engines" / "orca" / "freq" / "step1_0.out").read_text(encoding="utf-8")
    end = "*** OPTIMIZATION RUN DONE ***"
    output, done, tail = original.partition(end)
    assert done and "VIBRATIONAL FREQUENCIES" in tail
    output = output.replace("!OPT FREQ", "!OPT") + done + "\n****ORCA TERMINATED NORMALLY****\n"
    request = (
        "!OPT PBE def2-SVP TightSCF\n\n%pal nprocs 4 end\n%maxcore 1500\n\n"
        "* xyzfile 0 1 step1_0_inp.xyz"
    )
    initial = Atoms(
        "NH3",
        positions=[
            [0, 0, 0],
            [1, 0, 0],
            [-0.5, 0.866025, 0],
            [-0.5, -0.866025, 0],
        ],
    )
    final = Atoms(
        "NH3",
        positions=[
            [-0.000004, 0, 0],
            [1.010476, 0, 0],
            [-0.505236, 0.875107, 0],
            [-0.505236, -0.875107, 0],
        ],
    )
    result = Structure(
        "0", final, energy_hartree=-56.423114636134, converged=True, terminated_normally=True
    )
    return request, output, initial, result


def test_an_optimizer_does_not_promote_the_previous_cycles_gradient(ammonia):
    request, output, initial, result = ammonia
    submitted = initial[[3, 0, 1, 2]]
    assert verify_calculation(request, output, submitted, result, charge=0, multiplicity=1) == (
        1,
        2,
        3,
        0,
    )
    stale = replace(result, forces_ev_per_a=np.zeros((4, 3)))
    with pytest.raises(ValueError, match="forces"):
        verify_calculation(request, output, submitted, stale, charge=0, multiplicity=1)
    prior = replace(result, energy_hartree=-56.423114632695)
    with pytest.raises(ValueError, match="energy"):
        verify_calculation(request, output, submitted, prior, charge=0, multiplicity=1)
    with pytest.raises(ValueError, match="input echo"):
        verify_calculation(
            request.replace("PBE", "HF"), output, submitted, result, charge=0, multiplicity=1
        )


@pytest.mark.parametrize(
    ("before", "after", "message"),
    [
        ("OPTIMIZATION CYCLE   2", "OPTIMIZATION CYCLE   3", "out-of-order"),
        ("OPTIMIZATION CYCLE   2", "OPTIMIZATION CYCLE   ?", "out-of-order"),
        ("(AFTER    3 CYCLES)", "(AFTER    2 CYCLES)", "cycle count"),
        ("THE OPTIMIZATION HAS CONVERGED", "optimization stopped", "convergence"),
        ("THE OPTIMIZATION HAS CONVERGED", "NO THE OPTIMIZATION HAS CONVERGED", "banner"),
        ("*** OPTIMIZATION RUN DONE ***", "", "RUN DONE"),
        ("*** OPTIMIZATION RUN DONE ***", "VIBRATIONAL FREQUENCIES", "frequencies"),
        ("0.009840919", "*****", "Unusable"),
        ("1.011582", "1.411582", "coordinates disagree"),
        ("SCF CONVERGED AFTER   6 CYCLES", "missing verdict", "SCF"),
        ("-56.423114632695", "9" * 400 + ".0", "finite"),
        ("-0.009840919", "1e308", "forces"),
        (
            "CARTESIAN COORDINATES (ANGSTROEM)",
            "CARTESIAN COORDINATES (ANGSTROEM)\nCARTESIAN COORDINATES (ANGSTROEM)",
            "exactly one",
        ),
    ],
)
def test_broken_optimizer_evidence_is_rejected(ammonia, before, after, message):
    request, output, initial, result = ammonia
    assert before in output
    with pytest.raises(ValueError, match=message):
        verify_calculation(
            request, output.replace(before, after, 1), initial, result, charge=0, multiplicity=1
        )


def test_convergence_must_follow_the_last_optimization_cycle(ammonia):
    request, output, initial, result = ammonia
    misplaced = output.replace("THE OPTIMIZATION HAS CONVERGED", "")
    misplaced = misplaced.replace(
        "Geometry Optimization Run",
        "Geometry Optimization Run\n*** THE OPTIMIZATION HAS CONVERGED ***\n",
    )
    # The regular status reader sees the latest unfinished cycle. Suppress it to
    # test the stricter marker placement even with apparently positive status.
    misplaced = misplaced.replace("The optimization has not yet converged", "")
    with pytest.raises(ValueError, match="boundaries"):
        verify_calculation(request, misplaced, initial, result, charge=0, multiplicity=1)


def test_progressive_motion_and_row_changes_with_a_final_gradient():
    """A terminal shift beyond the per-step limit requires the intervening frames."""
    request = "! HF Opt\n* xyzfile 0 1 h2.xyz"
    output = (
        "|  1> ! HF Opt\n|  2> * xyzfile 0 1 h2.xyz\n|  3> ****END OF INPUT****\n"
        "* Geometry Optimization Run *\n"
    )
    initial = Atoms("H2", positions=[[0, 0, 0], [1, 0, 0]])
    final = Atoms("H2", positions=[[1.5, 0, 0], [0, 0, 0]])
    for i, (a, b) in enumerate([(0, 1), (1.2, 0), (0, 1.4), (1.5, 0)], 1):
        if i == 4:
            output += (
                "*** THE OPTIMIZATION HAS CONVERGED ***\n"
                "*** FINAL ENERGY EVALUATION AT THE STATIONARY POINT ***\n"
                "*** (AFTER 3 CYCLES) ***\n"
            )
        else:
            output += f"* GEOMETRY OPTIMIZATION CYCLE {i} *\n"
        output += (
            "CARTESIAN COORDINATES (ANGSTROEM)\n---------\n"
            f"H {a:.6f} 0.000000 0.000000\nH {b:.6f} 0.000000 0.000000\n---------\n"
            "Total Charge Charge .... 0\nMultiplicity Mult .... 1\n"
            "* SCF CONVERGED AFTER 2 CYCLES *\n"
            f"FINAL SINGLE POINT ENERGY -1.{i}\n"
        )
        output += synthetic_gradient_block([(1, "H", i, 0, 0), (2, "H", -i, 0, 0)])
    output += "*** OPTIMIZATION RUN DONE ***\n****ORCA TERMINATED NORMALLY****\n"
    forces = np.array([[-4.0, 0, 0], [4.0, 0, 0]]) * HARTREE_PER_BOHR_TO_EV_PER_A
    result = Structure(
        "0",
        final,
        energy_hartree=-1.4,
        forces_ev_per_a=forces,
        converged=True,
        terminated_normally=True,
    )
    assert verify_calculation(request, output, initial, result, charge=0, multiplicity=1) == (1, 0)
    with pytest.raises(ValueError, match="forces"):
        verify_calculation(
            request,
            output,
            initial,
            replace(result, forces_ev_per_a=None),
            charge=0,
            multiplicity=1,
        )
    with pytest.raises(ValueError, match="motion"):
        verify_calculation(
            request,
            output.replace("1.200000", "8.000000"),
            initial,
            result,
            charge=0,
            multiplicity=1,
        )


def _limited(ammonia, cycles: int = 2):
    """Limit the recorded PBE optimization to one or two unfinished cycles.

    Keep the geometry, SCF and gradient data for those cycles untouched. The
    warning and stop markers mirror a live ORCA 6.1.1 MaxIter 2 optimization.
    """
    request, output, submitted, _ = ammonia
    setting = f"%geom MaxIter {cycles} end"
    request = request.replace("TightSCF\n\n", f"TightSCF\n{setting}\n")
    output = output.replace("|  2> \n", f"|  2> {setting}\n")
    output = output.replace("MaxIter  .... 50", f"MaxIter  .... {cycles}")
    output = output.partition(f"*                GEOMETRY OPTIMIZATION CYCLE   {cycles + 1}")[0]
    output += (
        "\n      WARNING !!!\n"
        "       The optimization did not converge but reached the maximum number of\n"
        "       optimization cycles.\n"
        "       Please check your results very carefully.\n"
        "                             ****ORCA TERMINATED NORMALLY****\n"
    )
    return request, output, submitted


@pytest.mark.parametrize("cycles", [1, 2])
def test_only_the_last_evaluated_frame_can_seed_a_restart(ammonia, cycles):
    request, output, submitted = _limited(ammonia, cycles)
    submitted = submitted[[1, 2, 0, 3]]
    last, rows = verify_restart(request, output, submitted, charge=0, multiplicity=1)
    (parsed,) = parse_dft_from_text(output)
    assert parsed.converged is False and parsed.terminated_normally is True
    assert rows == (2, 0, 1, 3)
    assert tuple(last.get_chemical_symbols()) == parsed.symbols
    np.testing.assert_array_equal(last.positions, parsed.positions)
    assert last.positions[1, 0] == (1.0 if cycles == 1 else 1.011582)
    assert last.calc is None
    with pytest.raises(ValueError, match="convergence"):
        verify_calculation(request, output, submitted, ammonia[-1], charge=0, multiplicity=1)


def test_completed_optimizations_and_single_points_are_not_restart_prefixes(ammonia):
    request, output, initial, _ = ammonia
    with pytest.raises(ValueError, match="converged or completed"):
        verify_restart(request, output, initial, charge=0, multiplicity=1)
    with pytest.raises(ValueError, match="Only an ORCA Opt"):
        verify_restart(
            request.replace("!OPT", "!SP"),
            output.replace("!OPT", "!SP"),
            initial,
            charge=0,
            multiplicity=1,
        )


@pytest.mark.parametrize(
    ("before", "after", "message"),
    [
        ("did not converge but reached", "aborted before", "cycle limit"),
        ("MaxIter  .... 2", "MaxIter  .... 3", "cycle limit"),
        ("The optimization has not yet converged", "unchecked", "cycle limit"),
        ("GEOMETRY OPTIMIZATION CYCLE   2", "GEOMETRY OPTIMIZATION CYCLE   4", "out-of-order"),
        (
            "Geometry Optimization Run",
            "Geometry Optimization Run\nCARTESIAN COORDINATES (ANGSTROEM)",
            "start",
        ),
        ("SCF CONVERGED AFTER   6 CYCLES", "SCF NOT CONVERGED", "failed convergence"),
        (
            "   *           SCF CONVERGED AFTER   6",
            "\nMultiplicity Mult .... 3\n   *           SCF CONVERGED AFTER   6",
            "Multiplicity",
        ),
        ("Mult            ....    1", "Mult            ....    3", "Multiplicity"),
        ("****ORCA TERMINATED NORMALLY****", "", "termination"),
        ("-0.009840919", "*****", "Unusable"),
        ("1.011582", "8.011582", "coordinates disagree"),
        ("-56.423111503695\n", "-56.423111503695\nCARTESIAN GRADIENT\n", "exactly one"),
    ],
)
def test_unproven_restarts_are_rejected(ammonia, before, after, message):
    request, output, submitted = _limited(ammonia)
    assert before in output
    with pytest.raises(ValueError, match=message):
        verify_restart(request, output.replace(before, after), submitted, charge=0, multiplicity=1)
