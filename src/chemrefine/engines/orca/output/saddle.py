"""Trace a saddle search separately from its starting scan or subsequent IRC."""

from __future__ import annotations

import re

from ase import Atoms

from chemrefine.engines.api import NativePath, NativePoint
from chemrefine.engines.orca import inspect
from chemrefine.engines.orca.output import identity, vibrations

_MODE = "Following TS mode number"
_REFINE = "REFINING TS GUESS STRUCTURE"
_TS = "TS OPTIMIZATION"


def _followed_mode(output: str, cycles: int) -> None:
    """Require an actual eigenvector-following search, even without a final Hessian."""
    reported = re.findall(r"(?m)^TS mode is mode number +\d+ with eigenvalue ", output)
    if output.count(_MODE) != 1 or len(reported) != cycles:
        raise ValueError("Missing transition-state mode following evidence")


def verify_saddle(
    *, rendered: str, text: str, submitted: Atoms, charge: int, multiplicity: int
) -> NativePoint:
    """Check an OptTS candidate and its final spectrum if requested, including before IRC."""
    body, q, m, _ = identity.verified_input(text, rendered)
    template = "\n".join(body)
    info = inspect.inspect_template(template)
    if (
        (q, m) != (charge, multiplicity)
        or not info.is_ts
        or inspect.path_kind(template) not in {"optts", "irc"}
    ):
        raise ValueError("Expected a matching OptTS calculation and electronic state")
    output = identity.normal_output(text, allow_vibrations=info.has_freq)
    if info.operation == "irc":
        # A following path may compute a *different* Hessian and a second
        # thermochemical table. Keep only the saddle's evaluation and job exit.
        boundary = "Intrinsic Reaction Coordinate Calculation"
        identity.require_order(
            output, "OPTIMIZATION RUN DONE", boundary, "ORCA TERMINATED NORMALLY"
        )
        output = (
            output[: output.index(boundary)]
            + output[output.index("****ORCA TERMINATED NORMALLY") :]
        )
    if not identity.converged(output):
        raise ValueError("Unconverged transition-state search")
    starts = identity.cycle_boundaries(output)
    _followed_mode(output, len(starts) - 1)
    _, value, rows = vibrations.evaluate_cycles(
        output,
        starts,
        submitted,
        charge,
        multiplicity,
        xtb=inspect.uses_xtb(template),
        saddle=True,
        optimized=True,
        frequencies=info.has_freq,
    )
    if info.has_freq and len(value.imaginary_freqs or {}) != 1:
        raise ValueError("OptTS Freq needs exactly one imaginary mode at the final geometry")
    return NativePoint(value, rows, 0, "saddle")


def saddle_restart(
    *, rendered: str, text: str, submitted: Atoms, charge: int, multiplicity: int
) -> tuple[Atoms, tuple[int, ...]]:
    """Trace only the geometry of an exhausted direct search before a retry."""
    body, q, m, _ = identity.verified_input(text, rendered)
    template = "\n".join(body)
    if (q, m) != (charge, multiplicity) or inspect.path_kind(template) != "optts":
        raise ValueError("Expected an OptTS restart with matching electronic state")
    info = inspect.inspect_template(template)
    output = identity.normal_output(text, allow_vibrations=info.has_freq)
    starts = identity.restart_starts(output)
    _followed_mode(output, len(starts))
    atoms, _, rows = vibrations.evaluate_cycles(
        output,
        starts,
        submitted,
        charge,
        multiplicity,
        xtb=inspect.uses_xtb(template),
        saddle=True,
        optimized=True,
        frequencies=info.has_freq,
        restart=True,
    )
    return atoms, rows


def verify_scan_ts(
    *, rendered: str, text: str, submitted: Atoms, charge: int, multiplicity: int
) -> NativePath:
    """Check the native barrier choice, constrained refinement and final free TS search."""
    from chemrefine.engines.orca.output.scan import scan_points, scan_settings

    body, q, m, _ = identity.verified_input(text, rendered)
    template = "\n".join(body)
    settings = scan_settings(template)
    if (q, m) != (charge, multiplicity) or not settings.scan_ts:
        raise ValueError("Expected a matching ScanTS request")
    output = identity.normal_output(text)
    identity.require_order(
        output, "RELAXED SURFACE SCAN RESULTS", _REFINE, _TS, "ORCA TERMINATED NORMALLY"
    )
    xtb = inspect.uses_xtb(template)
    points = scan_points(
        settings=settings,
        output=output,
        submitted=submitted,
        charge=charge,
        multiplicity=multiplicity,
        xtb=xtb,
    )
    start = output.index(_REFINE)
    split = output.index(_TS, start)
    refinement = output[start : split + len(_TS)]
    tail = output[split:]
    chosen = re.findall(
        r"(?m)^Choosing refined structure of point (\d+) as initial guess for the TS optimization",
        tail,
    )
    peak = max(points, key=lambda p: p.value.energy_hartree)
    if chosen != [str(peak.ordinal)] or peak is points[0] or peak is points[-1]:
        raise ValueError("ScanTS did not refine the interior scan maximum")
    seed = Atoms(peak.value.symbols, positions=peak.value.positions)
    starts = identity.cycle_boundaries(refinement, opening=_REFINE, closing=_TS)
    guess, _, first = vibrations.evaluate_cycles(
        refinement,
        starts,
        seed,
        charge,
        multiplicity,
        xtb=xtb,
        saddle=False,
        optimized=True,
        frequencies=False,
        constrained=True,
    )
    starts = identity.cycle_boundaries(tail, opening=_TS)
    _followed_mode(tail, len(starts) - 1)
    _, result, last = vibrations.evaluate_cycles(
        tail,
        starts,
        guess,
        charge,
        multiplicity,
        xtb=xtb,
        saddle=True,
        optimized=True,
        frequencies=False,
    )
    rows = tuple(peak.rows[first[i]] for i in last)
    saddle = NativePoint(result, rows, peak.ordinal, "saddle")
    return NativePath(points=points, saddle=saddle)
