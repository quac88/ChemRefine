"""Conservative Cartesian atom tracking for complete, isolated optimization histories."""

from __future__ import annotations

import math
from collections.abc import Iterable

import numpy as np
from ase import Atoms
from numpy.typing import NDArray

# A single atom or widely separated fragments give no useful relative limit.
# This profile caps one step well above the ~0.03 Å in the water regression,
# yet below half a typical 0.74 Å H-H separation. It is a refusal policy, not
# a chemical constant or a claim about an optimizer's internal trust radius.
_MAX_STEP = 0.35
# Two six-place vectors can each differ by half a unit in each component.
_DISTANCE_ERROR = math.sqrt(3.0) * 1e-6


def _snapshot(atoms: Atoms, count: int) -> NDArray[np.float64]:
    """Freeze Cartesian rows at the input writer's precision, including signed zero."""
    if len(atoms) != count:
        raise ValueError("The atom count changed during the optimization")
    if atoms.pbc.any():
        raise ValueError("Cartesian tracking requires isolated, nonperiodic frames")
    if any(atoms.has(k) for k in ("mass", "masses")) or any(
        np.any(atoms.arrays.get(k, 0)) for k in ("isotope", "isotopes")
    ):
        raise ValueError("This atom correspondence requires no isotope or mass overrides")
    if not np.isfinite(atoms.positions).all() or np.any(atoms.numbers <= 0):
        raise ValueError("Atom rows require finite coordinates and real elements")
    # Python's format is the actual XYZ writer's rule. np.round can differ at ties.
    return np.array([[float(f"{v:.6f}") for v in row] for row in atoms.positions])


def _limits(points: NDArray[np.float64]) -> NDArray[np.float64]:
    """Bound each atom's displacement by half its nearest separation, less rounding."""
    limits = np.empty(len(points))
    for i, point in enumerate(points):
        distances = np.linalg.norm(points - point, axis=1)
        distances[i] = np.inf
        half_gap = (float(distances.min()) - _DISTANCE_ERROR) / 2
        limits[i] = min(half_gap, _MAX_STEP) - _DISTANCE_ERROR
    return limits


def track_rows(submitted: Atoms, frames: Iterable[Atoms]) -> tuple[int, ...]:
    """Return the zero-based submitted index for each final evaluated row.

    Engine readers supply every coordinate table, starting with the as-submitted
    geometry, in a common Cartesian frame (Å). The first table must agree exactly
    up to a permutation at six decimal places. Later displacements must be below
    0.35 Å and below half each atom's closest separation at BOTH ends of the step,
    with a rounding margin. The resulting open balls are disjoint in each frame.
    Thus each match is unique in both directions, even among equivalent atoms.

    The guarantee is conditional on bounded motion between observations. Missing
    cycles, an unreported exchange or a symmetry operation indistinguishable from
    a row permutation cannot be inferred from coordinates. No rigid alignment is
    attempted. A caller without continuous, same-frame observations must decline
    transfer. Any unsupported step raises ValueError. Working space is linear.
    """
    count = len(submitted)
    if not count:
        raise ValueError("Cannot track an empty molecule")
    start = _snapshot(submitted, count)
    elements = submitted.get_atomic_numbers()
    source = {tuple(point): i for i, point in enumerate(start)}
    if len(source) != count:
        raise ValueError("Ambiguous submitted atoms at six-place coordinate precision")
    stream = iter(frames)
    first = next(stream, None)
    if first is None:
        raise ValueError("Missing the first evaluated coordinate frame")
    previous = _snapshot(first, count)
    origins: list[int] = []
    for number, point in zip(first.numbers, previous, strict=True):
        row = source.pop(tuple(point), None)
        if row is None or elements[row] != number:
            raise ValueError("First geometry has a moved, repeated or unmatched atom")
        origins.append(row)

    # A fixed-geometry evaluation needs only the linear exact match above.
    limits = None
    for cycle, current in enumerate(stream, 2):
        if limits is None:
            limits = _limits(previous)
        points = _snapshot(current, count)
        next_limits = _limits(points)
        matched = []
        for i, point in enumerate(points):
            distances = np.linalg.norm(previous - point, axis=1)
            choices = np.flatnonzero((distances < limits) & (distances < next_limits[i]))
            if len(choices) != 1:
                raise ValueError(f"Ambiguous or unsupported atom motion in frame {cycle}, row {i}")
            origin = origins[int(choices[0])]
            if elements[origin] != current.numbers[i]:
                raise ValueError(f"Element changed in frame {cycle}, row {i}")
            matched.append(origin)
        previous, limits, origins = points, next_limits, matched
    return tuple(origins)
