"""Verify ordered, fixed-end ORCA 6.1.1 xTB bands and optional TS refinement.

The final MEP trajectory contains current coordinates but can carry energies
from the preceding iteration. Only the converged path summary supplies band
energies. A refined saddle is an independent evaluation outside that band.
"""

from __future__ import annotations

import hashlib
import json
import math
import posixpath
import re
from pathlib import Path, PurePosixPath
from typing import Any

import numpy as np
from ase import Atoms
from ase.data import atomic_numbers

from chemrefine import io
from chemrefine.correspondence import track_rows
from chemrefine.engines.api import NativePath, NativePoint, ParsedResult
from chemrefine.engines.orca import inspect
from chemrefine.engines.orca.output import forces, identity, vibrations
from chemrefine.quantities import BOHR_TO_ANGSTROM, HARTREE_TO_KCALMOL

_EXIT = "ORCA TERMINATED NORMALLY"
_FINAL = "FINAL ENERGY EVALUATION AT THE STATIONARY POINT"
_DISTANCE = "Straight line distance between images along the path:"
_FILE = re.compile(r'(?i)(\bneb_end_xyzfile\s+)"([^"\n]+)"')
_TS = "THE TS OPTIMIZATION HAS CONVERGED"
_IMAGE_ENERGY = 5.0001e-6  # E(Eh) has five places, sidecar references have twelve.


def _one(text: str, pattern: str) -> str:
    """Require exactly one value of a native field in its section."""
    values = re.findall(pattern, text, re.MULTILINE)
    if len(values) != 1:
        raise ValueError(f"Expected one ORCA band field matching {pattern}")
    return str(values[0])


def _request(text: str) -> tuple[list[str], int, int, str]:
    """Allow relocation as a unit, keeping the product relative to the input geometry."""
    body, charge, mult, name = identity.input_identity(text)
    root = str(PurePosixPath(text.rstrip().split()[-1]).parent)

    def relative(match: re.Match[str]) -> str:
        return f'{match[1]}"{posixpath.relpath(match[2], root)}"'

    return [_FILE.sub(relative, line) for line in body], charge, mult, name


def _atoms(rows: list[str]) -> Atoms:
    """Parse exactly one native angstrom table, rejecting incomplete or dummy rows."""
    fields = [row.split() for row in rows]
    if not fields or any(len(row) != 4 or not atomic_numbers.get(row[0]) for row in fields):
        raise ValueError("Invalid ORCA band coordinate row")
    xyz = np.array([row[1:] for row in fields], dtype=float)
    if not np.isfinite(xyz).all() or len(set(map(tuple, xyz))) != len(xyz):
        raise ValueError("Non-finite or coincident band coordinates")
    return Atoms([row[0] for row in fields], positions=xyz)


def _printed(text: str, heading: str) -> Atoms:
    """Read the named coordinate block from the main output."""
    block = _one(text, rf"^ +{heading} \(ANGSTROEM\) *\n-+\n((?:[^\n]+\n)+)")
    return _atoms(block.splitlines())


def _trajectory(data: bytes, name: str, size: int, count: int) -> list[tuple[Atoms, float]]:
    """Check every frame of a named trajectory without skipping broken rows."""
    lines = data.decode().splitlines()
    if not count or len(lines) != count * (size + 2):
        raise ValueError(f"Wrong number of frames in {name}")
    header = re.compile(rf"Coordinates from ORCA-job {re.escape(name)} E +(-?\d+\.\d{{12}})")
    frames = []
    for i in range(0, len(lines), size + 2):
        match = header.fullmatch(lines[i + 1].strip())
        if lines[i].strip() != str(size) or not match or not math.isfinite(float(match[1])):
            raise ValueError(f"Invalid band XYZ count, name or energy for {name}")
        frames.append((_atoms(lines[i + 2 : i + size + 2]), float(match[1])))
    return frames


def _properties(data: bytes, charge: int, multiplicity: int, size: int) -> list[Any]:
    """Verify the effective state, which a standalone band log omits."""
    prop = json.loads(data)
    info = prop["Calculation_Info"]
    status = prop["Calculation_Status"]
    state = (info["Charge"], info["Mult"], info["NumOfAtoms"])
    if (
        any(type(value) is not int for value in state)
        or state != (charge, multiplicity, size)
        or status["Status"] != "NORMAL TERMINATION"
        or status["progName"] != "orca"
        or status["version"] != "6.1.1"
        or not isinstance(prop["Geometries"], list)
    ):
        raise ValueError("Inconsistent ORCA band state, inventory or completion")
    return list(prop["Geometries"])


def _settings(
    text: str, stem: str, request: inspect.BandSettings, size: int, climbing: bool
) -> int:
    """Accept the unmodified ends and Cartesian path convention verified here."""
    count = int(_one(text, r"^Number of images \(incl. end points\) +\.+ +(\d+)"))
    intermediate = re.findall(r"(?m)^Number of intermediate images +\.+ +(\d+)", text)
    if (
        count < 3
        or request.nimages not in (None, count - 2)
        or intermediate != [str(count - 2)] * 2
        or _one(text, r"^Number of atoms +\.+ +(\d+)") != str(size)
        or _one(text, r"^Optimization of end points before NEB +\.+ +(\S+)") != "NO"
        or _one(text, r"^Free endpoints +\.+ +(\S+)") != "off"
        or _one(text, r"^Initial path via TS guess +\.+ +(\S+)") != "off"
        or _one(text, r"^Center fixed to origin +\.+ +(\S+)") != "true"
        or _one(text, r"^Minimization of RMSD: Translation type +\.+ +(\S+)") != "centroid"
        or _one(text, r"^Minimization of RMSD: Rotation +\.+ +(\S+)") != "always"
        or _one(text, r"^Method type +\.+ +(.+)$").strip()
        != ("climbing image" if climbing else "regular")
        or _one(text, r"^Current trajectory will be written to +\.+ +(\S+)")
        != f"{stem}_MEP_trj.xyz"
    ):
        raise ValueError("Inconsistent band size, method, alignment, file or endpoint settings")
    criteria = re.findall(
        r"(?m)^ +(RMS|MAX)\(\|?(Fp|FCI)\|?\) +(\d+\.\d+) +(\d+\.\d+) +(\w+) *$", text
    )
    terms = ["Fp", "FCI"] if climbing else ["Fp"]
    if [(a, b) for a, b, *_ in criteria] != [
        (key, term) for term in terms for key in ("RMS", "MAX")
    ] or any(
        verdict != "YES" or not 0 <= float(value) <= float(limit) < math.inf
        for _, _, value, limit, verdict in criteria
    ):
        raise ValueError("Incomplete or failed NEB convergence thresholds")
    return count


def _summary(text: str, count: int, flag: str) -> tuple[list[list[str]], int]:
    """Preserve each printed ordinal, cumulative distance and converged image energy."""
    header = "Image Dist.(Ang.) E(Eh) dE(kcal/mol) max(|Fp|) RMS(Fp)"
    section = text.partition(_DISTANCE)[0]
    start = _one(section, r"^Image Dist\..+$")
    if " ".join(start.split()) != header:
        raise ValueError("Unexpected band summary units")
    table = [s.split() for s in section.partition(start)[2].splitlines() if s.strip()]
    if len(table) != count:
        raise ValueError("Incomplete band summary")
    marked = []
    for i, row in enumerate(table):
        if (
            len(row) not in (6, 8)
            or row[0] != str(i)
            or not all(math.isfinite(float(x)) for x in row[1:6])
            or row[6:] not in ([], ["<=", flag])
            or (i and float(row[1]) <= float(table[i - 1][1]))
        ):
            raise ValueError(f"Invalid band summary image {i}")
        if row[6:]:
            marked.append(i)
        # The two absolute energies are printed to five places, dE to two.
        delta = (float(row[2]) - float(table[0][2])) * HARTREE_TO_KCALMOL
        if abs(delta - float(row[3])) > 0.005 + 1e-5 * HARTREE_TO_KCALMOL:
            raise ValueError("Band image energy conflicts with its relative energy")
    if len(marked) != 1 or not 0 < marked[0] < count - 1:
        raise ValueError(f"Expected exactly one interior {flag} marker")
    return table, marked[0]


def _band(
    text: str,
    submitted: Atoms,
    product: Atoms,
    table: list[list[str]],
    trajectory: bytes,
    stem: str,
) -> tuple[NativePoint, ...]:
    """Verify both anchors, bounded intervening row maps and independent step distances."""
    start = _printed(text, "REACTANT")
    end = _printed(text, "PRODUCT")
    anchor = track_rows(submitted, [start])
    if anchor != track_rows(product, [end]):
        raise ValueError("Inconsistent row order in the printed band endpoints")
    frames = _trajectory(trajectory, f"{stem}_MEP", len(start), len(table))
    # Endpoint energies are evaluated once. Unlike the interior header
    # energies they can be checked against the fixed-end report directly.
    ends = re.findall(r"(?m)^ +E +\.+ +(-?\d+\.\d{6}) Eh *$", text)
    if len(ends) != 2 or any(
        abs(float(native) - frames[i][1]) > 5.001e-7
        or abs(float(table[i][2]) - frames[i][1]) > _IMAGE_ENERGY
        for native, i in zip(ends, (0, -1), strict=True)
    ):
        raise ValueError("Inconsistent fixed endpoint energies")
    edges = re.findall(r"(?m)^ +D\( *(\d+)- *(\d+)\) = +([\d.]+) Ang\. *$", text)
    if len(edges) != len(table) - 1:
        raise ValueError("Missing inter-image band distances")
    # The engine translates to the centroid and minimizes endpoint RMSD. Use
    # the *given* indexed correspondence for a proper rotation, never search
    # over atom permutations to force an endpoint to fit.
    start.positions -= start.positions.mean(axis=0)
    end.positions -= end.positions.mean(axis=0)
    u, _, vt = np.linalg.svd(end.positions.T @ start.positions)
    rotation = u @ np.diag([1.0, 1.0, np.linalg.det(u @ vt)]) @ vt
    rows = anchor
    previous = start
    distance = 0.0
    points = []
    # Bound error in the 3N-dimensional distance between two six-place tables.
    tolerance = math.sqrt(3 * len(start)) * 1e-6
    for i, ((image, _), row) in enumerate(zip(frames, table, strict=True)):
        local = track_rows(previous, (previous, image)) if i else track_rows(previous, [image])
        ordered = image.positions[np.argsort(local)]
        if i:
            gap = float(np.linalg.norm(ordered - previous.positions))
            a, b, length = edges[i - 1]
            if (int(a), int(b)) != (i - 1, i) or abs(gap - float(length)) > 5e-5 + tolerance:
                raise ValueError(f"Invalid band step distance at image {i}")
            distance += gap
        if abs(float(row[1]) - distance) > 0.0005 + i * tolerance:
            raise ValueError(f"Invalid cumulative band distance at image {i}")
        rows = tuple(rows[j] for j in local)
        image.positions.setflags(write=False)
        value = ParsedResult(
            tuple(image.get_chemical_symbols()),
            image.positions,
            float(row[2]),
            None,
            terminated_normally=True,
        )
        points.append(
            NativePoint(
                value,
                rows,
                i,
                branch="band",
                coordinate=float(row[1]),
                unit="angstrom",
                marker=row[7] if len(row) == 8 else None,
            )
        )
        previous = image
    final = previous.positions[np.argsort(rows)]
    if not np.allclose(final, (end.positions @ rotation)[np.argsort(anchor)], atol=2e-6, rtol=0):
        raise ValueError("Final band endpoint disagrees with the aligned product")
    return tuple(points)


def _check_geometry(record: Any, atoms: Atoms, energy: float) -> None:
    """Cross-check a TS trajectory row against independently saved atomic units."""
    geometry = record["Geometry"]
    coords = geometry["Coordinates"]
    rows = coords["Cartesians"]
    data = record["Single_Point_Data"]
    if (
        geometry["NAtoms"] != len(atoms)
        or geometry["NGhostAtoms"] != 0
        or coords["Units"] != "a.u."
        or coords["Type"] != "Cartesians"
        or [row[0] for row in rows] != atoms.get_chemical_symbols()
        or any(len(row) != 4 for row in rows)
        # The live 6.1.1 NEB-TS XYZ/property pair uses 0.5291772083 Å/bohr,
        # about 4.92 parts per billion below our CODATA conversion. Bound
        # that scale difference separately from six-place XYZ rounding.
        or not np.allclose(
            np.array([r[1:] for r in rows], dtype=float) * BOHR_TO_ANGSTROM,
            atoms.positions,
            atol=5.001e-7,
            rtol=5e-9,
        )
        or data["Converged"] is not True
        or data["FinalEnergy"] != energy
    ):
        raise ValueError("TS trajectory disagrees with the native property record")


def _ts_evaluation(
    block: str, atoms: Atoms, energy: float, charge: int, mult: int, *, first: bool, final: bool
) -> None:
    """Check each printed gradient and avoid attaching it to a subsequent geometry."""
    if "CARTESIAN COORDINATES (ANGSTROEM)" in block:
        printed, parsed = vibrations.xtb_evaluation(
            block, charge, mult, gradient=not final, hessian=False
        )
        if printed != atoms or parsed.energy_hartree != energy:
            raise ValueError("Printed TS evaluation disagrees with the trajectory")
        return
    # Native 6.1.1 omits the first and final Cartesian tables in this route.
    if not (first or final):
        raise ValueError("Missing intermediate TS Cartesian table")
    symbols = tuple(atoms.get_chemical_symbols())
    gradient = None
    if first:
        gradient = forces.parse_forces_from_text(block, n_atoms=len(atoms))
        labels = re.findall(
            r"(?m)^ +(\d+) +([A-Z][a-z]?) +:", block.partition("CARTESIAN GRADIENT")[2]
        )
        if labels != [(str(i), s) for i, s in enumerate(symbols, 1)]:
            raise ValueError("Incorrect TS gradient row labels")
    value = ParsedResult(symbols, atoms.positions, energy, gradient)
    vibrations.check_xtb_state(block, value, charge, mult, gradient=first, hessian=False)


def _saddle(
    text: str,
    stem: str,
    charge: int,
    mult: int,
    peak: NativePoint,
    climb_energy: float,
    table: list[list[str]],
    evidence: list[Any],
    trajectory: bytes,
    result: bytes,
) -> NativePoint:
    """Bind the distinct saddle through its climbing image and all refinement cycles."""
    identity.require_order(
        text,
        "THE OPTIMIZATION HAS CONVERGED",
        _FINAL,
        "OPTIMIZATION RUN DONE",
        _TS,
        "PATH SUMMARY FOR NEB-TS",
        _EXIT,
    )
    before, _, terminal = text.partition(_FINAL)
    parts = re.split(r"(?m)^ +\* +GEOMETRY OPTIMIZATION CYCLE +(\d+) +\* *$", before)
    count = int(_one(terminal, r"\(AFTER +(\d+) CYCLES?\)"))
    if (
        not count
        or count != before.count("GEOMETRY OPTIMIZATION CYCLE")
        or parts[1::2] != [str(i) for i in range(1, count + 1)]
        or len(evidence) != count + 1
        or not identity.converged(text)
    ):
        raise ValueError("Incomplete NEB-TS refinement")
    size = len(peak.rows)
    frames = _trajectory(trajectory, stem, size, count + 1)
    if frames[0][1] != climb_energy:
        raise ValueError("TS refinement does not start at the climbing image energy")
    for i, (block, (atoms, energy), record) in enumerate(
        zip([*parts[2::2], terminal], frames, evidence, strict=True)
    ):
        _check_geometry(record, atoms, energy)
        _ts_evaluation(block, atoms, energy, charge, mult, first=i == 0, final=i == count)

    ((geometry, energy),) = _trajectory(result, stem, size, 1)
    if frames[-1][1] != energy:
        raise ValueError("Final NEB-TS energy disagrees with the refinement trajectory")
    # The terminal summary repeats the band (without distances), inserting
    # exactly one TS entry. It is not an additional band image.
    section = terminal.partition("PATH SUMMARY FOR NEB-TS")[2].partition("STATISTICS")[0]
    rows = [s.split() for s in section.splitlines() if re.match(r"^ +(?:\d+|TS) +", s)]
    ts = [row for row in rows if row[0] == "TS"]
    if (
        [row for row in rows if row[0] != "TS"] != [[r[0], *r[2:]] for r in table]
        or len(ts) != 1
        or len(ts[0]) != 7
        or ts[0][-2:] != ["<=", "TS"]
        or not math.isclose(float(ts[0][1]), energy, abs_tol=_IMAGE_ENERGY, rel_tol=0)
        or not all(math.isfinite(float(v)) for v in ts[0][2:5])
        or abs((energy - float(table[0][2])) * HARTREE_TO_KCALMOL - float(ts[0][2]))
        > 0.005 + _IMAGE_ENERGY * HARTREE_TO_KCALMOL
    ):
        raise ValueError("Invalid final NEB-TS path summary")
    anchor = Atoms(peak.value.symbols, positions=peak.value.positions)
    mapped = track_rows(anchor, [a for a, _ in frames])
    transfer = track_rows(frames[-1][0], [geometry])
    source = tuple(peak.rows[mapped[i]] for i in transfer)
    geometry.positions.setflags(write=False)
    value = ParsedResult(
        tuple(geometry.get_chemical_symbols()),
        geometry.positions,
        energy,
        None,
        converged=True,
        terminated_normally=True,
    )
    return NativePoint(value, source, peak.ordinal, branch="saddle")


def verify_band(
    *,
    rendered: str,
    text: str,
    out_path: Path,
    submitted: Atoms,
    product: Atoms,
    charge: int,
    multiplicity: int,
) -> NativePath:
    """Verify one regular, climbing-image or TS-refining band with fixed mapped ends.

    The endpoint convention is the supplied row correspondence. Every interior
    association additionally requires bounded, unique motion between adjacent
    images. The optimizer's reaction coordinate is a Cartesian distance in Å,
    not physical time. A TS entry is a saddle candidate, not frequency evidence.
    """
    echo = identity.input_echo(text)
    if not echo or _request(echo) != _request(rendered):
        raise ValueError("Missing or inconsistent ORCA band input echo")
    body, q, m, _ = identity.input_identity(echo)
    request = inspect.band_settings("\n".join(body))
    stem = out_path.stem
    if (
        (q, m) != (charge, multiplicity)
        or submitted.get_chemical_symbols() != product.get_chemical_symbols()
        or _one(text, r"^ +Program Version +(\S+)") != "6.1.1"
        or PurePosixPath(_one(text, r"^NAME = (.+)$")).name != f"{stem}.inp"
        or _one(text, r"^The coordinates will be read from file: +(.+)$").strip()
        != echo.rstrip().split()[-1]
        or text.count("Your calculation utilizes the semiempirical GFN2-xTB method") != 1
    ):
        raise ValueError("Inconsistent ORCA band job, state or element order")
    output = identity.normal_output(text)
    identity.require_order(
        output,
        "Nudged Elastic Band Calculation",
        "REACTANT (ANGSTROEM)",
        "PRODUCT (ANGSTROEM)",
        "NEB settings",
        "THE NEB OPTIMIZATION HAS CONVERGED",
        "Image Dist.(Ang.)",
        _DISTANCE,
        _EXIT,
    )
    refinement = request.kind == "neb-ts"
    if refinement != (_TS in output):
        raise ValueError("Missing or unexpected NEB-TS refinement")
    band = output.partition("TS OPTIMIZATION ")[0]
    climbing = request.kind != "neb"
    flag = "CI" if climbing else "HEI"
    size = len(submitted)
    count = _settings(band, stem, request, size, climbing)
    table, index = _summary(band, count, flag)

    files = []

    def read(suffix: str) -> bytes:
        """Hash the same bytes used for verification, independent of tree location."""
        file = out_path.with_name(stem + suffix)
        if not io.file_there(file):
            raise ValueError(f"Missing ORCA band sidecar {file.name}")
        data = file.read_bytes()
        files.append((file.name, hashlib.sha256(data).hexdigest()))
        return data

    points = _band(band, submitted, product, table, read("_MEP_trj.xyz"), stem)
    peak = points[index]
    title = "Climbing image" if climbing else "Highest energy image"
    heading = "SADDLE POINT" if climbing else "HIGHEST ENERGY IMAGE"
    marker = f"_NEB-{flag}_converged"
    ((image, energy),) = _trajectory(read(marker + ".xyz"), stem + marker, size, 1)
    logged = float(_one(band, r"^Energy +\.+ +(-?\d+\.\d+) Eh"))
    observed = Atoms(peak.value.symbols, positions=peak.value.positions)
    track_rows(observed, [_printed(band, heading)])
    track_rows(observed, [image])
    if (
        int(_one(band, rf"^{title} +\.+ +(\d+)")) != index
        or abs(energy - logged) > 5.01e-9
        or abs(energy - peak.value.energy_hartree) > _IMAGE_ENERGY
    ):
        raise ValueError("Inconsistent highest or climbing image evidence")
    saddle = None
    try:
        evidence = _properties(read(".property.json"), charge, multiplicity, size)
        if refinement:
            value = read("_NEB-TS_converged.xyz")
            if value != read(".xyz"):
                raise ValueError("Conflicting converged NEB-TS files")
            saddle = _saddle(
                output,
                stem,
                charge,
                multiplicity,
                peak,
                energy,
                table,
                evidence,
                read("_trj.xyz"),
                value,
            )
        elif evidence:
            raise ValueError("Unexpected refinement in the band property file")
    except (KeyError, IndexError, TypeError) as exc:
        raise ValueError("Malformed ORCA band property record") from exc
    return NativePath(points=points, sidecars=tuple(files), saddle=saddle, metric="cartesian")
