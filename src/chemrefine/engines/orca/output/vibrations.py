"""Evidence for opt-in ORCA frequency calculations and their optimization retries.

Each geometry is checked in its own cycle. A transition-state search can print a
preliminary Hessian. Only the final evaluation can supply vectors for sampling.
"""

from __future__ import annotations

import math
import re

import numpy as np
from ase import Atoms
from ase.data import atomic_numbers

from chemrefine.correspondence import track_rows
from chemrefine.engines.api import ParsedResult
from chemrefine.engines.orca import inspect
from chemrefine.engines.orca.output import identity, parse_dft_from_text
from chemrefine.errors import OutputParseError

_COORD = "CARTESIAN COORDINATES (ANGSTROEM)"
_GRADIENT = "CARTESIAN GRADIENT"
_ENERGY = "FINAL SINGLE POINT ENERGY"
_DONE = "OPTIMIZATION RUN DONE"
_CONVERGED = "THE OPTIMIZATION HAS CONVERGED"
_PENDING = "The optimization has not yet converged"
_EXIT = "ORCA TERMINATED NORMALLY"
_FREQ = "VIBRATIONAL FREQUENCIES"
_MODES = "NORMAL MODES"
_FIRST = "The first frequency considered to be a vibration is"
_ROW = re.compile(r"(\d+):\s+(-?\d+\.\d+)\s+cm\*\*-1(?:\s+(\*\*\*imaginary mode\*\*\*))?")


def _spectrum(text: str, parsed: ParsedResult) -> None:
    """Require one complete 3N spectrum with consistent imaginary and linear-mode labels."""
    identity.require_order(text, _FREQ, "Scaling factor for frequencies", _MODES, _FIRST, _EXIT)
    scale = text.index("Scaling factor for frequencies")
    table = text[scale : text.index(_MODES)].splitlines()[1:]
    rows = [line.strip() for line in table if line.strip() and line.strip().strip("-")]
    n = 3 * len(parsed.symbols)
    first = 5 if "The molecule is recognized as being linear" in text else 6
    if len(rows) != n or first >= n:
        raise ValueError("Incomplete ORCA vibrational frequency table")
    frequencies: dict[int, float] = {}
    imaginary: dict[int, float] = {}
    for index, line in enumerate(rows):
        match = _ROW.fullmatch(line)
        if not match or int(match[1]) != index:
            raise ValueError(f"Invalid ORCA frequency row {index}")
        value = float(match[2])
        if (
            not math.isfinite(value)
            or (value < 0) != bool(match[3])
            or (index < first and value != 0)
        ):
            raise ValueError(f"Inconsistent ORCA frequency or imaginary flag at mode {index}")
        if index >= first:
            frequencies[index] = value
        if value < 0:
            imaginary[index] = value
    if parsed.frequencies != frequencies or parsed.imaginary_freqs != imaginary:
        raise ValueError("ORCA frequency evidence disagrees with the parsed spectrum")
    # The thermochemistry block reports the uncorrected energy at eight places.
    # A thermal label from an earlier Hessian would refer to a different frame.
    reference = re.findall(r"(?m)^Electronic energy +\.+ +(-?\d+\.\d+) Eh *$", text)
    thermal = (parsed.enthalpy_hartree, parsed.gibbs_hartree, parsed.energy_zpe_hartree)
    if (
        len(reference) != 1
        or abs(float(reference[0]) - parsed.energy_hartree) > 5.001e-9
        or any(value is not None and not math.isfinite(value) for value in thermal)
    ):
        raise ValueError("ORCA thermal reference disagrees with the final electronic energy")
    _vectors(text, parsed, first)


def _vectors(text: str, parsed: ParsedResult, first: int) -> None:
    """Validate every tensor index and Cartesian displacement at the reported precision."""
    n = 3 * len(parsed.symbols)
    vectors = parsed.normal_modes
    if vectors is None or vectors.shape != (len(parsed.symbols), 3, n):
        raise ValueError("Missing or incomplete ORCA normal-mode vectors")
    # The ordinary reader assembles blocks by position. Verify the printed
    # column numbers and the 3N atom-axis rows independently before using them.
    section = text.split(_MODES, 1)[1].split(_FIRST, 1)[0].partition("IR SPECTRUM")[0]
    lines = [line.split() for line in section.splitlines() if re.match(r"^\s*\d", line)]
    width = 6
    if len(lines) != math.ceil(n / width) * (n + 1):
        raise ValueError("Invalid ORCA normal-mode block count")
    matrix = vectors.reshape(n, n)
    for block, start in enumerate(range(0, n, width)):
        offset = block * (n + 1)
        end = min(start + width, n)
        if lines[offset] != [str(i) for i in range(start, end)]:
            raise ValueError("Incorrect ORCA normal-mode column order")
        for axis, line in enumerate(lines[offset + 1 : offset + n + 1]):
            if line[0] != str(axis) or not np.array_equal(
                np.asarray(line[1:], dtype=float), matrix[axis, start:end]
            ):
                raise ValueError(f"Incorrect ORCA normal-mode axis {axis}")
    # Normalized Cartesian columns are printed at six decimal places. Each
    # component can differ from its full precision value by half the last digit.
    if (
        np.any(matrix[:, :first])
        or np.any(np.abs(matrix) > 1.0)
        or not np.allclose(
            np.linalg.norm(matrix[:, first:], axis=0), 1.0, rtol=0, atol=math.sqrt(n) * 5e-7
        )
    ):
        raise ValueError("Invalid ORCA normal-mode padding or normalization")


def _xtb_atoms(block: str, symbols: tuple[str, ...]) -> None:
    """Require xTB's one-based element groups to describe these exact coordinate rows."""
    table = block.lstrip().partition("\n\n")[0]
    seen: set[int] = set()
    for group, line in enumerate(table.splitlines(), 1):
        parts = line.split(maxsplit=3)
        if (
            len(parts) != 4
            or int(parts[0]) != group
            or atomic_numbers.get(parts[2]) != int(parts[1])
        ):
            raise ValueError("Invalid xTB element group")
        for item in parts[3].split(","):
            bounds = item.strip().split("-")
            low, high = int(bounds[0]), int(bounds[-1])
            if len(bounds) > 2 or not 1 <= low <= high <= len(symbols):
                raise ValueError("Invalid xTB atom range")
            for row in range(low, high + 1):
                if row in seen or symbols[row - 1] != parts[2]:
                    raise ValueError("Inconsistent xTB atom identity")
                seen.add(row)
    if len(seen) != len(symbols):
        raise ValueError("Incomplete xTB atom table")


def xtb_evaluation(
    text: str, charge: int, multiplicity: int, *, gradient: bool, hessian: bool
) -> tuple[Atoms, ParsedResult]:
    """Verify the separate xTB gradient and Hessian calls made on a common ORCA frame."""
    identity.require_order(text, _COORD)
    try:
        (parsed,) = parse_dft_from_text(text)
        atoms = Atoms(parsed.symbols, positions=parsed.positions)
    except (OutputParseError, KeyError) as exc:
        raise ValueError(f"Unusable ORCA xTB output: {exc}") from exc
    identity.check_rows(text, atoms)
    check_xtb_state(text, parsed, charge, multiplicity, gradient=gradient, hessian=hessian)
    return atoms, parsed


def check_xtb_state(
    text: str,
    parsed: ParsedResult,
    charge: int,
    multiplicity: int,
    *,
    gradient: bool,
    hessian: bool,
) -> None:
    """Check the electronic state and labels, including jobs with a separate trajectory."""
    if (
        text.count(_GRADIENT) != int(gradient)
        or (parsed.forces_ev_per_a is not None) != gradient
        or (parsed.forces_ev_per_a is not None and not np.isfinite(parsed.forces_ev_per_a).all())
    ):
        raise ValueError("Missing or unexpected xTB gradient")
    # xTB runs --grad first. A final (or initial OptTS) Hessian adds a second
    # energy on the same geometry without printing another coordinate table.
    sections = re.split(r"(?m)^ +ID +Z sym\. +atoms *$", text)
    expected = ("grad", "hess") if hessian else ("grad",)
    if (
        len(sections) != len(expected) + 1
        or (_COORD in text and _COORD not in sections[0])
        or text.count(_ENERGY) != len(expected)
    ):
        raise ValueError("Incomplete xTB evaluation sequence")
    coordinate_file = None
    for part, request in zip(sections[1:], expected, strict=True):
        _xtb_atoms(part, parsed.symbols)
        identity.require_order(
            part,
            "program call",
            f"--{request}",
            "net charge",
            "unpaired electrons",
            "convergence criteria satisfied",
            _ENERGY,
        )
        if request == "grad" and gradient:
            identity.require_order(part, _ENERGY, _GRADIENT)
        if request == "hess":
            if _FREQ in part:
                identity.require_order(part, _ENERGY, _FREQ)
            else:
                identity.require_order(part, "projected vibrational frequencies", _ENERGY)
        q = re.findall(r"(?m)^ +: +net charge +(-?\d+) +:", part)
        unpaired = re.findall(r"(?m)^ +: +unpaired electrons +(\d+) +:", part)
        arguments = re.findall(
            rf"(?m)^ +program call +: .* (\S+) --{request} -c (-?\d+) -u (\d+)\b", part
        )
        paths = re.findall(r"(?m)^ +coordinate file +: +(\S+) *$", part)
        if len(paths) != 1 or coordinate_file not in (None, paths[0]):
            raise ValueError("Inconsistent xTB coordinates for gradient and Hessian")
        coordinate_file = paths[0]
        if (
            q != [str(charge)]
            or unpaired != [str(multiplicity - 1)]
            or arguments != [(coordinate_file, str(charge), str(multiplicity - 1))]
        ):
            raise ValueError("xTB electronic state disagrees with the request")
        energies = re.findall(r"(?m)^FINAL SINGLE POINT ENERGY +(-?\d+\.\d+) *$", part)
        if (
            not energies
            or not math.isfinite(parsed.energy_hartree)
            or float(energies[0]) != parsed.energy_hartree
        ):
            raise ValueError("Inconsistent xTB energy for gradient and Hessian")


def _verify(
    rendered: str, text: str, submitted: Atoms, charge: int, multiplicity: int, *, restart: bool
) -> tuple[Atoms, ParsedResult, tuple[int, ...]]:
    """Bind one job to its submitted frame, checking each gradient or Hessian where printed."""
    body, q, m, _ = identity.verified_input(text, rendered)
    template = "\n".join(body)
    if (q, m) != (charge, multiplicity) or inspect.sampling_kind(template) != "frequencies":
        raise ValueError("Expected one matching ORCA frequency request and state")
    info = inspect.inspect_template(template)
    optimized = info.operation == "opt_sp"
    xtb = inspect.uses_xtb(template)
    output = identity.normal_output(text, allow_vibrations=True)
    if restart:
        if not optimized:
            raise ValueError("A single point cannot supply an optimization restart")
        starts = identity.restart_starts(output)
    elif not identity.converged(output):
        raise ValueError("ORCA frequency job did not converge")
    elif optimized:
        starts = identity.cycle_boundaries(output)
    else:
        identity.require_order(output, "Single Point Calculation", _COORD, _FREQ, _EXIT)
        starts = [0]

    return evaluate_cycles(
        output,
        starts,
        submitted,
        charge,
        multiplicity,
        xtb=xtb,
        saddle=info.is_ts,
        optimized=optimized,
        frequencies=True,
        restart=restart,
    )


def evaluate_cycles(
    output: str,
    starts: list[int],
    submitted: Atoms,
    charge: int,
    multiplicity: int,
    *,
    xtb: bool,
    saddle: bool,
    optimized: bool,
    frequencies: bool,
    restart: bool = False,
    constrained: bool = False,
) -> tuple[Atoms, ParsedResult, tuple[int, ...]]:
    """Check a numbered optimization or frequency run without mixing Hessians or gradients."""
    frames: list[Atoms] = [submitted] if constrained else []
    for i, start in enumerate(starts):
        last = i == len(starts) - 1
        part = output[start : starts[i + 1] if not last else None]
        terminal = last and not restart
        conclusion = _PENDING if restart else ""
        if optimized and not restart:
            if terminal:
                conclusion = _DONE
            elif i == len(starts) - 2:
                conclusion = _CONVERGED
        if xtb:
            hessian = (terminal and frequencies) or (saddle and "--hess" in part)
            atoms, parsed = xtb_evaluation(
                part,
                charge,
                multiplicity,
                gradient=not terminal or _GRADIENT in part,
                hessian=hessian,
            )
            if terminal and frequencies:
                before = _GRADIENT if _GRADIENT in part else "--grad"
                identity.require_order(part, before, _DONE, "--hess", _FREQ, _EXIT)
            elif terminal:
                identity.require_order(part, "--grad", _ENERGY, _DONE)
            elif conclusion:
                identity.require_order(part, "--grad", _GRADIENT, conclusion)
        else:
            atoms, parsed = identity.scf_evaluation(
                part,
                charge,
                multiplicity,
                require_state=i == 0 or terminal,
                gradient=not terminal or _GRADIENT in part,
                conclusion=conclusion,
            )
            if terminal and frequencies:
                identity.require_order(
                    part, conclusion or (_GRADIENT if _GRADIENT in part else _ENERGY), _FREQ
                )
        frames.append(atoms)
    if frequencies and not restart:
        _spectrum(part, parsed)
    return atoms, parsed, track_rows(submitted, frames)


def verify_vibrations(
    *, rendered: str, text: str, submitted: Atoms, charge: int, multiplicity: int
) -> tuple[ParsedResult, tuple[int, ...]]:
    """Return the verified terminal spectrum and the submitted row of every evaluated atom."""
    _, parsed, rows = _verify(rendered, text, submitted, charge, multiplicity, restart=False)
    return parsed, rows


def verify_frequency_restart(
    *, rendered: str, text: str, submitted: Atoms, charge: int, multiplicity: int
) -> tuple[Atoms, tuple[int, ...]]:
    """Verify a cycle-limited Opt Freq segment for continuation without transferring labels."""
    last, _, rows = _verify(rendered, text, submitted, charge, multiplicity, restart=True)
    return last, rows
