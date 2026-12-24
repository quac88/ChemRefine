"""Verify atom correspondence for an opt-in fixed-geometry ORCA EnGrad calculation.

The general output reader accepts the last usable evaluation from a multi-step job. To
transfer atom identities we require stronger evidence, including the row labels that
the usual numerical gradient reader discards. This module never changes the reader.
"""

from __future__ import annotations

import math
import re
from pathlib import PurePosixPath

import numpy as np
from ase import Atoms

from chemrefine.engines.orca.inspect import is_single_gradient
from chemrefine.engines.orca.output import parse_dft_from_text
from chemrefine.errors import OutputParseError
from chemrefine.quantities import BOHR_TO_ANGSTROM
from chemrefine.state import Structure

_COORDINATES = "CARTESIAN COORDINATES (ANGSTROEM)"
_BOHR = "CARTESIAN COORDINATES (A.U.)"
_GRADIENT = "CARTESIAN GRADIENT"
_ENERGY = "FINAL SINGLE POINT ENERGY"
_ECHO_LINE = re.compile(r"^\|[ \t]*(\d+)> ?(.*)$", re.MULTILINE)
_MARKERS = (
    "Energy+Gradient Calculation",
    _COORDINATES,
    "SCF CONVERGED AFTER",
    _ENERGY,
    _GRADIENT,
    "ORCA TERMINATED NORMALLY",
)


def _echo(text: str) -> str | None:
    """Recover a complete, consecutively numbered ORCA input echo when present."""
    rows = _ECHO_LINE.findall(text)
    if not rows:
        return None
    if rows[-1][1].strip() != "****END OF INPUT****" or any(
        int(number) != i for i, (number, _) in enumerate(rows, 1)
    ):
        raise ValueError("Incomplete or repeated ORCA input echo")
    return "\n".join(line for _, line in rows[:-1])


def _input_identity(request: str) -> tuple[list[str], int, int, str]:
    """Identify the fixed-frame request, allowing relocation only of its XYZ file."""
    lines = [line.rstrip() for line in request.rstrip().splitlines()]
    directive = re.fullmatch(
        r"\s*\*\s*xyzfile\s+([+-]?\d+)\s+(\d+)\s+(\S+)", lines[-1] if lines else "", re.I
    )
    if not directive:
        raise ValueError("Expected one final ORCA xyzfile directive")
    if not is_single_gradient("\n".join(lines[:-1])):
        raise ValueError("Expected a fixed-geometry ORCA EnGrad request")
    charge, multiplicity, path = directive.groups()
    return lines[:-1], int(charge), int(multiplicity), PurePosixPath(path).name


def verify_input_echo(text: str, rendered_input: str) -> None:
    """Reject output that did not echo the rendered EnGrad method, settings and seed.

    ORCA echoes the original directory even after a run tree moves. Compare the
    geometry basename, charge and multiplicity, and retain every other input line.
    Blank final lines and trailing whitespace have no effect.
    """
    echo = _echo(text)
    if echo is None or _input_identity(echo) != _input_identity(rendered_input):
        raise ValueError("ORCA input echo is missing or disagrees with the rendered input")


def _check_calculation(text: str, charge: int, multiplicity: int) -> None:
    """Require one ordered evaluation with positive SCF and exit evidence."""
    for marker in _MARKERS:
        if text.count(marker) != 1:
            raise ValueError(f"Expected exactly one ORCA EnGrad {marker} marker")
    offsets = [text.index(marker) for marker in _MARKERS]
    if offsets != sorted(offsets):
        raise ValueError("ORCA EnGrad sections are out of order")
    if "SCF NOT CONVERGED" in text or "ORCA finished by error termination" in text:
        raise ValueError("ORCA EnGrad reports failed convergence or termination")
    if not re.search(r"(?m)^[ \t]*\*[ \t]+SCF CONVERGED AFTER +\d+ CYCLES? +\*[ \t]*$", text):
        raise ValueError("Incomplete ORCA SCF convergence banner")
    if not re.search(r"(?m)^FINAL SINGLE POINT ENERGY[ \t]+-?\d+\.\d+[ \t]*$", text):
        raise ValueError("Malformed ORCA final energy")
    if not re.search(r"(?m)^[ \t]*\*{4}ORCA TERMINATED NORMALLY\*{4}[ \t]*$", text):
        raise ValueError("Incomplete ORCA termination banner")

    # Read the applied charge and spin independently of the echoed request.
    settings = text[offsets[1] : offsets[2]]
    for field, key, value in (
        ("Total Charge", "Charge", charge),
        ("Multiplicity", "Mult", multiplicity),
    ):
        printed = re.findall(rf"(?m)^\s*{field}\s+{key}\s+\.+\s*([+-]?\d+)[ \t]*$", settings)
        if len(printed) != 1 or int(printed[0]) != value:
            raise ValueError(f"Missing or mismatched ORCA {field} in SCF settings")


def _block_rows(text: str, marker: str) -> list[str]:
    """Read the nonblank lines between the two horizontal rules after a heading."""
    lines = text.partition(marker)[2].splitlines()
    if len(lines) < 2 or lines[0].strip() or not re.fullmatch("-+", lines[1]):
        raise ValueError(f"Malformed ORCA {marker} heading")
    body: list[str] = []
    for line in lines[2:]:
        if re.fullmatch("-+", line):
            return body
        if line.strip():
            body.append(line.strip())
    raise ValueError(f"Unclosed ORCA {marker} block")


def _check_rows(text: str, atoms: Atoms) -> None:
    """Verify full coordinate precision and the one-based gradient row sequence."""
    symbols = atoms.get_chemical_symbols()
    counts = re.findall(r"(?m)^\s*Number of atoms\s+\.+\s+(\d+)[ \t]*$", text)
    if any(int(count) != len(symbols) for count in counts):
        raise ValueError("ORCA atom count disagrees with the coordinate table")
    coords = _block_rows(text, _COORDINATES)
    if len(coords) != len(symbols) or not all(
        re.fullmatch(r"[A-Z][a-z]?(?:\s+[+-]?\d+\.\d{6}){3}", line) for line in coords
    ):
        raise ValueError("Expected one six-decimal ORCA coordinate row per atom")
    # The independent, zero-based bohr table can expose a permutation between
    # same-element rows invisible to a check of the gradient symbols alone.
    if _BOHR in text:
        rows = _block_rows(text, _BOHR)
        if text.count(_BOHR) != 1 or len(rows) != len(atoms) + 1:
            raise ValueError("Expected a single complete ORCA atomic-unit coordinate table")
        for index, line in enumerate(rows[1:]):
            fields = line.split()
            if len(fields) != 8 or fields[:2] != [str(index), symbols[index]]:
                raise ValueError(f"Incorrect ORCA atomic-unit row label at index {index}")
            # Each coordinate display can round by half a unit in the sixth place.
            point = np.asarray(fields[-3:], dtype=float) * BOHR_TO_ANGSTROM
            if not np.allclose(
                point, atoms.positions[index], rtol=0, atol=5e-7 * (1 + BOHR_TO_ANGSTROM)
            ):
                raise ValueError("ORCA atomic-unit and angstrom coordinates disagree")
    # ORCA follows the atom rows with optional translation/rotation and norm summaries.
    # Do not sort by label. A permutation of two hydrogen rows is also a mismatch.
    gradient = _block_rows(text, _GRADIENT)
    for index, symbol in enumerate(symbols, 1):
        if len(gradient) < index or not re.fullmatch(
            rf"{index}\s+{symbol}\s*:(?:\s+\S+){{3}}", gradient[index - 1]
        ):
            raise ValueError(f"Expected ORCA gradient row {index} for {symbol}")
    if any(line[0].isdigit() for line in gradient[len(symbols) :]):
        raise ValueError("Extra ORCA gradient row")


def _source_rows(submitted: Atoms, evaluated: Atoms) -> tuple[int, ...]:
    """Invert the submitted table at the writer and EnGrad output's six decimal places."""
    if len(submitted) != len(evaluated):
        raise ValueError("ORCA atom count changed")
    source = {}
    for index, atom in enumerate(submitted):
        # Format exactly as the XYZ writer does. Re-reading as float equates signed zeros.
        key = (atom.symbol, *(float(f"{v:.6f}") for v in atom.position))
        if key in source:
            raise ValueError("Ambiguous submitted atoms at ORCA coordinate precision")
        source[key] = index
    result = []
    for atom in evaluated:
        row = source.pop((atom.symbol, *atom.position), None)
        if row is None:
            raise ValueError("ORCA geometry has a moved, repeated or unmatched atom")
        result.append(row)
    return tuple(result)


def verify_engrad(
    text: str, submitted: Atoms, result: Structure, *, charge: int, multiplicity: int
) -> tuple[int, ...]:
    """Return the zero-based submitted index of each evaluated atom, in output order.

    This strict profile accepts one normally terminated EnGrad with the recorded
    ORCA SCF settings, six-place Cartesian coordinates in angstroms and one-based
    gradient labels. No alignment, inference from row number alone or nearest-neighbor
    fallback is allowed. Raise ValueError unless the stored evaluation agrees with
    the original output, including the force sign and conversion to eV/Å.
    """
    # A comment in the numbered input echo can name an output section. It supplies
    # neither a second evaluation nor evidence for a missing section.
    output = _ECHO_LINE.sub("", text)
    _check_calculation(output, charge, multiplicity)
    echo = _echo(text)
    if echo is not None and _input_identity(echo)[1:3] != (charge, multiplicity):
        raise ValueError("ORCA input charge or multiplicity disagrees with submission")
    try:
        (parsed,) = parse_dft_from_text(output)
    except OutputParseError as exc:
        raise ValueError(f"Unusable ORCA EnGrad output: {exc}") from exc
    if not (parsed.converged and result.converged and result.terminated_normally):
        raise ValueError("ORCA EnGrad requires convergence and normal termination")
    if parsed.symbols != tuple(result.atoms.get_chemical_symbols()) or not np.array_equal(
        parsed.positions, result.atoms.positions
    ):
        raise ValueError("Stored geometry disagrees with ORCA output")
    _check_rows(output, result.atoms)
    if not math.isfinite(parsed.energy_hartree) or parsed.energy_hartree != result.energy_hartree:
        raise ValueError("Stored energy disagrees with ORCA output")
    forces = parsed.forces_ev_per_a
    if (
        result.forces_ev_per_a is None
        or forces is None
        or not np.isfinite(forces).all()
        or not np.array_equal(forces, result.forces_ev_per_a)
    ):
        raise ValueError("Missing or mismatched ORCA forces in eV/Å")
    return _source_rows(submitted, result.atoms)
