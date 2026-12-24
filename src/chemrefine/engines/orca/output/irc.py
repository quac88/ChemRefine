"""Verify both the geometry history and the printed evidence of a native ORCA IRC.

The solver's IRC index is zero-based within each branch. The path summary numbers
every reported geometry from one, including the origin. Read that order explicitly
and transfer identities outwards from the origin independently on each branch.
"""

from __future__ import annotations

import hashlib
import math
import re
from dataclasses import dataclass, replace
from pathlib import Path

import numpy as np
from ase import Atoms
from ase.data import atomic_numbers
from numpy.typing import NDArray

from chemrefine import io
from chemrefine.correspondence import track_rows
from chemrefine.engines.api import NativePath, NativePoint, ParsedResult
from chemrefine.engines.orca import inspect
from chemrefine.engines.orca.output import identity, vibrations
from chemrefine.engines.orca.output.forces import parse_forces_from_text
from chemrefine.engines.orca.output.saddle import verify_saddle
from chemrefine.quantities import BOHR_TO_ANGSTROM, HARTREE_TO_KCALMOL

_START = "Intrinsic Reaction Coordinate Calculation"
_SUMMARY = "IRC PATH SUMMARY"
_EXIT = "ORCA TERMINATED NORMALLY"
_ENERGY = "FINAL SINGLE POINT ENERGY"
_DIRECTIONS = {
    "both": "Forward and backward",
    "forward": "Forward-only",
    "backward": "Backward-only",
}
_NUMBER = r"[1-9]\d*"
_Array = NDArray[np.float64]


@dataclass(frozen=True)
class _Settings:
    """Supported native inputs for a Cartesian descent from a first-order saddle."""

    combined: bool
    xtb: bool
    direction: str
    maxiter: int


def irc_settings(template_text: str) -> _Settings:
    """Recognize an IRC from a supplied saddle or an OptTS Freq refinement.

    Accept the two signed directions and the lowest mode only. External Hessians
    and downhill continuation would need their own source and correspondence.
    """
    words, blocks = inspect.flat_fields(
        template_text,
        {
            "method": "xtb2?|gfn2-xtb|r?hf|uhf|pbe|pbe0|b3lyp|bp86|r2scan-3c",
            "basis": r"sto-3g|def2-[a-z0-9-]+|cc-pv[dtq]z|6-31g(?:\*{1,2})?",
            "scf": "tightscf|verytightscf",
            "dispersion": "d3|d3bj|d4",
            "irc": "irc",
            "optts": "optts",
            "freq": "freq",
            "parallel": rf"pal{_NUMBER}",
        },
        {
            "%irc": {"maxiter": _NUMBER, "direction": "both|forward|backward", "hessmode": "0"},
            "%geom": {"calc_hess": "true", "maxiter": _NUMBER},
            "%pal": {"nprocs": _NUMBER},
            "%output": {"jsonpropfile": "true|false"},
        },
    )
    combined = "optts" in words
    if (
        not {"method", "irc"} <= words.keys()
        or combined != ("freq" in words)
        or (not combined and "%geom" in blocks)
        or ("parallel" in words and "%pal" in blocks)
    ):
        raise ValueError("Expected one native IRC or OptTS Freq IRC calculation")
    options = blocks.get("%irc", {})
    return _Settings(
        combined,
        inspect.uses_xtb(template_text),
        options.get("direction", "both").lower(),
        int(options.get("maxiter", "20")),
    )


def _one(text: str, pattern: str, what: str) -> str:
    """Return one required value from the corresponding native section."""
    matches = re.findall(pattern, text, re.MULTILINE)
    if len(matches) != 1:
        raise ValueError(f"Expected one IRC {what}")
    return str(matches[0])


def _field(text: str, name: str) -> str:
    """Read the value of a dotted ORCA setting."""
    return _one(text, rf"^[ \t]*{re.escape(name)}[ \t]+\.+[ \t]+(.+)$", name).strip()


def _settings(text: str, opts: _Settings, stem: str, size: int) -> tuple[list[str], float]:
    """Cross-check the actual method, requested branches and initial displacement."""
    if (
        _field(text, "Direction") != _DIRECTIONS[opts.direction]
        or int(_field(text, "Nr. of atoms")) != size
        or int(_one(text, r"^Max\. no of cycles +MaxIter +\.+ +(\d+) *$", "iteration limit"))
        != opts.maxiter
        or _field(text, "Following Hessian mode") != "0"
        or _field(text, "Coordinate system following type") != "Cartesian"
        or _field(text, "Initial displacement type") != "Energy"
        or "Algorithm: SD (steepest descent step) plus correction" not in text
    ):
        raise ValueError("IRC direction, mode, atom count or descent settings disagree")
    hessian = _field(text, "Initial displacement Hessian type")
    if hessian == "Read":
        if not opts.combined or _field(text, "Hessian Filename") != stem + ".hess":
            raise ValueError("IRC requires the Hessian from this calculation")
    elif hessian != "Compute numerically":
        raise ValueError("Unsupported IRC Hessian source")
    scale = float(
        _one(
            text,
            r"^ +Resulting scaling factor for initial displacement along "
            r"normalized TS mode: +([\d.]+) *$",
            "mode scale",
        )
    )
    if not math.isfinite(scale) or scale <= 0:
        raise ValueError("Invalid IRC displacement scale")
    branches = ["forward", "backward"] if opts.direction == "both" else [opts.direction]
    expected = {(b, f"{stem}_IRC_{b[0].upper()}_trj.xyz") for b in branches}
    if len(branches) == 2:
        expected.add(("full IRC", stem + "_IRC_Full_trj.xyz"))
    written = re.findall(
        r"(?m)^Storing (full IRC|forward|backward) trajectory in +\.+ +(\S+)", text
    )
    if sorted(written) != sorted(expected):
        raise ValueError("IRC trajectory filenames disagree with the requested branches")
    return branches, scale


def _section(text: str, name: str) -> list[str]:
    """Read one table from the job's own plain-text .hess file."""
    header = f"${name}\n"
    if text.count(header) != 1:
        raise ValueError(f"Missing or duplicate IRC Hessian section {name}")
    rows = text.partition(header)[2].partition("\n\n")[0].strip().splitlines()
    if not rows:
        raise ValueError(f"Empty IRC Hessian section {name}")
    return rows


def _matrix(lines: list[str], size: int) -> _Array:
    """Read a square ORCA Hessian or normal-mode matrix with explicit axis labels."""
    matrix = np.empty((size, size))
    for start in range(0, size, 5):
        stop = min(start + 5, size)
        offset = (start // 5) * (size + 1)
        block = lines[offset : offset + size + 1]
        if len(block) != size + 1 or block[0].split() != [str(k) for k in range(start, stop)]:
            raise ValueError("Incomplete IRC Hessian columns")
        for i, line in enumerate(block[1:]):
            fields = line.split()
            if len(fields) != stop - start + 1 or fields[0] != str(i):
                raise ValueError("Incorrect IRC Hessian row order")
            matrix[i, start:stop] = fields[1:]
    if len(lines) != math.ceil(size / 5) * (size + 1) or not np.isfinite(matrix).all():
        raise ValueError("Invalid IRC Hessian matrix")
    return matrix


def _hessian(text: str, count: int, multiplicity: int) -> tuple[Atoms, float, _Array]:
    """Locate the sole negative-frequency mode, distinct from IRC's mode ordinal zero."""
    n = 3 * count
    sites = _section(text, "atoms")
    frequency = _section(text, "vibrational_frequencies")
    modes = _section(text, "normal_modes")
    hess = _section(text, "hessian")
    if (
        sites[0] != str(count)
        or len(sites) != count + 1
        or _section(text, "multiplicity") != [str(multiplicity)]
        or frequency[0] != str(n)
        or len(frequency) != n + 1
        or modes[0].split() != [str(n)] * 2
        or hess[0] != str(n)
        or not text.rstrip().endswith("$end")
    ):
        raise ValueError("IRC Hessian atom count, state or dimensions disagree")
    rows = [line.split() for line in sites[1:]]
    if any(
        len(row) != 5
        or not atomic_numbers.get(row[0])
        or not all(math.isfinite(float(x)) for x in row[1:])
        or float(row[1]) <= 0
        for row in rows
    ):
        raise ValueError("Invalid IRC Hessian atom rows")
    geometry = Atoms(
        [row[0] for row in rows],
        positions=np.array([row[2:] for row in rows], float) * BOHR_TO_ANGSTROM,
    )
    data = [row.split() for row in frequency[1:]]
    if any(len(row) != 2 or row[0] != str(i) for i, row in enumerate(data)):
        raise ValueError("Incorrect IRC Hessian frequency indices")
    values = np.array([row[1] for row in data], float)
    negative = np.flatnonzero(values < 0)
    if len(negative) != 1 or not np.isfinite(values).all():
        raise ValueError("IRC requires exactly one imaginary mode")
    force_constants = _matrix(hess[1:], n)
    if not np.allclose(force_constants, force_constants.T, rtol=0, atol=1e-9):
        raise ValueError("Asymmetric IRC Hessian")
    mode = _matrix(modes[1:], n)[:, negative[0]]
    norm = np.linalg.norm(mode)
    if not math.isfinite(norm) or not norm:
        raise ValueError("Missing IRC displacement vector")
    return geometry, float(_section(text, "act_energy")[0]), (mode / norm).reshape(count, 3)


def _origin(
    rendered: str,
    text: str,
    submitted: Atoms,
    charge: int,
    multiplicity: int,
    settings: _Settings,
    geometry: Atoms,
) -> NativePoint:
    """Bind a verified saddle, or the actual electronic evaluation at a supplied geometry."""
    if settings.combined:
        return verify_saddle(
            rendered=rendered,
            text=text,
            submitted=submitted,
            charge=charge,
            multiplicity=multiplicity,
        )
    output = identity.normal_output(text, allow_vibrations=True)
    prefix = output.partition(_START)[0]
    identity.require_order(prefix, "Energy+Gradient Calculation", _ENERGY, "CARTESIAN GRADIENT")
    if settings.xtb:
        # Standalone xTB prints a gradient without a coordinate table. Require
        # the same-job Hessian atom rows to agree with the submitted geometry.
        atoms = geometry.copy()
        atoms.positions[:] = [[float(f"{v:.6f}") for v in point] for point in atoms.positions]
        energy = float(
            _one(prefix, r"^FINAL SINGLE POINT ENERGY +(-?\d+\.\d+) *$", "origin energy")
        )
        forces = parse_forces_from_text(prefix, n_atoms=len(atoms))
        labels = re.findall(
            r"(?m)^ +(\d+) +([A-Z][a-z]?) +:", prefix.partition("CARTESIAN GRADIENT")[2]
        )
        if labels != [(str(i), s) for i, s in enumerate(atoms.get_chemical_symbols(), 1)]:
            raise ValueError("IRC origin gradient labels disagree with the Hessian")
        result = ParsedResult(
            tuple(atoms.get_chemical_symbols()),
            atoms.positions,
            energy,
            forces,
            terminated_normally=True,
            converged=True,
        )
        vibrations.check_xtb_state(
            prefix, result, charge, multiplicity, gradient=True, hessian=False
        )
    else:
        atoms, result = identity.scf_evaluation(
            output, charge, multiplicity, require_state=True, gradient=True
        )
    return NativePoint(result, track_rows(submitted, [atoms]), 0, "origin")


def _xyz(text: str, title: str, n: int) -> list[Atoms]:
    """Read every frame exactly once, retaining the native energy and row order."""
    lines = text.splitlines()
    if not lines or len(lines) % (n + 2):
        raise ValueError("Truncated IRC trajectory")
    frames = []
    for start in range(0, len(lines), n + 2):
        header = re.fullmatch(
            rf"Coordinates from ORCA-job {re.escape(title)} E +(-?\d+\.\d+)",
            lines[start + 1].strip(),
        )
        rows = [line.split() for line in lines[start + 2 : start + 2 + n]]
        if (
            lines[start].strip() != str(n)
            or header is None
            or any(len(row) != 4 or not atomic_numbers.get(row[0]) for row in rows)
        ):
            raise ValueError("Invalid IRC trajectory header, count or atom record")
        atoms = Atoms(
            [row[0] for row in rows], positions=[[float(v) for v in row[1:]] for row in rows]
        )
        atoms.info["energy"] = float(header[1])
        if not np.isfinite(atoms.positions).all() or not math.isfinite(atoms.info["energy"]):
            raise ValueError("Nonfinite IRC geometry or energy")
        frames.append(atoms)
    return frames


def _compare(point: NativePoint, frame: Atoms) -> None:
    """Cross-check independent endpoint and full-trajectory records at printed precision."""
    expected = Atoms(point.value.symbols, positions=point.value.positions)
    track_rows(expected, [frame])
    if abs(point.value.energy_hartree - frame.info["energy"]) > 1e-11:
        raise ValueError("IRC trajectory energies disagree")


@dataclass(frozen=True)
class _Report:
    """One iteration or summary row in the native energy and gradient units."""

    energy: float
    relative: float
    max_gradient: float
    rms_gradient: float
    origin: bool


def _table(text: str, start: int) -> list[_Report]:
    """Validate a branch (zero-based) or summary (one-based), including its TS marker."""
    label = "Iteration" if start == 0 else "Step"
    title = _one(
        text, rf"^({label} +E\(Eh\) +dE\(kcal/mol\) +max\(\|G\|\) +RMS\(G\)) *$", "energy table"
    )
    lines = text.partition(title)[2].strip().partition("\n\n")[0].splitlines()
    if start == 0:
        lines = lines[1:]
    values = []
    for i, line in enumerate(lines, start):
        data = line.split()
        if (
            len(data) not in (5, 7)
            or data[0] != str(i)
            or (len(data) == 7 and data[5:] != ["<=", "TS"])
        ):
            raise ValueError("Malformed IRC summary or iteration sequence")
        row = tuple(float(v) for v in data[1:5])
        if not all(math.isfinite(v) for v in row) or min(row[2:]) < 0:
            raise ValueError("Invalid IRC gradient or energy")
        values.append(_Report(row[0], row[1], row[2], row[3], len(data) == 7))
    return values


def _branch_table(trace: str, name: str) -> list[_Report]:
    """Check the stopping decision and its two recorded gradient tolerances."""
    title = name.upper() + " IRC"
    identity.require_order(trace, title)
    part = trace.partition(title)[2].partition("THE IRC HAS CONVERGED")[0]
    rows = _table(part, 0)
    limits = tuple(
        float(_one(trace, rf"^ +{label} +\.+ +(\S+) Eh/bohr *$", label))
        for label in ("Max\\. Gradient +TolMAXG", "RMS Gradient +TolRMSG")
    )
    printed = _one(part, r"^Convergence thresholds +(.+)$", "gradient thresholds")
    if (
        not rows
        or tuple(map(float, printed.split())) != limits
        or rows[-1].max_gradient > limits[0] + 5e-7
        or rows[-1].rms_gradient > limits[1] + 5e-7
    ):
        raise ValueError("IRC endpoint exceeds the reported gradient thresholds")
    return rows


def _initial_sign(displacement: _Array, mode: _Array, scale: float) -> int:
    """Check the signed direction regardless of the eigenvector's arbitrary phase."""
    length = float(np.linalg.norm(displacement))
    sign = 1 if (displacement * mode).sum() > 0 else -1
    # The factor is printed in bohr at four places, both frames in Å at six.
    tolerance = 5e-5 * BOHR_TO_ANGSTROM + math.sqrt(displacement.size) * 1e-6
    if abs(length - scale * BOHR_TO_ANGSTROM) > tolerance or not np.allclose(
        displacement, sign * length * mode, rtol=0, atol=3e-6
    ):
        raise ValueError("IRC initial displacement disagrees with the Hessian mode")
    return sign


def _track_branch(
    name: str, origin: NativePoint, frames: list[Atoms], mode: _Array, scale: float
) -> tuple[list[NativePoint], int]:
    """Walk outwards from the saddle, composing each new row map with previous ones."""
    root = Atoms(origin.value.symbols, positions=origin.value.positions)
    previous = root
    source = origin.rows
    points = []
    for i, frame in enumerate(frames):
        order = track_rows(previous, [previous, frame])
        source = tuple(source[j] for j in order)
        if i == 0:
            displacement = frame.positions[np.argsort(order)] - root.positions
            sign = _initial_sign(displacement, mode, scale)
        value = ParsedResult(
            tuple(frame.get_chemical_symbols()),
            frame.positions,
            frame.info["energy"],
            None,
            converged=True if i == len(frames) - 1 else None,
            terminated_normally=True,
        )
        points.append(NativePoint(value, source, 0, name))
        previous = frame
    return points, sign


def _check_summary(
    end: str, points: list[NativePoint], records: list[_Report | None], reference: float
) -> None:
    """The printed path and the branch rows must agree in native summary order."""
    identity.require_order(end, "All gradients are in Eh/Bohr.", _EXIT)
    summary = _table(end, 1)
    if len(summary) != len(points):
        raise ValueError("Incomplete IRC path summary")
    for point, record, row in zip(points, records, summary, strict=True):
        e = point.value.energy_hartree
        # ORCA 6.1.1 prints the IRC relative energies using a conversion about
        # 2.2 ppm below the library's CODATA factor, rounded to six decimals.
        relative = (e - reference) * HARTREE_TO_KCALMOL
        if (
            abs(row.energy - e) > 5.001e-7
            or row.origin != (record is None)
            or (record is not None and record != row)
            or abs(relative - row.relative) > 5.1e-7 + 2.5e-6 * abs(relative)
        ):
            raise ValueError("IRC path summary disagrees with the native points")


def verify_irc(
    *, rendered: str, text: str, out_path: Path, submitted: Atoms, charge: int, multiplicity: int
) -> NativePath:
    """Check a native Cartesian IRC and return its complete, unsorted path with source rows."""
    body, q, m, _ = identity.verified_input(text, rendered)
    template = "\n".join(body)
    opts = irc_settings(template)
    if (q, m) != (charge, multiplicity):
        raise ValueError("IRC input state disagrees with the submitted state")
    output = identity.normal_output(text, allow_vibrations=True)
    identity.require_order(output, _START, _SUMMARY, _EXIT)
    path = output.partition(_START)[2]
    trace, _, end = path.partition(_SUMMARY)
    branches, scale = _settings(trace, opts, out_path.stem, len(submitted))
    entire = len(branches) == 2
    verdicts = re.findall(
        r"(?m)^ +\*+ +(FORWARD IRC|BACKWARD IRC|THE IRC HAS CONVERGED) +\*+ *$", trace
    )
    expected = [
        item
        for direction in branches
        for item in (direction.upper() + " IRC", "THE IRC HAS CONVERGED")
    ]
    if verdicts != expected or "STOPPING IRC RUN" in trace:
        raise ValueError("IRC did not converge in every requested direction")
    files: dict[str, str] = {}

    def read(suffix: str) -> str:
        """Pin and decode the same bytes from the expected job's own sidecar."""
        name = out_path.stem + suffix
        data = out_path.with_name(name).read_bytes()
        files[name] = hashlib.sha256(data).hexdigest()
        return data.decode()

    atoms, energy, mode = _hessian(read(".hess"), len(submitted), multiplicity)
    origin = _origin(rendered, text, submitted, charge, multiplicity, opts, atoms)
    root = Atoms(origin.value.symbols, positions=origin.value.positions)
    delta = atoms.positions - root.positions
    # xTB can center the Hessian by a common translation in a combined job.
    if (
        not np.array_equal(atoms.numbers, root.numbers)
        or not np.allclose(delta - delta[0], 0, rtol=0, atol=1.01e-6)
        or not math.isfinite(energy)
        or abs(energy - origin.value.energy_hartree) > 5.001e-7
    ):
        raise ValueError("IRC Hessian is from another geometry, order or evaluation")
    branch_points: dict[str, list[NativePoint]] = {}
    reports: dict[str, list[_Report]] = {}
    signs = []
    for name in branches:
        letter = name[0].upper()
        label = f"_IRC_{letter}"
        frames = _xyz(read(label + "_trj.xyz"), out_path.stem + label, len(root))
        rows = _branch_table(trace, name)
        if len(rows) != len(frames) or len(rows) > opts.maxiter:
            raise ValueError("Incomplete IRC branch or iteration count mismatch")
        points, sign = _track_branch(name, origin, frames, mode, scale)
        signs.append(sign)
        endpoint = _xyz(read(label + ".xyz"), out_path.stem + label, len(root))
        if len(endpoint) != 1:
            raise ValueError("Expected a single IRC endpoint")
        _compare(points[-1], endpoint[0])
        branch_points[name] = points
        reports[name] = rows
    if entire and signs[0] == signs[1]:
        raise ValueError("The two IRC directions follow the same sign of the mode")
    points = [replace(origin, branch="origin")]
    records: list[_Report | None] = [None]
    if entire:
        points[:0] = reversed(branch_points["backward"])
        records[:0] = reversed(reports["backward"])
    points.extend(branch_points[branches[0]])
    records.extend(reports[branches[0]])
    _check_summary(end, points, records, origin.value.energy_hartree)
    if entire:
        full = _xyz(read("_IRC_Full_trj.xyz"), out_path.stem + "_IRC_Full", len(root))
        if len(full) != len(points):
            raise ValueError("Incomplete full IRC trajectory")
        for point, frame in zip(points, full, strict=True):
            _compare(point, frame)
    observed = {
        p.name
        for p, _ in io.tree_entries(out_path.parent)
        if p.name.startswith(out_path.stem + "_IRC_") and p.suffix == ".xyz"
    }
    if observed != set(files) - {out_path.stem + ".hess"}:
        raise ValueError("Unexpected IRC sidecars")
    return NativePath(
        points=tuple(replace(point, ordinal=i) for i, point in enumerate(points, 1)),
        sidecars=tuple(sorted(files.items())),
        mode_index=0,
        metric="cartesian",
    )
