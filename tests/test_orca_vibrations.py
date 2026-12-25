"""Native ORCA frequency checks including initial Hessians, retries and reordered atoms."""

from __future__ import annotations

from dataclasses import dataclass, replace
from pathlib import Path

import numpy as np
import pytest
from ase import Atoms
from replay import ReplayCase, extract_case, recording
from synthetic import synthetic_gradient_block

from chemrefine import cache, io
from chemrefine.engines.api import ParsedResult
from chemrefine.engines.orca.input import render_input
from chemrefine.engines.orca.output import parse_dft_from_text
from chemrefine.engines.orca.output.vibrations import verify_frequency_restart, verify_vibrations
from chemrefine.ids import require_template
from chemrefine.quantities import HARTREE_PER_BOHR_TO_EV_PER_A


@dataclass(frozen=True)
class _Job:
    """A relocated input and recorded output with an independently known geometry."""

    rendered: str
    text: str
    submitted: Atoms

    def verify(self):
        return verify_vibrations(
            rendered=self.rendered,
            text=self.text,
            submitted=self.submitted,
            charge=0,
            multiplicity=1,
        )

    def restart(self):
        return verify_frequency_restart(
            rendered=self.rendered,
            text=self.text,
            submitted=self.submitted,
            charge=0,
            multiplicity=1,
        )


def _job(case: ReplayCase, path: str, submitted: Atoms) -> _Job:
    output = case.captured / path
    template = require_template(
        case.root / "templates" / (output.stem.split("_")[0] + ".inp"), label="ORCA"
    )
    rendered = render_input(
        xyz_path=output.with_name(output.stem + "_inp.xyz"),
        template=template,
        charge=0,
        multiplicity=1,
    )
    return _Job(rendered, output.read_text(encoding="utf-8"), submitted)


@pytest.fixture(scope="module")
def kick(tmp_path_factory):
    case = extract_case(recording("conformers"), tmp_path_factory.mktemp("kick"))
    previous = cache.load(case.captured / "step1_goat")
    assert previous is not None
    return _job(case, "step2_kick/0-0/step2_0-0.out", previous.results.structures[0].atoms)


@pytest.fixture(scope="module")
def path_case(tmp_path_factory):
    return extract_case(recording("ts_path"), tmp_path_factory.mktemp("path"))


def _compare_labels(parsed: ParsedResult, text: str):
    """The evidence path must recover exactly the labels the ordinary reader supplied."""
    (expected,) = parse_dft_from_text(text)
    assert parsed.symbols == expected.symbols
    assert parsed.energy_hartree == expected.energy_hartree
    assert parsed.converged is expected.converged is True
    assert parsed.terminated_normally is expected.terminated_normally is True
    assert parsed.frequencies == expected.frequencies
    assert parsed.imaginary_freqs == expected.imaginary_freqs
    assert parsed.gibbs_hartree == expected.gibbs_hartree
    assert parsed.enthalpy_hartree == expected.enthalpy_hartree
    assert parsed.energy_zpe_hartree == expected.energy_zpe_hartree
    assert parsed.forces_ev_per_a is expected.forces_ev_per_a is None
    np.testing.assert_array_equal(parsed.positions, expected.positions)
    np.testing.assert_array_equal(parsed.normal_modes, expected.normal_modes)


def test_optimized_formic_acid_has_verified_mode_nine_in_output_order(kick):
    permuted = replace(kick, submitted=kick.submitted[[4, 0, 1, 3, 2]])
    parsed, rows = permuted.verify()
    assert rows == (1, 2, 4, 3, 0)
    assert parsed.frequencies[9] == 1123.46
    assert parsed.imaginary_freqs == {}
    assert parsed.normal_modes.shape == (5, 3, 15)
    assert parsed.normal_modes[0, 0, 9] == 0.029978
    _compare_labels(parsed, kick.text)


def test_only_terminal_hessian_is_available_for_transition_state_sampling(path_case):
    scan = cache.load(path_case.captured / "step1_scan")
    assert scan is not None
    job = _job(path_case, "step2_ts/0-5/step2_0-5.out", scan.results.structures[5].atoms)
    parsed, rows = job.verify()
    assert rows == (0, 1, 2)
    assert "-1491.38 cm**-1" in job.text
    assert parsed.imaginary_freqs == {6: -1426.16}
    _compare_labels(parsed, job.text)
    # Removing the final spectrum must not expose the earlier one for sampling.
    before, _, tail = job.text.rpartition("VIBRATIONAL FREQUENCIES")
    with pytest.raises(ValueError, match="VIBRATIONAL FREQUENCIES"):
        replace(job, text=before + tail).verify()


def test_a_cycle_limited_child_is_only_evidence_for_its_restart(path_case):
    child = "step3_settle/0-5/attempt1/0-5_m6_neg/"
    start = Atoms(
        "HCN",
        positions=[
            [0.485756, -0.485756, -0.248387],
            [-0.491611, 0.491611, -0.001878],
            [0.226726, -0.226726, 0.677137],
        ],
    )
    job = _job(path_case, child + "attempt1/step3_0-5_m6_neg.out", start[[2, 0, 1]])
    with pytest.raises(ValueError, match="did not converge"):
        job.verify()
    seed, rows = job.restart()
    assert rows == (1, 2, 0)
    assert seed.positions[0, 0] == 0.800276
    assert seed.calc is None
    resumed = _job(path_case, child + "step3_0-5_m6_neg.out", seed)
    final, mapping = resumed.verify()
    assert tuple(rows[i] for i in mapping) == (1, 2, 0)
    _compare_labels(final, resumed.text)
    with pytest.raises(ValueError, match="cycle limit"):
        replace(job, text=job.text.replace("did not converge but reached", "cut off")).restart()
    with pytest.raises(ValueError, match="restart prefix"):
        resumed.restart()


def test_linear_and_nonlinear_modes_are_checked_with_their_own_padding(tmp_path):
    case = extract_case(recording("nms_recovery"), tmp_path / "recovery")
    seeds = io.read_xyz_frames(case.root / "saddles.xyz")
    for i, expected in enumerate(({6: -971.28}, {}, {5: -1982.91, 6: -1982.91})):
        job = _job(case, f"step1/{i}/step1_{i}.out", seeds[i])
        result, rows = job.verify()
        assert result.imaginary_freqs == expected
        assert rows == tuple(range(len(seeds[i])))
        _compare_labels(result, job.text)


def test_scf_optimization_and_standalone_frequency_routes():
    """Reuse the archived ammonia stationary-point calculation for fixed-geometry Freq."""
    text = (
        Path(__file__).parent / "data" / "engines" / "orca" / "freq" / "step1_0.out"
    ).read_text()
    request = (
        "!OPT FREQ PBE def2-SVP TightSCF\n\n%pal nprocs 4 end\n%maxcore 1500\n\n"
        "* xyzfile 0 1 step1_0_inp.xyz"
    )
    seed = Atoms("NH3", positions=[[0, 0, 0], [1, 0, 0], [-0.5, 0.866025, 0], [-0.5, -0.866025, 0]])
    job = _Job(request, text, seed)
    parsed, _ = job.verify()
    assert parsed.imaginary_freqs == {6: -820.38}
    _compare_labels(parsed, text)

    # The final stationary point has a complete electronic and vibrational evaluation.
    prefix = text.partition("* Geometry Optimization Run *")[0]
    last = text.rpartition("CARTESIAN COORDINATES (ANGSTROEM)")[2]
    single = prefix + "* Single Point Calculation *\nCARTESIAN COORDINATES (ANGSTROEM)" + last
    single = single.replace("!OPT FREQ", "!FREQ").replace("*** OPTIMIZATION RUN DONE ***", "")
    submitted = Atoms(parsed.symbols, positions=parsed.positions)
    point = _Job(request.replace("!OPT FREQ", "!FREQ"), single, submitted)
    checked, rows = point.verify()
    assert rows == (0, 1, 2, 3)
    assert checked.energy_hartree == parsed.energy_hartree
    assert checked.imaginary_freqs == parsed.imaginary_freqs
    with pytest.raises(ValueError, match="single point"):
        point.restart()


@pytest.mark.parametrize(
    ("old", "new", "error"),
    [
        ("0.012216", "***", "Unusable"),
        ("CARTESIAN GRADIENT", "UNEVALUATED", "gradient"),
        ("ID    Z sym.   atoms", "elements", "sequence"),
        ("2    8 O      2, 3", "2    9 O      2, 3", "element group"),
        ("2    8 O      2, 3", "2    8 O      2-7", "atom range"),
        ("2    8 O      2, 3", "2    8 O      2, 2", "identity"),
        ("2    8 O      2, 3", "2    8 O      2", "atom table"),
        ("--hess -c 0", "--hess -c 1", "electronic state"),
        ("coordinate file            :", "missing label:", "xTB coordinates"),
        ("-11.283007492460", "-11.283007392460", "xTB energy"),
        ("convergence criteria satisfied", "failed", "convergence criteria"),
        ("597.79 cm**-1", "597.79 cm**-1  ***imaginary mode***", "imaginary"),
        ("6:     597.79", "7:     597.79", "frequency row"),
        ("6:     597.79 cm**-1", "", "frequency table"),
        ("6:     597.79", "\n6:     597.79", "parsed spectrum"),
        ("-11.28300749 Eh", "-11.10000000 Eh", "thermal reference"),
        ("-11.24690373 Eh", "-" + "8" * 400 + ".0 Eh", "thermal reference"),
        (
            "6          7          8          9",
            "6          8          7          9",
            "column order",
        ),
        ("0       0.140957", "1       0.140957", "normal-mode axis"),
        ("0.140957", "*****", "vectors"),
        ("0.140957", "0.440957", "normalization"),
        ("0.140957", "nan", "vectors"),
        (
            "The first frequency considered",
            "99 invalid extra row\nThe first frequency considered",
            "block count",
        ),
        ("****ORCA TERMINATED NORMALLY****", "incomplete", "termination banner"),
    ],
)
def test_inconsistent_native_evidence_cannot_supply_displacements(kick, old, new, error):
    assert old in kick.text
    with pytest.raises(ValueError, match=error):
        replace(kick, text=kick.text.replace(old, new, 1)).verify()


def test_stale_template_state_and_coordinates_are_rejected(kick):
    with pytest.raises(ValueError, match="input echo"):
        replace(kick, rendered=kick.rendered.replace("XTB2", "HF")).verify()
    with pytest.raises(ValueError, match="matching ORCA frequency"):
        verify_vibrations(
            rendered=kick.rendered,
            text=kick.text,
            submitted=kick.submitted,
            charge=1,
            multiplicity=2,
        )
    moved = kick.submitted.copy()
    moved.positions[0, 0] += 0.1
    with pytest.raises(ValueError, match="moved"):
        replace(kick, submitted=moved).verify()


def test_only_terminal_gradient_can_label_the_final_hessian(kick):
    """Only a matching gradient before the final Hessian belongs to its stationary frame."""
    gradient = synthetic_gradient_block(
        [(i, symbol, i, 0, 0) for i, symbol in enumerate(("C", "O", "O", "H", "H"), 1)]
    )
    done = "*** OPTIMIZATION RUN DONE ***"
    evidence = kick.text.replace(done, gradient + "\n" + done)
    parsed, _ = replace(kick, text=evidence).verify()
    assert parsed.forces_ev_per_a[0, 0] == -HARTREE_PER_BOHR_TO_EV_PER_A
    assert parsed.forces_ev_per_a[4, 0] == -5 * HARTREE_PER_BOHR_TO_EV_PER_A
    late = kick.text.replace(done, done + "\n" + gradient)
    with pytest.raises(ValueError, match="order"):
        replace(kick, text=late).verify()


def test_an_unfinished_job_cannot_substitute_the_parent_hessian(path_case):
    scan = cache.load(path_case.captured / "step1_scan")
    assert scan is not None
    job = _job(path_case, "step2_ts/0-5/step2_0-5.out", scan.results.structures[5].atoms)
    stale = job.text.partition("FINAL ENERGY EVALUATION AT THE STATIONARY POINT")[0]
    with pytest.raises(ValueError, match="STATIONARY POINT"):
        replace(job, text=stale + "\n****ORCA TERMINATED NORMALLY****\n").verify()


def test_hessian_and_gradient_must_use_the_same_xtb_geometry(kick):
    """Even a separately self-consistent Hessian run can name a different frame."""
    before, heading, tail = kick.text.rpartition("ID    Z sym.   atoms")
    wrong = tail.replace("step2_0-0_XTB.xyz", "different.xyz")
    assert tail != wrong
    with pytest.raises(ValueError, match="xTB coordinates"):
        replace(kick, text=before + heading + wrong).verify()
