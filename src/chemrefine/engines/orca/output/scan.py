"""Trace a native one-coordinate ORCA relaxed scan through every constrained cycle."""

from __future__ import annotations

import math
import re
from dataclasses import dataclass

from ase import Atoms

from chemrefine.engines.api import NativePath, NativePoint, ParsedResult
from chemrefine.engines.orca import inspect
from chemrefine.engines.orca.output import identity, vibrations

_NUMBER = r"[+-]?(?:[0-9]+(?:\.[0-9]*)?|\.[0-9]+)"
_REQUEST = re.compile(
    rf"(?i)(?<!\S)%geom\s+(?:MaxIter\s+([1-9]\d*)\s+)?"
    rf"scan\s+([BAD])\s+((?:[0-9]+\s+){{1,3}}[0-9]+)\s*=\s*"
    rf"({_NUMBER})\s*,\s*({_NUMBER})\s*,\s*([1-9]\d*)\s+end\s+"
    r"(?:MaxIter\s+([1-9]\d*)\s+)?end(?=\s|$)"
)
_AUXILIARY = re.compile(
    r"(?i)(?<!\S)%(?:pal\s+nprocs\s+[1-9]\d*\s+end|maxcore\s+[1-9]\d*|"
    r"output\s+jsonpropfile\s+(?:true|false)\s+end)(?=\s|$)"
)
_COORDINATES = "CARTESIAN COORDINATES (ANGSTROEM)"
_CONVERGED = "THE OPTIMIZATION HAS CONVERGED"
_FINAL = "FINAL ENERGY EVALUATION AT THE STATIONARY POINT"
_STEP = "RELAXED SURFACE SCAN STEP"
_COMPLETE = "RELAXED SURFACE SCAN DONE"
_SUMMARY = "The Calculated Surface using the 'Actual Energy'"
_EARLY = "ScanTS option: We are already beyond the maximum"
_TYPES = {"B": "Bond", "A": "Angle", "D": "Dihedral"}
_HEADER = r"(Bond|Angle|Dihedral) +\(([\d, ]+)\) *:"
_RANGE = re.compile(
    rf"(?m)^ +{_HEADER} +range= +({_NUMBER}) +\.\. +({_NUMBER}) +steps += +(\d+) *$"
)
_TARGET = re.compile(rf"(?m)^ +\* +{_HEADER} +({_NUMBER}) +\* *$")


@dataclass(frozen=True)
class ScanSettings:
    """One linear grid over zero-based submitted indices in the user's original order."""

    kind: str
    atoms: tuple[int, ...]
    start: float
    stop: float
    count: int
    scan_ts: bool


def scan_settings(template_text: str) -> ScanSettings:
    """Require exactly one explicit B, A or D grid for Opt or ScanTS."""
    text = re.sub(r"#[^\n]*", "", template_text)
    words = " ".join(re.findall(r"(?m)^[ \t]*!([^\n]*)", text)).lower().split()
    controls = [
        w for w in words if re.fullmatch(r"(?:sloppy|loose|normal|verytight|tight)?opt|scants", w)
    ]
    body = re.sub(r"(?m)^[ \t]*!.*$", "", text)
    request = _REQUEST.search(body)
    if (
        not request
        or len(controls) != 1
        or (request[1] and request[7])
        or _AUXILIARY.sub("", _REQUEST.sub(" ", body, count=1)).strip()
    ):
        raise ValueError("Expected one ORCA Opt or ScanTS with an explicit B, A or D scan")
    # Check remaining keywords without letting the scan block hide a conflicting
    # operation. Supported xTB methods have their own state and convergence reader.
    keywords = [
        "opt" if w == "scants" else w for w in words if w not in {"xtb", "xtb2", "gfn2-xtb"}
    ]
    inspect.scientific_kind("! " + " ".join(keywords))
    kind = request[2].upper()
    atoms = tuple(map(int, request[3].split()))
    start, stop, count = float(request[4]), float(request[5]), int(request[6])
    if len(atoms) != {"B": 2, "A": 3, "D": 4}[kind] or len(set(atoms)) != len(atoms):
        raise ValueError("Expected distinct atom indices for the scanned coordinate")
    if (
        not 2 <= count <= 2_147_483_647
        or not math.isfinite(stop - start)
        or abs(stop - start) / (count - 1) < 1e-8
        or (kind == "B" and min(start, stop) <= 0)
        or (kind == "A" and not (min(start, stop) > 0 and max(start, stop) <= 180))
    ):
        raise ValueError("Invalid ORCA scan range or point count")
    return ScanSettings(kind, atoms, start, stop, count, controls[0] == "scants")


def _axis(settings: ScanSettings, match: re.Match[str]) -> bool:
    """ORCA can print a coordinate backwards, including a reversed dihedral."""
    atoms = tuple(int(s) for s in match[2].split(","))
    return match[1] == _TYPES[settings.kind] and atoms in (settings.atoms, settings.atoms[::-1])


def _geometry(
    settings: ScanSettings, atoms: Atoms, rows: tuple[int, ...], target: float, block: str
) -> float:
    """Measure the realized coordinate on the mapped terminal Cartesian geometry."""
    indices = tuple(rows.index(i) for i in settings.atoms)
    expected = target
    if settings.kind == "B":
        value = atoms.get_distance(*indices)
    elif settings.kind == "A":
        value = atoms.get_angle(*indices)
        # Near linearity ORCA sometimes imposes two orthogonal linear bends
        # instead of a single angle. Combining the two equal half-angle slopes
        # gives a different Cartesian angle. Retain it separately from the grid.
        constrained = block.split(_CONVERGED)[1].partition(_FINAL)[0]
        bends = re.findall(r"(?m)^ +\d+\. L\(([^)]+)\) +.*? +C *$", constrained)
        if bends:
            parts = [tuple(map(int, re.findall(r"\d+", bend))) for bend in bends]
            if [p[-1:] for p in parts] != [(1,), (2,)] or any(
                p[:-1] not in (settings.atoms, settings.atoms[::-1]) for p in parts
            ):
                raise ValueError("Unmatched linear bends in ORCA angle scan")
            slope = math.tan(math.radians(180 - target) / 2)
            expected = 180 - 2 * math.degrees(math.atan(math.sqrt(2) * slope))
    else:
        # Report the periodic representative nearest the user-specified target.
        try:
            value = target + math.remainder(atoms.get_dihedral(*indices) - target, 360.0)
        except ZeroDivisionError as exc:
            raise ValueError("Undefined scan dihedral at collinear atoms") from exc
    # Allow finite constraint convergence and six-decimal Cartesian printout.
    tolerance = 1e-5 if settings.kind == "B" else 0.01
    if not math.isclose(value, expected, rel_tol=0, abs_tol=tolerance):
        raise ValueError("Realized scan coordinate disagrees with the ORCA target")
    # Check at full precision, then retain the scan table's eight decimal
    # places. Equivalent trigonometric implementations can differ in the last
    # bit when a project moves between machines or NumPy releases.
    return round(float(value), 8)


def _point(
    block: str, previous: Atoms, charge: int, multiplicity: int, xtb: bool
) -> tuple[Atoms, ParsedResult, tuple[int, ...]]:
    """Validate all cycles and the stationary evaluation for one constrained point."""
    starts = identity.cycle_boundaries(
        block, opening="Geometry optimization settings:", closing="Storing optimized geometry in "
    )
    if not identity.converged(block):
        raise ValueError("A constrained optimization failed to converge")
    # The first table is already constrained. Include the actual submitted
    # geometry (or previous scan point) as the first observation of motion.
    atoms, parsed, rows = vibrations.evaluate_cycles(
        block,
        starts,
        previous,
        charge,
        multiplicity,
        xtb=xtb,
        saddle=False,
        optimized=True,
        frequencies=False,
        constrained=True,
    )
    # The ordinary PES cache stores the terminal geometry and energy only.
    value = ParsedResult(
        symbols=parsed.symbols,
        positions=parsed.positions,
        energy_hartree=parsed.energy_hartree,
        forces_ev_per_a=None,
        converged=True,
        terminated_normally=True,
    )
    return atoms, value, rows


def scan_points(
    *,
    settings: ScanSettings,
    output: str,
    submitted: Atoms,
    charge: int,
    multiplicity: int,
    xtb: bool,
) -> tuple[NativePoint, ...]:
    """Read the scan portion of an echo- and termination-checked Opt or ScanTS log."""
    identity.require_order(
        output,
        "There is 1 parameter to be scanned.",
        _COMPLETE,
        "RELAXED SURFACE SCAN RESULTS",
        _SUMMARY,
        "ORCA TERMINATED NORMALLY",
    )
    prefix, _, summary = output.partition(_COMPLETE)
    blocks = re.split(rf"(?m)^ *\* +{_STEP} +(\d+) +\* *$", prefix)
    header = blocks[0]
    ranges = list(_RANGE.finditer(header))
    if (
        not re.search(r"(?m)^ *\* +Relaxed Surface Scan +\* *$", header)
        or max(settings.atoms) >= len(submitted)
        or len(ranges) != 1
        or not _axis(settings, ranges[0])
        or abs(float(ranges[0][3]) - settings.start) > 5.01e-9
        or abs(float(ranges[0][4]) - settings.stop) > 5.01e-9
        or int(ranges[0][5]) != settings.count
        or re.findall(r"There will be +(\d+) constrained geometry optimizations\.", header)
        != [str(settings.count)]
    ):
        raise ValueError("ORCA scan definition disagrees with the request")
    table = summary.split(_SUMMARY)[1].strip().partition("\n\n")[0].splitlines()
    early = settings.scan_ts and _EARLY in blocks[-1]
    if (
        len(blocks) != 2 * len(table) + 1
        or output.count(_STEP) != len(table)
        or (len(table) != settings.count and not (early and 3 <= len(table) < settings.count))
        or _COORDINATES in header
        or (not settings.scan_ts and (_COORDINATES in summary or _EARLY in prefix))
    ):
        raise ValueError("Incomplete or extended ORCA scan sequence")
    previous = submitted
    rows = tuple(range(len(submitted)))
    points = []
    for ordinal, line in enumerate(table, 1):
        block = blocks[2 * ordinal]
        target = settings.start + (ordinal - 1) / (settings.count - 1) * (
            settings.stop - settings.start
        )
        targets = list(_TARGET.finditer(block))
        if (
            int(blocks[2 * ordinal - 1]) != ordinal
            or len(targets) != 1
            or re.findall(
                r"(?m)^Storing optimized geometry in .+\.0*(\d+)\.xyz \.\.\. done *$", block
            )
            != [str(ordinal)]
            or not _axis(settings, targets[0])
            or abs(float(targets[0][3]) - target) > 5.01e-9
        ):
            raise ValueError("Incorrect ORCA scan point number, coordinate or target")
        previous, value, order = _point(block, previous, charge, multiplicity, xtb)
        rows = tuple(rows[j] for j in order)
        coordinate = _geometry(settings, previous, rows, target, block)
        entries = line.split()
        if len(entries) != 2 or not all(
            math.isclose(float(s), x, rel_tol=0, abs_tol=5.01e-9)
            for s, x in zip(entries, (target, value.energy_hartree), strict=True)
        ):
            raise ValueError("ORCA scan summary differs from the verified target or energy")
        points.append(
            NativePoint(
                value=value,
                rows=rows,
                ordinal=ordinal,
                coordinate=coordinate,
                target=target,
                unit="angstrom" if settings.kind == "B" else "degree",
                atoms=settings.atoms,
            )
        )
    if early and points[-1].value.energy_hartree >= points[-2].value.energy_hartree:
        raise ValueError("ScanTS early stop lacks a descending energy step")
    return tuple(points)


def verify_scan(
    *, rendered: str, text: str, submitted: Atoms, charge: int, multiplicity: int
) -> NativePath:
    """Verify a complete one-dimensional PES scan and preserve its native order."""
    body, q, m, _ = identity.verified_input(text, rendered)
    template = "\n".join(body)
    settings = scan_settings(template)
    if settings.scan_ts or (q, m) != (charge, multiplicity):
        raise ValueError("Expected one matching ORCA relaxed scan and state")
    return NativePath(
        points=scan_points(
            settings=settings,
            output=identity.normal_output(text),
            submitted=submitted,
            charge=charge,
            multiplicity=multiplicity,
            xtb=inspect.uses_xtb(template),
        )
    )
