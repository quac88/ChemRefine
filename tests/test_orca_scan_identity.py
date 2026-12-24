"""Verify native relaxed scan grids, point energies and atom correspondence."""

from __future__ import annotations

import tarfile
from pathlib import Path

import numpy as np
import pytest
from ase import Atoms
from synthetic import synthetic_gradient_block

from chemrefine import io
from chemrefine.engines.api import NativePath
from chemrefine.engines.orca.output import ensembles, identity
from chemrefine.engines.orca.output.scan import (
    ScanSettings,
    scan_points,
    scan_settings,
    verify_scan,
)

_DATA = Path(__file__).parent / "data/e2e"
_Job = tuple[str, str, Atoms]
_SUMMARY = "The Calculated Surface using the 'Actual Energy'"


@pytest.fixture(scope="module")
def hcn() -> _Job:
    """Use the complete eight-point GFN2-xTB transcript and its submitted XYZ."""
    with tarfile.open(_DATA / "recordings/ts_path.tar.xz") as archive:
        stream = archive.extractfile("captured_outputs/step1_scan/0/step1_0.out")
        assert stream is not None
        output = stream.read().decode()
    request = identity.input_echo(output)
    assert request is not None
    (atoms,) = io.read_xyz_frames(_DATA / "cases/ts_path/hcn.xyz")
    return request, output, atoms


def _read(job: _Job) -> NativePath:
    rendered, text, submitted = job
    return verify_scan(rendered=rendered, text=text, submitted=submitted, charge=0, multiplicity=1)


def test_hcn_includes_the_imposed_first_step_and_distinguishes_actual_angle(hcn: _Job) -> None:
    points = _read(hcn).points
    assert [p.ordinal for p in points] == list(range(1, 9))
    assert [p.target for p in points] == list(range(170, 29, -20))
    # ORCA imposes two 170-degree linear bends at the first point.
    assert points[0].coordinate == pytest.approx(165.893807, abs=1e-6)
    assert max(points, key=lambda p: p.value.energy_hartree).ordinal == 6
    assert np.linalg.norm(points[-1].value.positions - hcn[2].positions) > 0.35
    canonical = ensembles.parse_pes_from_text(hcn[1])
    for point, value in zip(points, canonical, strict=True):
        assert point.branch == "scan" and point.unit == "degree"
        assert point.atoms == point.rows == (0, 1, 2)
        assert point.value.symbols == value.symbols == ("H", "C", "N")
        assert point.value.energy_hartree == value.energy_hartree
        assert point.value.converged and point.value.terminated_normally
        assert point.value.forces_ev_per_a is None
        np.testing.assert_array_equal(point.value.positions, value.positions)
        realized = Atoms(value.symbols, positions=value.positions).get_angle(0, 1, 2)
        assert point.coordinate == pytest.approx(realized)


@pytest.mark.parametrize(
    "spec",
    [
        "! Opt\n%geom scan B 0 0 = 1, 2, 3 end end",
        "! Opt\n%geom scan D 0 1 2 = 1, 2, 3 end end",
        "! Opt\n%geom scan B 0 1 = 0, 2, 3 end end",
        "! Opt\n%geom scan B 0 1 = 1, 2, 1 end end",
        "! Opt\n%geom scan A 0 1 2 = 181, 2, 3 end end",
        "! Opt\n%geom scan A 0 1 2 = 120, 120, 3 end end",
        "! Opt\n%geom scan B 0 1 = 1, 2, 3 B 0 2 = 2, 3, 3 end end",
        "! Opt\n%geom scan B 0 1 = 1, 2, 3 end end\n$new_job",
        "! Opt\n%geom MaxIter 3 scan B 0 1 = 1, 2, 3 end MaxIter 5 end",
        "! Opt Freq\n%geom scan B 0 1 = 1, 2, 3 end end",
        "! Opt ScanTS\n%geom scan B 0 1 = 1, 2, 3 end end",
        "! Opt\n# %geom scan B 0 1 = 1, 2, 3 end end",
    ],
)
def test_preflight_declines_unsupported_scans(spec: str) -> None:
    with pytest.raises(ValueError):
        scan_settings(spec)


def test_preflight_preserves_zero_based_axis_and_direction() -> None:
    template = (
        "! XTB ScanTS # Opt\n%pal nprocs 2 end\n%maxcore 1024\n"
        "%geom\nscan\nD 2 0 1 5 = 180, -60, 13\nend\nMaxIter 20 end"
    )
    assert scan_settings(template) == ScanSettings("D", (2, 0, 1, 5), 180, -60, 13, True)


@pytest.mark.parametrize(
    ("before", "after", "reason"),
    [
        ("steps =    8", "steps =    7", "definition"),
        ("range= 170.00000000", "range= 168.00000000", "definition"),
        ("Angle (  0,   1,   2):", "Angle (  0,   2,   1):", "definition"),
        ("SCAN STEP   1", "SCAN STEP   2", "point number"),
        ("  : 170.00000000", "  : 168.00000000", "point number"),
        ("CYCLE   2", "CYCLE   4", "out-of-order"),
        ("(AFTER    3 CYCLES)", "(AFTER    4 CYCLES)", "cycle count"),
        (
            "***        THE OPTIMIZATION HAS CONVERGED",
            "*** NO THE OPTIMIZATION HAS CONVERGED",
            "banner",
        ),
        (
            "*** OPTIMIZATION RUN DONE ***",
            "*** OPTIMIZATION RUN DONE ***\nThe optimization has not yet converged",
            "failed to converge",
        ),
        ("0.061068", "9.061068", "coordinates disagree"),
        ("--grad -c 0", "--grad -c 1", "electronic state"),
        (
            "L(H   0,C   1,N   2, 2)       170.00 -0.005675",
            "L(H   0,C   1,N   2, 1)       170.00 -0.005675",
            "linear bends",
        ),
        ("-5.50202245\n", "-5.50202345\n", "summary"),
        ("SCAN DONE", "SCAN MISSING", "SCAN DONE"),
        ("ORCA TERMINATED NORMALLY", "exit", "termination"),
    ],
)
def test_hcn_requires_the_entire_native_chain(
    hcn: _Job, before: str, after: str, reason: str
) -> None:
    rendered, text, submitted = hcn
    assert before in text
    with pytest.raises(ValueError, match=reason):
        _read((rendered, text.replace(before, after, 1), submitted))


def test_hcn_does_not_claim_a_different_initial_geometry_or_electronic_state(hcn: _Job) -> None:
    request, text, submitted = hcn
    moved = submitted.copy()
    moved.translate((1, 0, 0))
    with pytest.raises(ValueError, match="motion"):
        _read((request, text, moved))
    with pytest.raises(ValueError, match="definition"):
        _read((request, text, submitted[:2]))
    with pytest.raises(ValueError, match="scan and state"):
        verify_scan(rendered=request, text=text, submitted=submitted, charge=1, multiplicity=2)


def _evaluation(atoms: Atoms, energy: float, gradient: bool) -> str:
    """Compact SCF evidence using the same six-place coordinate precision as the writer."""
    rows = io.plain_xyz_text(atoms).splitlines()[2:]
    text = (
        "CARTESIAN COORDINATES (ANGSTROEM)\n--------\n" + "\n".join(rows) + "\n--------\n"
        "Total Charge Charge .... 0\nMultiplicity Mult .... 1\n"
        f"* SCF CONVERGED AFTER 2 CYCLES *\nFINAL SINGLE POINT ENERGY {energy:.10f}\n"
    )
    if gradient:
        text += synthetic_gradient_block(
            [(i, atom.symbol, 0, 0, 0) for i, atom in enumerate(atoms, 1)]
        )
    return text


def _scan(spec: str, axis: str, targets: list[float], frames: list[Atoms]) -> _Job:
    """Synthetic native lines model the reversed axis printed in 6.1.1 bond and torsion scans."""
    request = (
        f"! HF STO-3G Opt\n%geom scan {spec} = {targets[0]}, {targets[-1]}, {len(targets)} end end"
        "\n* xyzfile 0 1 test.xyz"
    )
    lines = [*request.splitlines(), "****END OF INPUT****"]
    text = "".join(f"| {n}> {line}\n" for n, line in enumerate(lines, 1))
    text += (
        " * Relaxed Surface Scan *\n"
        f" {axis}: range= {targets[0]:.8f} .. {targets[-1]:.8f} steps = {len(targets)}\n"
        "There is 1 parameter to be scanned.\n"
        f"There will be {len(targets)} constrained geometry optimizations.\n"
    )
    table = ""
    for i, (target, frame) in enumerate(zip(targets, frames, strict=True), 1):
        energy = -10.0 + i / 10
        text += (
            f" * RELAXED SURFACE SCAN STEP {i} *\n * {axis} : {target:.8f} *\n"
            "Geometry optimization settings:\n * GEOMETRY OPTIMIZATION CYCLE 1 *\n"
            + _evaluation(frame[::-1], energy + 0.01, True)
            + "*** THE OPTIMIZATION HAS CONVERGED ***\n"
            "*** FINAL ENERGY EVALUATION AT THE STATIONARY POINT ***\n*** (AFTER 1 CYCLE) ***\n"
            + _evaluation(frame, energy, False)
            + "*** OPTIMIZATION RUN DONE ***\n"
            f"Storing optimized geometry in test.{i:03d}.xyz ... done\n"
        )
        table += f"{target:.8f} {energy:.8f}\n"
    return (
        request,
        text
        + (
            "**** RELAXED SURFACE SCAN DONE ***\nRELAXED SURFACE SCAN RESULTS\n"
            f"{_SUMMARY}\n{table}\n****ORCA TERMINATED NORMALLY****\n"
        ),
        frames[0],
    )


def test_bond_tracks_reordered_rows_and_rejects_between_point_jumps() -> None:
    start = Atoms("OH2", positions=[(0, 0, 0), (0.96, 0, 0), (-0.24, 0.93, 0)])
    other = start.copy()
    other.positions[1, 0] = 1.02
    request, text, _ = _scan(
        "B 0 1", "Bond (1, 0)", [0.96, 1.02], [start[[2, 0, 1]], other[[1, 2, 0]]]
    )
    left, right = _read((request, text, start)).points
    assert left.rows == (2, 0, 1) and right.rows == (1, 2, 0)
    assert right.coordinate == 1.02 and right.unit == "angstrom"
    assert right.atoms == (0, 1)
    other.translate((0, 0, 1))
    with pytest.raises(ValueError, match="motion"):
        _read(_scan("B 0 1", "Bond (1, 0)", [0.96, 1.02], [start, other]))


def test_dihedral_tracks_across_the_periodic_boundary_and_refuses_collinearity() -> None:
    frames = [
        Atoms("HCNO", positions=[(0, 1, 0), (0, 0, 0), (1.4, 0, 0), (1.4, np.cos(a), np.sin(a))])
        for a in np.radians([-185.0, -175.0])
    ]
    names = "D 0 1 2 3", "Dihedral (3, 2, 1, 0)"
    values = [-185.0, -175.0]
    points = _read(_scan(*names, values, frames)).points
    assert [p.coordinate for p in points] == pytest.approx(values, abs=1e-4)
    with pytest.raises(ValueError, match="Realized scan coordinate"):
        _read(_scan(*names, values, [frames[0], frames[0]]))
    frames[0].positions[0] = (-1, 0, 0)
    with pytest.raises(ValueError, match="Undefined scan dihedral"):
        _read(_scan(*names, values, frames))


def test_only_scants_can_end_at_a_verified_downhill_step(hcn: _Job) -> None:
    request, text, submitted = hcn
    output = identity.normal_output(text)
    head, tail = output.split("RELAXED SURFACE SCAN DONE")
    summary = tail.split(_SUMMARY)[1].strip().partition("\n\n")[0].splitlines()
    settings = scan_settings(
        "\n".join(identity.input_identity(request)[0]).replace("Opt", "ScanTS")
    )

    def shortened(n: int) -> str:
        steps = head.split("RELAXED SURFACE SCAN STEP")
        return (
            "RELAXED SURFACE SCAN STEP".join(steps[: n + 1])
            + "ScanTS option: We are already beyond the maximum,\n"
            "**** RELAXED SURFACE SCAN DONE ***\nRELAXED SURFACE SCAN RESULTS\n"
            + _SUMMARY
            + "\n"
            + "\n".join(summary[:n])
            + "\n\n****ORCA TERMINATED NORMALLY****\n"
        )

    def points(n: int) -> int:
        return len(
            scan_points(
                settings=settings,
                output=shortened(n),
                submitted=submitted,
                charge=0,
                multiplicity=1,
                xtb=True,
            )
        )

    assert points(7) == 7
    with pytest.raises(ValueError, match="descending energy"):
        points(6)
    with pytest.raises(ValueError, match="sequence"):
        scan_points(
            settings=scan_settings("\n".join(identity.input_identity(request)[0])),
            output=shortened(7),
            submitted=submitted,
            charge=0,
            multiplicity=1,
            xtb=True,
        )
