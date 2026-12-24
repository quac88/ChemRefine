"""Real ethane methyl-rotation bands and controlled evidence failures.

The compact band.tar.xz contains the 6.1.1 text outputs of one-core XTB2
NEB, NEB-CI and NEB-TS with six interior images. The reactant comes from
the existing nebts geometry. Cycling the lower methyl H rows gives the
product. Host-specific paths were replaced, banner and citation lists
trimmed. No engine or native binary files are required for these tests.
"""

from __future__ import annotations

import hashlib
import json
import tarfile
from dataclasses import dataclass, replace
from pathlib import Path

import numpy as np
import pytest
from ase import Atoms

from chemrefine import io
from chemrefine.engines.api import NativePath
from chemrefine.engines.orca.output.band import verify_band

_DATA = Path(__file__).parent / "data"


@dataclass(frozen=True)
class _Job:
    output: Path
    text: str
    rendered: str
    seed: Atoms
    product: Atoms

    def file(self, suffix: str) -> Path:
        return self.output.with_name(self.output.stem + suffix)

    def verify(self) -> NativePath:
        return verify_band(
            rendered=self.rendered,
            text=self.text,
            out_path=self.output,
            submitted=self.seed,
            product=self.product,
            charge=0,
            multiplicity=1,
        )


def _job(root: Path, kind: str = "neb") -> _Job:
    with tarfile.open(_DATA / "scientific/band.tar.xz") as archive:
        archive.extractall(root, filter="data")
    folder = root / kind
    output = folder / "step1_0.out"
    (seed,) = io.read_xyz_frames(_DATA / "engines/orca/nebts/step1_0_inp.xyz")
    product = seed[[0, 1, 2, 3, 4, 6, 7, 5]]
    request = (
        f"! XTB2 {kind.upper()}\n%pal nprocs 1 end\n%neb\n"
        f'  neb_end_xyzfile "{folder}/product.xyz"\n'
        "  nimages 6\nend\n\n%output\n  JSONPropFile True\nend\n\n"
        f"* xyzfile 0 1 {folder}/step1_0_inp.xyz\n"
    )
    return _Job(output, output.read_text(encoding="utf-8"), request, seed, product)


@pytest.mark.parametrize(
    ("kind", "second_energy", "length", "files"),
    [("neb", -7.33467, 2.602, 3), ("neb-ci", -7.33465, 2.603, 3), ("neb-ts", -7.33469, 2.602, 6)],
)
def test_native_bands_bind_converged_summary_to_ordered_coordinates(
    tmp_path, kind, second_energy, length, files
):
    job = _job(tmp_path, kind)
    path = job.verify()
    assert path.metric == "cartesian"
    assert [p.ordinal for p in path.points] == list(range(8))
    assert path.points[0].coordinate == 0.0
    assert path.points[-1].coordinate == length
    assert all(p.branch == "band" and p.unit == "angstrom" for p in path.points)
    assert all(p.rows == tuple(range(8)) and p.value.forces_ev_per_a is None for p in path.points)
    assert all(p.value.terminated_normally and p.value.converged is None for p in path.points)
    assert path.points[1].value.energy_hartree == second_energy
    # Coordinates are current, whereas this writer carries the preceding iteration's energy.
    stale = float(job.file("_MEP_trj.xyz").read_text().splitlines()[11].split()[-1])
    assert abs(stale - second_energy) > 5e-6
    np.testing.assert_array_equal(path.points[0].value.positions, job.seed.positions)
    assert not np.allclose(path.points[-1].value.positions, job.product.positions)
    assert len(dict(path.sidecars)) == files
    for name, digest in path.sidecars:
        assert hashlib.sha256((job.output.parent / name).read_bytes()).hexdigest() == digest
    if kind == "neb-ts":
        saddle = path.saddle
        assert saddle is not None and saddle.branch == "saddle"
        assert saddle.ordinal == 4 and saddle.rows == tuple(range(8))
        assert saddle.value.energy_hartree == -7.332238979650
        assert path.points[4].value.energy_hartree == -7.33233
        assert saddle.value.converged and saddle.value.terminated_normally
        assert saddle.value.forces_ev_per_a is None
        # No Cartesian table follows the final gradient. The last geometry
        # printed in the main log belongs to cycle four, not the final energy.
        assert saddle.value.positions[0, 2] == 0.76627808940028
        assert "0.766283" in job.text
    else:
        assert path.saddle is None


def test_permutations_of_every_image_compose_through_refinement(tmp_path):
    job = _job(tmp_path, "neb-ts")
    trajectory = job.file("_MEP_trj.xyz")
    lines = trajectory.read_text().splitlines()
    orders = [np.roll(np.arange(8), i + 2) for i in range(8)]
    for i, order in enumerate(orders):
        start = 10 * i + 2
        lines[start : start + 8] = [lines[start + k] for k in order]
    trajectory.write_text("\n".join(lines) + "\n")
    path = job.verify()
    assert [p.rows for p in path.points] == [tuple(order) for order in orders]
    assert path.saddle.rows == tuple(range(8))


@pytest.mark.parametrize(
    ("old", "new", "error"),
    [
        ("Program Version 6.1.1", "Program Version 6.1.0", "job"),
        ("NEB OPTIMIZATION HAS CONVERGED", "NEB failed", "marker"),
        ("ORCA TERMINATED NORMALLY", "ORCA stopped", "termination"),
        ("Free endpoints                          ....  off", "Free endpoints .... on", "endpoint"),
        ("Center fixed to origin", "Center unknown", "band field"),
        (
            "Number of intermediate images           ....  6",
            "Number of intermediate images .... 4",
            "size",
        ),
        ("0.0005000000      YES", "0.0005000000      NO", "threshold"),
        ("dE(kcal/mol)", "dE(kJ/mol)", "units"),
        ("  1     0.570", "  2     0.570", "summary image"),
        ("  1     0.570", "  1     0.600", "cumulative"),
        ("-7.33467", "-8.33467", "relative"),
        ("-7.336119 Eh", "-7.326119 Eh", "endpoint energies"),
        (" <= HEI", "", "HEI marker"),
        ("D( 0- 1)", "gap( 0- 1)", "inter-image"),
        ("D( 0- 1) =   0.5699", "D( 0- 1) =   0.5780", "step distance"),
        ("-7.33234183 Eh", "-7.33234180 Eh", "highest"),
    ],
)
def test_invalid_native_band_summary(tmp_path, old, new, error):
    job = _job(tmp_path)
    assert old in job.text
    with pytest.raises(ValueError, match=error):
        replace(job, text=job.text.replace(old, new, 1)).verify()


def test_truncated_or_wrong_sized_path_table(tmp_path):
    job = _job(tmp_path)
    row = next(line for line in job.text.splitlines() if "  1     0.570" in line)
    with pytest.raises(ValueError, match="Incomplete band"):
        replace(job, text=job.text.replace(row, "")).verify()


def test_endpoints_and_rendering_must_match_the_actual_job(tmp_path):
    job = _job(tmp_path)
    with pytest.raises(ValueError, match="input echo"):
        replace(job, rendered=job.rendered.replace("/product.xyz", "/foreign/product.xyz")).verify()
    both = replace(
        job,
        text=job.text.replace("nimages 6", "nimages 4"),
        rendered=job.rendered.replace("nimages 6", "nimages 4"),
    )
    with pytest.raises(ValueError, match="size"):
        both.verify()
    with pytest.raises(ValueError, match="order"):
        replace(job, product=job.product[[1, 0, 2, 3, 4, 5, 6, 7]]).verify()
    with pytest.raises(ValueError, match="order"):
        replace(job, product=job.product[::-1]).verify()
    # Change both the product file and the raw product table consistently,
    # while leaving the actual band coordinates at the original product.
    prefix, sep, tail = job.text.partition("PRODUCT (ANGSTROEM)")
    job.product.positions[0, 2] += 0.01
    with pytest.raises(ValueError, match="aligned product"):
        replace(job, text=prefix + sep + tail.replace("0.765000", "0.775000", 1)).verify()


@pytest.mark.parametrize(
    "mutation", ["missing", "truncated", "nonfinite", "badrow", "collision", "header", "unsafe"]
)
def test_bad_band_trajectory_cannot_be_salvaged_by_a_final_structure(tmp_path, mutation):
    job = _job(tmp_path)
    sidecar = job.file("_MEP_trj.xyz")
    lines = sidecar.read_text().splitlines()
    if mutation == "missing":
        sidecar.unlink()
    else:
        if mutation == "truncated":
            lines.pop()
        if mutation == "nonfinite":
            lines[22] = "C nan 1 0"
        if mutation == "badrow":
            lines[22] = "C 0 0"
        if mutation == "collision":
            lines[22] = lines[23]
        if mutation == "header":
            lines[21] = "Coordinates from another job"
        if mutation == "unsafe":
            lines[22] = "C 5 0 0"
        sidecar.write_text("\n".join(lines) + "\n")
    with pytest.raises(ValueError):
        job.verify()


@pytest.mark.parametrize(
    "mutation", ["state", "version", "missing", "shape", "extra", "wrongcoords", "wrongenergy"]
)
def test_property_file_checks_state_and_separate_evaluations(tmp_path, mutation):
    job = _job(tmp_path, "neb-ts" if mutation.startswith("wrong") else "neb")
    file = job.file(".property.json")
    data = json.loads(file.read_bytes())
    if mutation == "state":
        data["Calculation_Info"]["Charge"] = 1
    if mutation == "version":
        data["Calculation_Status"]["version"] = "6.0"
    if mutation == "missing":
        del data["Calculation_Info"]["Mult"]
    if mutation == "shape":
        data["Geometries"] = {}
    if mutation == "extra":
        data["Geometries"] = [{}]
    if mutation == "wrongcoords":
        data["Geometries"][0]["Geometry"]["Coordinates"]["Units"] = "Angstrom"
    if mutation == "wrongenergy":
        data["Geometries"][-1]["Single_Point_Data"]["FinalEnergy"] = -1
    file.write_text(json.dumps(data))
    with pytest.raises(ValueError, match=r"state|property|refinement"):
        job.verify()


@pytest.mark.parametrize(
    ("old", "new", "error"),
    [
        ("THE TS OPTIMIZATION HAS CONVERGED", "failed", "refinement"),
        ("GEOMETRY OPTIMIZATION CYCLE   2", "GEOMETRY OPTIMIZATION CYCLE   3", "Incomplete NEB-TS"),
        ("CARTESIAN COORDINATES (ANGSTROEM)", "missing table", "intermediate"),
        ("-7.332262771350", "-7.332262771351", "Printed TS"),
        ("   1   C   :", "   2   C   :", "gradient row"),
        ("-7.33224     2.43", "-7.33234     2.43", "final NEB-TS"),
        ("unpaired electrons                  0", "unpaired electrons 2", "electronic state"),
    ],
)
def test_saddle_needs_its_own_uninterrupted_evidence(tmp_path, old, new, error):
    job = _job(tmp_path, "neb-ts")
    assert old in job.text
    with pytest.raises(ValueError, match=error):
        replace(job, text=job.text.replace(old, new, 1)).verify()


def test_neb_ts_trajectory_energy_must_start_at_climbing_image(tmp_path):
    job = _job(tmp_path, "neb-ts")
    trj = job.file("_trj.xyz")
    trj.write_text(trj.read_text().replace("-7.332326015950", "-7.332327015950", 1))
    with pytest.raises(ValueError, match="climbing image energy"):
        job.verify()


def test_final_high_precision_saddle_has_both_confirmations(tmp_path):
    job = _job(tmp_path, "neb-ts")
    file = job.file("_NEB-TS_converged.xyz")
    altered = file.read_text().replace("-7.332238979650", "-7.332238979550")
    file.write_text(altered)
    with pytest.raises(ValueError, match="Conflicting"):
        job.verify()
    job.file(".xyz").write_text(altered)
    with pytest.raises(ValueError, match="Final NEB-TS energy"):
        job.verify()


def test_bohr_conversion_tolerance_at_a_real_six_place_rounding_boundary():
    """One H from a five-interior-image ethane run, printed in two native formats."""
    from chemrefine.engines.orca.output.band import _check_geometry

    entry = {
        "Geometry": {
            "NAtoms": 1,
            "NGhostAtoms": 0,
            "Coordinates": {
                "Units": "a.u.",
                "Type": "Cartesians",
                "Cartesians": [["H", -9.53783e-7, 1.91304735235, -2.196276559181]],
            },
        },
        "Single_Point_Data": {"Converged": True, "FinalEnergy": -7.33222144347},
    }
    xyz = Atoms("H", positions=[[-0.000001, 1.012341, -1.162219]])
    _check_geometry(entry, xyz, -7.33222144347)
    xyz.positions[0, 2] += 1e-6
    with pytest.raises(ValueError, match="trajectory"):
        _check_geometry(entry, xyz, -7.33222144347)
