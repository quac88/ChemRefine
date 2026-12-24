"""Verify atom correspondence for an opt-in ORCA energy, gradient or optimization.

The general output reader accepts the last usable evaluation from a multi-step job. To
transfer atom identities we require stronger evidence, including the row labels that
the usual numerical gradient reader discards. This module never changes the reader.
"""

from __future__ import annotations

import math
import re
from collections.abc import Iterator
from itertools import chain, pairwise
from pathlib import PurePosixPath

import numpy as np
from ase import Atoms

from chemrefine.correspondence import track_rows
from chemrefine.engines.api import ParsedResult
from chemrefine.engines.orca.inspect import is_single_gradient, scientific_kind
from chemrefine.engines.orca.output import parse_dft_from_text, status
from chemrefine.errors import OutputParseError
from chemrefine.quantities import BOHR_TO_ANGSTROM
from chemrefine.state import Structure

_COORDINATES = "CARTESIAN COORDINATES (ANGSTROEM)"
_BOHR = "CARTESIAN COORDINATES (A.U.)"
_GRADIENT = "CARTESIAN GRADIENT"
_ENERGY = "FINAL SINGLE POINT ENERGY"
_ECHO_LINE = re.compile(r"^\|[ \t]*(\d+)> ?(.*)$", re.MULTILINE)
_SCF = "SCF CONVERGED AFTER"
_EXIT = "ORCA TERMINATED NORMALLY"
_OPT = "Geometry Optimization Run"
_CYCLE = "GEOMETRY OPTIMIZATION CYCLE"
_CONVERGED = "THE OPTIMIZATION HAS CONVERGED"
_FINAL = "FINAL ENERGY EVALUATION AT THE STATIONARY POINT"
_DONE = "OPTIMIZATION RUN DONE"
_PENDING = "The optimization has not yet converged"
_LIMIT = re.compile(
    r"The optimization did not converge but reached the maximum\s+number\s+of\s+"
    r"optimization\s+cycles\."
)


def input_echo(text: str) -> str | None:
    """Recover a complete, consecutively numbered ORCA input echo when present."""
    rows = _ECHO_LINE.findall(text)
    if not rows:
        return None
    if rows[-1][1].strip() != "****END OF INPUT****" or any(
        int(number) != i for i, (number, _) in enumerate(rows, 1)
    ):
        raise ValueError("Expected exactly one complete ORCA input echo")
    return "\n".join(line for _, line in rows[:-1])


def input_identity(request: str) -> tuple[list[str], int, int, str]:
    """Identify the rendered request, allowing relocation only of its XYZ file."""
    lines = [line.rstrip() for line in request.rstrip().splitlines()]
    directive = re.fullmatch(
        r"\s*\*\s*xyzfile\s+([+-]?\d+)\s+(\d+)\s+(\S+)", lines[-1] if lines else "", re.I
    )
    if not directive:
        raise ValueError("Expected one final ORCA xyzfile directive")
    charge, multiplicity, path = directive.groups()
    return lines[:-1], int(charge), int(multiplicity), PurePosixPath(path).name


def verified_input(text: str, rendered: str) -> tuple[list[str], int, int, str]:
    """Check every echoed setting against the expected input, including the XYZ basename."""
    echo = input_echo(text)
    expected = input_identity(rendered)
    if echo is None or input_identity(echo) != expected:
        raise ValueError("ORCA input echo is missing or disagrees with the rendered input")
    return expected


def verify_input_echo(text: str, rendered_input: str) -> None:
    """Require the same EnGrad request after relocation, allowing blank final lines."""
    body, _, _, _ = verified_input(text, rendered_input)
    if not is_single_gradient("\n".join(body)):
        raise ValueError("Expected a fixed-geometry ORCA EnGrad request")


def require_order(text: str, *markers: str) -> None:
    """Require one occurrence of each marker, in the stated order."""
    last = -1
    for marker in markers:
        if text.count(marker) != 1:
            raise ValueError(f"Expected exactly one ORCA {marker} marker")
        current = text.index(marker)
        if current < last:
            raise ValueError("ORCA sections are out of order")
        last = current


def _check_state(text: str, charge: int, multiplicity: int, *, required: bool) -> None:
    """Check the applied state, which ORCA may omit in interior optimization cycles."""
    for field, key, value in (
        ("Total Charge", "Charge", charge),
        ("Multiplicity", "Mult", multiplicity),
    ):
        printed = re.findall(rf"(?m)^\s*{field}\s+{key}\s+\.+\s*([+-]?\d+)[ \t]*$", text)
        if (required or field in text) and (len(printed) != 1 or int(printed[0]) != value):
            raise ValueError(f"Missing or mismatched ORCA {field} in SCF settings")


def _block_rows(text: str, marker: str) -> list[str]:
    """Read the nonblank lines between the two horizontal rules after a heading."""
    lines = text.partition(marker)[2].splitlines()
    if len(lines) < 2 or lines[0].strip() or not re.fullmatch("-+", lines[1]):
        raise ValueError(f"Malformed ORCA {marker} heading")
    body: list[str] = []
    for line in lines[2:]:
        if re.fullmatch("-+", line.strip()):
            return body
        if line.strip():
            body.append(line.strip())
    raise ValueError(f"Unclosed ORCA {marker} block")


def check_rows(text: str, atoms: Atoms) -> None:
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
    if _GRADIENT not in text:
        return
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


def _cycle_starts(text: str, opening: str = _OPT, closing: str = _EXIT) -> list[int]:
    """Require a single optimization, with every cycle numbered consecutively."""
    require_order(text, opening, closing)
    cycles = list(
        re.finditer(r"(?m)^[ \t]*\* +GEOMETRY OPTIMIZATION CYCLE +(\d+) +\*[ \t]*$", text)
    )
    count = len(cycles)
    if (
        not count
        or count != text.count(_CYCLE)
        or any(int(cycle[1]) != n for n, cycle in enumerate(cycles, 1))
    ):
        raise ValueError("Missing or out-of-order ORCA optimization cycle")
    if not text.index(opening) < cycles[0].start() < text.find(_COORDINATES):
        raise ValueError("ORCA optimization does not start with cycle one")
    return [0, *(cycle.start() for cycle in cycles[1:])]


def cycle_boundaries(text: str, *, opening: str = _OPT, closing: str = _EXIT) -> list[int]:
    """Locate the numbered cycles and the separate final stationary-point evaluation."""
    require_order(text, opening, _CONVERGED, _FINAL, _DONE, closing)
    for marker in (_CONVERGED, _FINAL, _DONE):
        if not re.search(rf"(?m)^[ \t]*\*{{3}} +{marker} +\*{{3}}[ \t]*$", text):
            raise ValueError(f"Incomplete ORCA {marker} banner")
    starts = _cycle_starts(text, opening, closing)
    final = text.index(_FINAL)
    if not re.search(rf"\(AFTER +{len(starts)} CYCLES?\)", text[final:]):
        raise ValueError("ORCA optimization cycle count disagrees with final evaluation")
    if starts[-1] >= text.index(_CONVERGED):
        raise ValueError("ORCA cycle boundaries disagree with the optimization evidence")
    return [*starts, final]


def _check_result(parsed: ParsedResult, result: Structure) -> None:
    """Compare stored labels with the terminal evaluation only, including gradient absence."""
    if not (
        parsed.converged
        and parsed.terminated_normally
        and result.converged
        and result.terminated_normally
    ):
        raise ValueError("ORCA requires convergence and normal termination")
    if parsed.symbols != tuple(result.atoms.get_chemical_symbols()) or not np.array_equal(
        parsed.positions, result.atoms.positions
    ):
        raise ValueError("Stored geometry disagrees with ORCA output")
    if parsed.energy_hartree != result.energy_hartree:
        raise ValueError("Stored energy disagrees with ORCA output")
    expected, saved = parsed.forces_ev_per_a, result.forces_ev_per_a
    if (expected is None) != (saved is None) or (
        expected is not None and saved is not None and not np.array_equal(expected, saved)
    ):
        raise ValueError("Missing or mismatched ORCA forces in eV/Å")


def scf_evaluation(
    text: str,
    charge: int,
    multiplicity: int,
    *,
    require_state: bool,
    gradient: bool,
    conclusion: str = "",
) -> tuple[Atoms, ParsedResult]:
    """Validate one SCF evaluation without borrowing evidence from adjacent cycles."""
    markers = [_COORDINATES, _SCF, _ENERGY]
    if gradient:
        markers.append(_GRADIENT)
    elif _GRADIENT in text:
        raise ValueError("Unexpected ORCA gradient in a single-point energy")
    if conclusion:
        markers.append(conclusion)
    require_order(text, *markers)
    if not re.search(r"(?m)^[ \t]*\*[ \t]+SCF CONVERGED AFTER +\d+ CYCLES? +\*[ \t]*$", text):
        raise ValueError("Incomplete ORCA SCF convergence banner")
    if not re.search(r"(?m)^FINAL SINGLE POINT ENERGY[ \t]+-?\d+\.\d+[ \t]*$", text):
        raise ValueError("Malformed ORCA final energy")
    _check_state(
        text[text.index(_COORDINATES) : text.index(_SCF)],
        charge,
        multiplicity,
        required=require_state,
    )
    try:
        (parsed,) = parse_dft_from_text(text)
        atoms = Atoms(parsed.symbols, positions=parsed.positions)
    except (OutputParseError, KeyError) as exc:
        raise ValueError(f"Unusable ORCA evaluation: {exc}") from exc
    check_rows(text, atoms)
    if not math.isfinite(parsed.energy_hartree):
        raise ValueError("Non-finite ORCA energy")
    if gradient and (
        parsed.forces_ev_per_a is None or not np.isfinite(parsed.forces_ev_per_a).all()
    ):
        raise ValueError("Missing or mismatched ORCA forces in eV/Å")
    return atoms, parsed


def normal_output(text: str, *, allow_vibrations: bool = False) -> str:
    """Strip echoed comments and require clean SCF and exit evidence even for retries."""
    output = _ECHO_LINE.sub("", text)
    if "SCF NOT CONVERGED" in output or "ORCA finished by error termination" in output:
        raise ValueError("ORCA reports failed convergence or termination")
    if not re.search(r"(?m)^[ \t]*\*{4}ORCA TERMINATED NORMALLY\*{4}[ \t]*$", output):
        raise ValueError("Incomplete ORCA termination banner")
    if not allow_vibrations and "VIBRATIONAL FREQUENCIES" in output:
        raise ValueError("Unexpected frequencies in ORCA output")
    return output


def _cycles(
    output: str, boundaries: list[int], charge: int, multiplicity: int, *, exhausted: bool
) -> Iterator[Atoms]:
    """Validate each complete cycle before a stationary-point or restart evaluation."""
    for start, end in pairwise(boundaries):
        conclusion = _CONVERGED if end == boundaries[-1] else ""
        atoms, _ = scf_evaluation(
            output[start:end],
            charge,
            multiplicity,
            require_state=start == 0,
            gradient=True,
            conclusion=_PENDING if exhausted else conclusion,
        )
        yield atoms


def converged(output: str) -> bool:
    """Check both electronic and optimizer verdicts, including an explicit cycle limit."""
    return _LIMIT.search(output) is None and status.parse_converged(output)


def _verified_frames(
    kind: str, text: str, result: Structure, charge: int, multiplicity: int
) -> Iterator[Atoms]:
    """Stream all evaluated frames of one complete job, checking each block in isolation."""
    output = normal_output(text)
    if not converged(output):
        raise ValueError("Unexpected frequencies or failed ORCA convergence")
    if kind == "opt":
        boundaries = cycle_boundaries(output)
        yield from _cycles(output, boundaries, charge, multiplicity, exhausted=False)
        # Last cycle gradients precede the separate stationary-point evaluation.
        terminal = output[boundaries[-1] :]
        gradient = _GRADIENT in terminal
        conclusion = _DONE
    else:
        gradient = kind == "engrad"
        banner = "Energy+Gradient Calculation" if gradient else "Single Point Calculation"
        require_order(output, banner, _COORDINATES, _EXIT)
        terminal = output
        conclusion = _EXIT
    atoms, parsed = scf_evaluation(
        terminal, charge, multiplicity, require_state=True, gradient=gradient, conclusion=conclusion
    )
    _check_result(parsed, result)
    yield atoms


def _verified_kind(rendered: str, text: str, charge: int, multiplicity: int) -> str:
    """Match the echoed request and its electronic state to the expected calculation."""
    body, q, m, _ = verified_input(text, rendered)
    if (q, m) != (charge, multiplicity):
        raise ValueError("ORCA input charge or multiplicity disagrees with submission")
    return scientific_kind("\n".join(body))


def restart_starts(output: str) -> list[int]:
    """Locate the cycles of a normally terminated optimization that exhausted its budget."""
    if any(marker in output for marker in (_CONVERGED, _FINAL, _DONE)):
        raise ValueError("A converged or completed ORCA Opt cannot be a restart prefix")
    starts = _cycle_starts(output)
    limits = re.findall(r"(?m)^Max\. no of cycles +MaxIter +\.+ +(\d+)[ \t]*$", output)
    notices = list(_LIMIT.finditer(output))
    if (
        limits != [str(len(starts))]
        or len(notices) != 1
        or not starts[-1] < output.rfind(_PENDING) < notices[0].start() < output.index(_EXIT)
    ):
        raise ValueError("No consistent evidence of an exhausted ORCA optimization cycle limit")
    return starts


def verify_restart(
    rendered: str, text: str, submitted: Atoms, *, charge: int, multiplicity: int
) -> tuple[Atoms, tuple[int, ...]]:
    """Return the last evaluated geometry of an exhausted Opt and its submitted row map.

    This is evidence for identifying the next attempt's seed only. It never
    certifies a completed optimization or transfers a failed attempt's labels.
    """
    if _verified_kind(rendered, text, charge, multiplicity) != "opt":
        raise ValueError("Only an ORCA Opt can supply a restart geometry")
    output = normal_output(text)
    starts = restart_starts(output)
    earlier = _cycles(output, starts, charge, multiplicity, exhausted=True)
    last, _ = scf_evaluation(
        output[starts[-1] :],
        charge,
        multiplicity,
        require_state=len(starts) == 1,
        gradient=True,
        conclusion=_PENDING,
    )
    return last, track_rows(submitted, chain(earlier, (last,)))


def verify_calculation(
    rendered: str, text: str, submitted: Atoms, result: Structure, *, charge: int, multiplicity: int
) -> tuple[int, ...]:
    """Return submitted row per final atom for a verified native SP, EnGrad or Opt.

    For optimization, require every numbered cycle, the convergence verdict and
    the terminal stationary-point evaluation. Only that last evaluation may supply
    the reported energy and any force label. No trajectory is inferred from an
    endpoint pair. A missing frame or ambiguous correspondence raises ValueError.
    """
    kind = _verified_kind(rendered, text, charge, multiplicity)
    return track_rows(submitted, _verified_frames(kind, text, result, charge, multiplicity))


def verify_engrad(
    text: str, submitted: Atoms, result: Structure, *, charge: int, multiplicity: int
) -> tuple[int, ...]:
    """Return the submitted row for each atom in a single fixed-geometry EnGrad result.

    For outputs without an input echo the SCF settings still have to establish the
    applied state. Use verify_calculation to require and match the rendered input.
    """
    echo = input_echo(text)
    if echo is not None:
        body, q, m, _ = input_identity(echo)
        if not is_single_gradient("\n".join(body)):
            raise ValueError("Expected a fixed-geometry ORCA EnGrad request")
        if (q, m) != (charge, multiplicity):
            raise ValueError("ORCA input charge or multiplicity disagrees with submission")
    return track_rows(submitted, _verified_frames("engrad", text, result, charge, multiplicity))
