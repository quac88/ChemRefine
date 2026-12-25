"""Path order, source rows and failure cases from one-core ORCA 6.1.1 HCN IRC runs.

The compressed fixtures contain plain text only. The logs omit the startup and citation
boilerplate, personal paths, host names, timestamps and process data. The numerical
records and native XYZ and Hessian files are retained at the printed precision.
"""

from __future__ import annotations

import hashlib
import tarfile
from dataclasses import dataclass, replace
from pathlib import Path

import numpy as np
import pytest
from ase import Atoms

from chemrefine.engines.orca.output.irc import irc_settings, verify_irc
from chemrefine.io import read_xyz_frames

_DATA = Path(__file__).parent / "data" / "scientific" / "irc"


@dataclass(frozen=True)
class _Job:
    path: Path
    rendered: str
    text: str
    seed: Atoms

    def verify(self):
        return verify_irc(
            rendered=self.rendered,
            text=self.text,
            out_path=self.path,
            submitted=self.seed,
            charge=0,
            multiplicity=1,
        )

    def file(self, suffix: str) -> Path:
        return self.path.with_name("run" + suffix)

    def edit(self, suffix: str, old: str, new: str) -> None:
        file = self.file(suffix)
        text = file.read_text()
        assert old in text
        file.write_text(text.replace(old, new, 1))


def _job(where: Path, kind: str) -> _Job:
    with tarfile.open(_DATA / f"{kind}.tar.xz") as archive:
        archive.extractall(where, filter="data")
    (seed,) = read_xyz_frames(where / "seed.xyz")
    rendered = (where / "run.inp").read_text().replace("seed.xyz", "/relocated/seed.xyz")
    output = where / "run.out"
    return _Job(output, rendered, output.read_text(), seed)


@pytest.fixture
def job(tmp_path):
    return _job(tmp_path, "standalone")


@pytest.mark.parametrize("kind", ["standalone", "combined", "hf"])
def test_native_cartesian_paths_keep_both_directions_and_the_origin(tmp_path, kind):
    source = _job(tmp_path, kind)
    result = replace(source, seed=source.seed[[2, 0, 1]]).verify()
    assert len(result.points) == 60
    assert result.metric == "cartesian" and result.mode_index == 0
    assert [p.ordinal for p in result.points] == list(range(1, 61))
    assert [p.branch for p in result.points] == ["backward"] * 24 + ["origin"] + ["forward"] * 35
    assert {p.rows for p in result.points} == {(1, 2, 0)}
    assert result.points[0].value.converged is result.points[-1].value.converged is True
    assert result.points[1].value.converged is None
    origin = result.points[24].value
    if kind == "combined":
        assert origin.imaginary_freqs == {6: -1426.16}
        assert not np.array_equal(origin.positions, source.seed.positions)
        assert origin.forces_ev_per_a is None
    else:
        np.testing.assert_array_equal(origin.positions, source.seed.positions)
        assert origin.forces_ev_per_a.shape == (3, 3)
    assert all(p.value.forces_ev_per_a is None for p in result.points if p.branch != "origin")
    assert len(result.sidecars) == 6
    for name, digest in result.sidecars:
        assert hashlib.sha256((tmp_path / name).read_bytes()).hexdigest() == digest
    # The two terminal structures lie in different basins. No energy sorting.
    backward = result.points[0].value.positions
    forward = result.points[-1].value.positions
    assert np.linalg.norm(backward[0] - backward[1]) < np.linalg.norm(backward[0] - backward[2])
    assert np.linalg.norm(forward[0] - forward[2]) < np.linalg.norm(forward[0] - forward[1])


@pytest.mark.parametrize(("name", "count"), [("forward", 35), ("backward", 24)])
def test_one_sided_native_summary_is_always_ordered_from_origin(tmp_path, name, count):
    checked = _job(tmp_path, name).verify()
    assert [p.branch for p in checked.points] == ["origin"] + [name] * count
    assert len(checked.sidecars) == 3
    assert checked.points[0].ordinal == 1


def test_each_point_is_mapped_from_its_own_rows(job):
    # Swap two rows in the first forward point only. The full trajectory and
    # endpoint are in their original orders, so comparison must account for this.
    file = job.file("_IRC_F_trj.xyz")
    lines = file.read_text().splitlines()
    lines[2:5] = [lines[3], lines[4], lines[2]]
    file.write_text("\n".join(lines) + "\n")
    points = job.verify().points
    assert points[25].rows == (1, 2, 0)
    assert points[26].rows == (0, 1, 2)
    assert points[25].value.symbols == ("C", "N", "H")


@pytest.mark.parametrize(
    "bad",
    [
        "! XTB2",
        "! IRC",
        "! XTB2 Freq IRC",
        "! HF OptTS IRC",
        "! XTB2 IRC\n%geom MaxIter 3 end",
        "! XTB2 IRC\n%irc Direction Down end",
        "! XTB2 IRC\n%irc MaxIter 4 MaxIter 8 end",
        "! XTB2 IRC\n%irc HessMode 1 end",
        '! XTB2 IRC\n%irc InitHess Read Hess_Filename "old.hess" end',
        "! XTB2 IRC PAL2\n%pal nprocs 2 end",
    ],
)
def test_unsupported_or_conflicting_irc_settings(bad):
    with pytest.raises(ValueError):
        irc_settings(bad)


def test_irc_defaults_and_explicit_mode():
    settings = irc_settings("! XTB2 IRC # not downhill\n%irc HessMode 0 Direction Both end")
    assert settings.direction == "both" and settings.maxiter == 20


@pytest.mark.parametrize(
    ("before", "after", "message"),
    [
        (
            "Direction                           .... Forward and backward",
            "Direction .... Forward-only",
            "direction",
        ),
        ("MaxIter    .... 100", "MaxIter    .... 42", "direction"),
        ("Following Hessian mode              .... 0", "Following Hessian mode .... 1", "mode"),
        ("Compute numerically", "Read", "Hessian from this"),
        ("Compute numerically", "Imported", "Hessian source"),
        ("mode: 0.2119", "mode: 0.0000", "scale"),
        ("mode: 0.2119", "mode: 0.3419", "displacement"),
        ("run_IRC_Full_trj.xyz", "other.xyz", "filenames"),
        (
            "THE IRC HAS CONVERGED",
            "MAXIMUM NUMBER OF ITERATIONS REACHED - STOPPING IRC RUN",
            "did not converge",
        ),
        ("BACKWARD IRC", "FORWARD IRC", "did not converge"),
        ("   1   H   :", "   3   H   :", "gradient labels"),
        ("0.000722  0.000416", "0.000722  0.004160", "thresholds"),
        ("    1        -5.393867", "    2        -5.393867", "sequence"),
        ("0.013593  0.007584", "0.013593  -0.007584", "gradient or energy"),
        ("0.013593  0.007584", "0.013593  0.007585", "summary disagrees"),
        (" <= TS", "", "summary disagrees"),
        ("Step        E(Eh)", "Step        E(eV)", "energy table"),
        ("****ORCA TERMINATED NORMALLY****", "", "termination"),
    ],
)
def test_irc_log_must_prove_every_accepted_branch(job, before, after, message):
    assert before in job.text
    with pytest.raises(ValueError, match=message):
        replace(job, text=job.text.replace(before, after, 1)).verify()


def test_echo_and_state_are_checked(job):
    with pytest.raises(ValueError, match="input echo"):
        replace(job, rendered=job.rendered.replace("XTB2", "HF")).verify()
    with pytest.raises(ValueError, match="state"):
        verify_irc(
            rendered=job.rendered,
            text=job.text,
            out_path=job.path,
            submitted=job.seed,
            charge=1,
            multiplicity=2,
        )


@pytest.mark.parametrize(
    ("before", "after", "message"),
    [
        ("$atoms", "$lost", "section"),
        ("$atoms\n3", "$atoms\n\n\n3", "Empty"),
        ("$multiplicity\n  1", "$multiplicity\n  2", "dimensions"),
        (" H      1.00800", " XX      1.00800", "atom rows"),
        ("6    -1427.660", "7    -1427.660", "frequency indices"),
        ("-1427.660", "1427.660", "one imaginary"),
        (
            "0                  1                  2",
            "0                  2                  1",
            "columns",
        ),
        ("0      3.3806392197E", "1      3.3806392197E", "row order"),
        ("3.3806392197E-02", "nan", "matrix"),
        ("-3.3809585140E-02", "-3.7809585140E-02", "Asymmetric"),
        ("-5.387374", "-5.377374", "another geometry"),
        ("4.5166443614E-01", "4.6166443614E-01", "displacement"),
    ],
)
def test_stale_or_malformed_hessian_is_never_used(job, before, after, message):
    job.edit(".hess", before, after)
    with pytest.raises(ValueError, match=message):
        job.verify()


def test_zero_mode_cannot_supply_displacements(job):
    path = job.file(".hess")
    text = path.read_text()
    before, marker, tail = text.partition("$normal_modes\n")
    lines = tail.splitlines(keepends=True)
    for i in range(12, 21):
        parts = lines[i].split()
        parts[2] = "0.0"
        lines[i] = " ".join(parts) + "\n"
    path.write_text(before + marker + "".join(lines))
    with pytest.raises(ValueError, match="vector"):
        job.verify()


@pytest.mark.parametrize(
    ("suffix", "before", "after", "message"),
    [
        ("_IRC_F_trj.xyz", "run_IRC_F", "run_IRC_B", "header"),
        ("_IRC_F_trj.xyz", "0.297616", "nan", "Nonfinite"),
        ("_IRC_F_trj.xyz", "0.297616", "0.407616", "displacement"),
        ("_IRC_F_trj.xyz", "0.322628", "1.322628", "motion"),
        ("_IRC_B.xyz", "-5.504057", "-5.604057", "energies"),
        ("_IRC_Full_trj.xyz", "-5.504057", "-5.504058", "energies"),
    ],
)
def test_trajectory_changes_are_detected(job, suffix, before, after, message):
    job.edit(suffix, before, after)
    with pytest.raises(ValueError, match=message):
        job.verify()


@pytest.mark.parametrize(
    ("suffix", "remove", "message"),
    [
        ("_IRC_F_trj.xyz", 1, "Truncated"),
        ("_IRC_F_trj.xyz", 5, "iteration count"),
        ("_IRC_Full_trj.xyz", 5, "Incomplete full"),
        ("_IRC_F.xyz", 0, "single IRC endpoint"),
    ],
)
def test_no_partial_trajectory_or_extra_endpoint(job, suffix, remove, message):
    file = job.file(suffix)
    lines = file.read_text().splitlines()
    file.write_text("\n".join(lines[:-remove] if remove else lines + lines) + "\n")
    with pytest.raises(ValueError, match=message):
        job.verify()


def test_unrequested_trajectory_is_ambiguous(job):
    job.file("_IRC_EXTRA.xyz").write_text("")
    with pytest.raises(ValueError, match="Unexpected IRC sidecars"):
        job.verify()


def test_swapping_the_backward_start_onto_the_forward_sign_is_rejected(job):
    forward = job.file("_IRC_F_trj.xyz").read_text().splitlines()
    source = job.file("_IRC_B_trj.xyz")
    backward = source.read_text().splitlines()
    backward[2:5] = forward[2:5]
    source.write_text("\n".join(backward) + "\n")
    with pytest.raises(ValueError, match="same sign"):
        job.verify()


def test_lost_summary_rows_are_not_recovered_from_endpoints(job):
    partial = "\n".join(
        line for line in job.text.splitlines() if not line.startswith("  60        -5.")
    )
    with pytest.raises(ValueError, match="Incomplete IRC path summary"):
        replace(job, text=partial).verify()
