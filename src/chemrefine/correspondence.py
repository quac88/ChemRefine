"""Conservative Cartesian atom tracking for isolated optimizations and fragment additions."""

from __future__ import annotations

import math
from collections import Counter
from collections.abc import Iterable

import numpy as np
from ase import Atoms
from ase.data import covalent_radii
from numpy.typing import NDArray

# A single atom or widely separated fragments give no useful relative limit.
# This profile caps one step well above the ~0.03 Å in the water regression,
# yet below half a typical 0.74 Å H-H separation. It is a refusal policy, not
# a chemical constant or a claim about an optimizer's internal trust radius.
_MAX_STEP = 0.35
# The archived mobile water host moves up to 0.485 Å between input and pose.
# Use a separate half-angstrom ceiling for assembly, including singleton sites
# with no like-element neighbor to constrain their movement.
_MAX_ASSEMBLY_MOVE = 0.50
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


def _limits(points: NDArray[np.float64], *, maximum: float = _MAX_STEP) -> NDArray[np.float64]:
    """Bound each atom's displacement by half its nearest separation, less rounding."""
    limits = np.empty(len(points))
    for i, point in enumerate(points):
        distances = np.linalg.norm(points - point, axis=1)
        distances[i] = np.inf
        half_gap = (float(distances.min()) - _DISTANCE_ERROR) / 2
        limits[i] = min(half_gap, maximum) - _DISTANCE_ERROR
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


def retained_rows(previous: Atoms, current: Atoms, *, fixed: int = 0) -> tuple[int | None, ...]:
    """Map each assembled row to its prior row, or None for a new site.

    The first ``fixed`` *input* sites must occur at their exact submitted
    six-place coordinates anywhere in the output. Mobile sites must remain
    within 0.50 Å and strictly inside half the closest same-element separation
    at both ends, including all added sites. Disjoint neighborhoods ensure
    each old site has one unique destination and no two can claim the same row.
    A closer conflicting element vetoes a move. No alignment or ranking is used.

    This is conditional on bounded motion in common axes and verified additions.
    The caller must check the expected fragment inventory and insertion stage.
    A hidden exchange or replacement at the same site is indistinguishable from
    retention using positions alone. Raise ValueError for unsupported transfers.
    """
    if not len(previous) or len(current) < len(previous):
        raise ValueError("Expected a nonempty previous frame with no atom loss")
    if type(fixed) is not int or not 0 <= fixed <= len(previous):
        raise ValueError("Invalid fixed atom count")
    old = _snapshot(previous, len(previous))
    new = _snapshot(current, len(current))
    at_site = {tuple(point): i for i, point in enumerate(new)}
    if len(at_site) != len(new) or len(set(map(tuple, old))) != len(old):
        raise ValueError("Ambiguous coincident sites at six-place coordinate precision")

    origins: list[int | None] = [None] * len(new)
    for i in range(fixed):
        j = at_site.get(tuple(old[i]))
        if j is None or previous.numbers[i] != current.numbers[j]:
            raise ValueError(f"Moved, missing or changed fixed atom at input row {i}")
        origins[j] = i

    for number in np.unique(previous.numbers[fixed:]):
        sources = np.flatnonzero(previous.numbers == number)
        targets = np.flatnonzero(current.numbers == number)
        before = _limits(old[sources], maximum=_MAX_ASSEMBLY_MOVE)
        after = _limits(new[targets], maximum=_MAX_ASSEMBLY_MOVE)
        for k in np.flatnonzero(sources >= fixed):
            i = int(sources[k])
            distances = np.linalg.norm(new - old[i], axis=1)
            eligible = targets[distances[targets] < np.minimum(before[k], after)]
            if len(eligible) != 1:
                raise ValueError(f"Missing or ambiguous retained atom at input row {i}")
            j = int(eligible[0])
            # Even a unique within-element assignment can hide a swap across
            # elements. Reject it if another species competes at either site.
            margin = distances[j] + 2 * _DISTANCE_ERROR
            if np.any(distances[current.numbers != number] <= margin) or np.any(
                np.linalg.norm(old[previous.numbers != number] - new[j], axis=1) <= margin
            ):
                raise ValueError(f"Inconsistent elements near retained input row {i}")
            origins[j] = i
    return tuple(origins)


# Conservative limits for intact water molecules in cumulative placement snapshots.
# These are acceptance criteria for this route, not general chemical bond definitions.
_MAX_OH = 1.2
_MIN_DIRECTION_COSINE = 0.5  # Less than 60 degrees.


def _waters(atoms: Atoms, sites: list[int]) -> dict[int, list[int]]:
    """Resolve each solvent H to one O, rejecting shared or transferred protons."""
    points = _snapshot(atoms, len(atoms))
    if len(set(map(tuple, points))) != len(points):
        raise ValueError("Coincident sites in a water assembly")
    if any(atoms.numbers[i] not in (1, 8) for i in sites):
        raise ValueError("Expected only H and O in the solvent")
    groups: dict[int, list[int]] = {i: [] for i in sites if atoms.numbers[i] == 8}
    solvent = set(sites)
    # Include the fixed solute in these checks. A solvent H cannot have a
    # competing solute O, nor can a solute H also belong to an inserted water.
    oxygens = np.flatnonzero(atoms.numbers == 8)
    for h in np.flatnonzero(atoms.numbers == 1):
        distances = np.linalg.norm(points[oxygens] - points[h], axis=1)
        near = oxygens[distances <= _MAX_OH + _DISTANCE_ERROR]
        if h not in solvent:
            if any(o in groups for o in near):
                raise ValueError("A solvent oxygen competes for a fixed solute hydrogen")
            continue
        if len(near) != 1 or near[0] not in groups or distances.min() >= _MAX_OH - _DISTANCE_ERROR:
            raise ValueError("Missing or ambiguous oxygen partner for a solvent hydrogen")
        groups[int(near[0])].append(int(h))
    if any(len(hs) != 2 for hs in groups.values()):
        raise ValueError("Each solvent oxygen must have exactly two hydrogen partners")
    return groups


def _directions(
    atoms: Atoms, oxygen: int, hydrogens: list[int]
) -> tuple[NDArray[np.float64], NDArray[np.float64]]:
    """Return O→H unit vectors and conservative bounds on their rounding error."""
    vectors = atoms.positions[hydrogens] - atoms.positions[oxygen]
    lengths = np.linalg.norm(vectors, axis=1)
    # Normalizing a vector of length r perturbed by at most e changes its
    # direction vector by at most 2e/r. Errors from both sides add in a dot product.
    return vectors / lengths[:, None], 2 * _DISTANCE_ERROR / lengths


def retained_water_rows(previous: Atoms, current: Atoms, *, fixed: int) -> tuple[int | None, ...]:
    """Track one more water insertion in common Cartesian axes.

    The first fixed input atoms form the unchanged solute. Every subsequent
    triple holds one prior water, in any internal order. Current rows can
    interleave all fragments. Oxygen centers must satisfy retained_rows.
    A hydrogen can travel farther during rotation, but exactly one assignment
    of both O→H directions must keep both turns below 60 degrees. The O-H
    cutoff is 1.2 Å. No molecular alignment or positional tie-break is used.

    Requires intact waters and bounded turns between stages. A hidden exchange
    consistent with a smaller turn cannot be reconstructed from snapshots.
    """
    if type(fixed) is not int or not 0 <= fixed < len(previous) or (len(previous) - fixed) % 3:
        raise ValueError("Expected a fixed solute followed by one or more complete water triples")
    if len(current) != len(previous) + 3:
        raise ValueError("Expected exactly one new water per placement")
    old = _waters(previous, list(range(fixed, len(previous))))
    for o, hs in old.items():
        if any((h - fixed) // 3 != (o - fixed) // 3 for h in hs):
            raise ValueError("Previous water membership conflicts with the supplied triples")

    anchors = [*range(fixed), *old]
    matches = retained_rows(previous[anchors], current, fixed=fixed)
    rows = [None if i is None else anchors[i] for i in matches]
    new = _waters(current, [j for j, i in enumerate(rows) if i is None or i >= fixed])
    for j, hs in new.items():
        i = rows[j]
        if i is None:
            continue  # The incoming water and both its H sites remain unassigned.
        before, left = _directions(previous, i, old[i])
        after, right = _directions(current, j, hs)
        cosines = before @ after.T
        margin = left[:, None] + right
        choices = []
        for order in ((0, 1), (1, 0)):
            pair = (order, (0, 1))
            if np.all((cosines + margin)[pair] >= _MIN_DIRECTION_COSINE):
                if np.any((cosines - margin)[pair] <= _MIN_DIRECTION_COSINE):
                    raise ValueError("Water turn is too close to the 60 degree limit")
                choices.append(order)
        if len(choices) != 1:
            raise ValueError("Ambiguous or unsupported solvent hydrogen rotation")
        for h, index in zip(hs, choices[0], strict=True):
            rows[h] = old[i][index]
    return tuple(rows)


# This profile admits ordinary covalent molecules only. These coordination
# ceilings exclude implausible contacts without assigning charges or bond orders.
_MAX_NEIGHBORS = {
    1: 1,  # H
    5: 4,  # B
    6: 4,  # C
    7: 4,  # N
    8: 3,  # O
    9: 1,  # F
    14: 4,  # Si
    15: 6,  # P
    16: 6,  # S
    17: 1,  # Cl
    35: 1,  # Br
    53: 1,  # I
}
_Graph = tuple[set[int], ...]


def _conformer_graph(numbers: tuple[int, ...], points: NDArray[np.float64]) -> _Graph:
    """Infer a connected, unweighted distance graph, declining borderline contacts."""
    if any(z not in _MAX_NEIGHBORS for z in numbers):
        raise ValueError("Unsupported element for conformer connectivity")
    radii = covalent_radii[list(numbers)]
    neighbors = tuple(set[int]() for _ in numbers)
    for i, point in enumerate(points):
        distances = np.linalg.norm(points[:i] - point, axis=1)
        sums = radii[:i] + radii[i]
        if np.any(distances <= 0.65 * sums + _DISTANCE_ERROR):
            raise ValueError("Implausibly close atoms in conformer geometry")
        bonded = distances < 1.20 * sums - _DISTANCE_ERROR
        if np.any(~bonded & (distances <= 1.30 * sums + _DISTANCE_ERROR)):
            raise ValueError("Ambiguous distance for conformer connectivity")
        for j in np.flatnonzero(bonded).tolist():
            neighbors[i].add(j)
            neighbors[j].add(i)
            if len(neighbors[i]) > _MAX_NEIGHBORS[numbers[i]] or (
                len(neighbors[j]) > _MAX_NEIGHBORS[numbers[j]]
            ):
                raise ValueError("Unsupported coordination in conformer geometry")
    reached = {0}
    pending = [0]
    while pending:
        unseen = neighbors[pending.pop()] - reached
        reached.update(unseen)
        pending.extend(unseen)
    if len(reached) != len(numbers):
        raise ValueError("Conformer connectivity requires one connected molecule")
    return neighbors


def _site_classes(
    left: tuple[int, ...], right: tuple[int, ...], before: _Graph, after: _Graph
) -> tuple[tuple[int, ...], tuple[int, ...]]:
    """Refine element classes by neighbor classes, using a common vocabulary per round.

    Each new class includes its own old label, so classes only split. At most
    N rounds are needed. Equal labels can still be ambiguous even at convergence.
    """
    labels: dict[tuple[int, ...], int] = {}

    def refine(values: tuple[int, ...], graph: _Graph) -> tuple[int, ...]:
        result = []
        for value, adjacent in zip(values, graph, strict=True):
            signature = (value, *sorted(values[j] for j in adjacent))
            result.append(labels.setdefault(signature, len(labels)))
        return tuple(result)

    while True:
        labels.clear()
        previous = len(set(left))
        left, right = refine(left, before), refine(right, after)
        if Counter(left) != Counter(right):
            raise ValueError("Conformer elements or connectivity changed")
        if len(labels) == previous:
            return left, right


def conformer_reference(submitted: Atoms, relaxation: list[Atoms]) -> Atoms:
    """Track the initial optimization and put its endpoint back in submitted order.

    Equivalent sites in the resulting ensemble can then be checked relative to
    the relaxed seed, even if they moved substantially over many small steps.
    """
    rows = track_rows(submitted, relaxation)
    reference: Atoms = submitted.copy()
    reference.positions[list(rows)] = relaxation[-1].positions
    source = tuple(int(z) for z in submitted.numbers)
    before = _conformer_graph(source, _snapshot(submitted, len(source)))
    if before != _conformer_graph(source, _snapshot(reference, len(source))):
        raise ValueError("The initial conformer optimization changed connectivity")
    return reference


def conformer_rows(submitted: Atoms, current: Atoms) -> tuple[int, ...]:
    """Return the zero-based submitted index of every atom in a conformer.

    Assumes one intact molecule containing only H, B, C, N, O, F, Si, P, S,
    Cl, Br or I. Bond distances must fall strictly between 0.65 and 1.20 times
    the sum of the two ASE covalent radii in Å. Nonbonded distances must
    exceed 1.30 times that sum. Rounding margins apply. This screening rule
    leaves bond orders unspecified.

    Unique element and neighbor classes can follow large torsional motion.
    Equivalent sites need direct matches in common Cartesian axes under the
    same two-sided movement limits as track_rows. Reject any disagreement
    between local continuity and the graph, and check all edges in the final
    assignment. Hidden exchanges and reactions that preserve the inferred
    graph cannot be distinguished from conformers by two snapshots alone.
    """
    count = len(submitted)
    if not count or len(current) != count:
        raise ValueError("Conformers need the same nonzero atom count")
    start = _snapshot(submitted, count)
    end = _snapshot(current, count)
    source = tuple(int(z) for z in submitted.numbers)
    target = tuple(int(z) for z in current.numbers)
    before = _conformer_graph(source, start)
    after = _conformer_graph(target, end)
    left, right = _site_classes(source, target, before, after)
    counts = Counter(left)
    unique = {label: i for i, label in enumerate(left) if counts[label] == 1}
    old_limits, new_limits = _limits(start), _limits(end)
    rows: list[int] = []
    for label, point, limit in zip(right, end, new_limits, strict=True):
        distances = np.linalg.norm(start - point, axis=1)
        # The open half-separation balls at each end are disjoint. Any local
        # match is unique in both directions, independent of the row order.
        local = np.flatnonzero(distances < np.minimum(old_limits, limit))
        if local.size:
            i = int(local[0])
            if left[i] != label:
                raise ValueError("Conformer connectivity conflicts with local atom motion")
        elif label in unique:
            i = unique[label]
        else:
            raise ValueError("Ambiguous conformer mapping for equivalent atoms")
        rows.append(i)
    for i, adjacent in enumerate(after):
        if {rows[j] for j in adjacent} != before[rows[i]]:
            raise ValueError("Conformer correspondence does not preserve connectivity")
    return tuple(rows)
