"""Check atom correspondence for conformers against archived and synthetic geometries."""

from __future__ import annotations

import tarfile
from io import StringIO
from itertools import permutations
from pathlib import Path

import numpy as np
import pytest
from ase import Atoms
from ase.io import read as ase_read

from chemrefine.correspondence import conformer_rows

_Acid = tuple[Atoms, list[Atoms]]


@pytest.fixture(scope="module")
def acid() -> _Acid:
    """Read the original acid and both conformers independently of the engine reader."""
    path = Path(__file__).parent / "data" / "e2e" / "recordings" / "conformers.tar.xz"
    with tarfile.open(path) as archive:

        def frames(name: str) -> list[Atoms]:
            stream = archive.extractfile(name)
            assert stream is not None
            values = ase_read(StringIO(stream.read().decode()), index=":", format="extxyz")
            assert isinstance(values, list)
            return values

        (source,) = frames("formic_acid.xyz")
        poses = frames("captured_outputs/step1_goat/0/step1_0.finalensemble.xyz")
    assert len(poses) == 2
    return source, poses


def test_recorded_acid_follows_both_oxygen_and_hydrogen_roles(acid: _Acid) -> None:
    source, poses = acid
    assert source.get_chemical_symbols() == ["C", "O", "O", "H", "H"]
    assert np.linalg.norm(source.positions[4] - poses[1].positions[4]) > 0.9
    # Exercise every permutation on each side, against a second, independently
    # permuted view. The result indexes that view, never the archived ordering.
    fixed = (2, 4, 1, 0, 3)
    for pose in poses:
        for order in permutations(range(5)):
            for left, right in ((fixed, order), (order, fixed)):
                expected = tuple(left.index(i) for i in right)
                assert conformer_rows(source[list(left)], pose[list(right)]) == expected


def test_large_torsion_keeps_local_equivalents_and_tracks_a_remote_unique_hydrogen() -> None:
    source = Atoms(
        "COHHHH",
        positions=[
            (0, 0, 0),
            (1.43, 0, 0),
            (-0.36, 1.03, 0),
            (-0.36, -0.515, 0.892),
            (-0.36, -0.515, -0.892),
            (1.72, 0.92, 0),
        ],
    )
    source.new_array("atom_id", np.array(list("abcdef")))
    current = source.copy()
    current.positions[5, 1] *= -1
    current.positions[2:5, 0] += 0.02
    del current.arrays["atom_id"]
    order = (0, 1, 5, 4, 2, 3)
    viewed = current[list(order)]
    assert source.get_chemical_symbols() == viewed.get_chemical_symbols()
    rows = conformer_rows(source, viewed)
    assert rows == order
    assert source.arrays["atom_id"][list(rows)].tolist() == list("abfecd")
    assert source.positions[5, 1] == 0.92 and viewed.positions[2, 1] == -0.92
    # Rotating the methyl group too removes continuity for the three equivalent H.
    current.positions[2:5, 1:] *= -1
    with pytest.raises(ValueError, match="Ambiguous conformer"):
        conformer_rows(source, current)


def test_unique_roles_need_several_neighbor_shells() -> None:
    # Identical first-shell C environments, distinguishable by the chain termini.
    atoms = Atoms("HCCCCCCF", positions=[(x, 0, 0) for x in (0, 1.1, 2.6, 4.1, 5.6, 7.1, 8.6, 10)])
    order = (3, 5, 7, 0, 2, 1, 6, 4)
    view = atoms[list(order)]
    view.translate((0, 5, 0))
    assert conformer_rows(atoms, view) == order


def test_equivalent_hydrogens_need_bounded_motion() -> None:
    source = Atoms("OH2", positions=[(0, 0, 0), (0.96, 0, 0), (-0.24, 0.93, 0)])
    current = source[[0, 2, 1]]
    current.translate((0, 0, 0.04))
    assert conformer_rows(source, current) == (0, 2, 1)
    # The same nearest atom remains identifiable geometrically, but motion
    # at the exact bound no longer proves either hydrogen's origin.
    current.positions[:, 2] = 0.35
    with pytest.raises(ValueError, match="Ambiguous conformer"):
        conformer_rows(source, current)


def test_large_symmetric_ring_declines_to_choose_a_mapping() -> None:
    angles = 2 * np.pi * np.arange(96) / 96
    radius = 1.50 / (2 * np.sin(np.pi / 96))
    points = np.column_stack((np.cos(angles), np.sin(angles), np.zeros(96))) * radius
    source = Atoms("C96", positions=points)
    moved = source[::-1]
    moved.translate((0, 0, 4))
    with pytest.raises(ValueError, match="Ambiguous conformer"):
        conformer_rows(source, moved)


def test_changed_attachment_cannot_be_hidden_by_a_same_element_permutation(acid: _Acid) -> None:
    source, _ = acid
    # Moving the hydroxyl H to the other O gives an isomorphic graph. Swapping
    # the two O labels would contradict their unchanged Cartesian sites.
    changed = source.copy()
    changed.positions[4] = (2.16, 0, 0)
    with pytest.raises(ValueError, match="conflicts with local atom motion"):
        conformer_rows(source, changed)


def test_same_formula_different_graph_is_rejected() -> None:
    initial = Atoms("HCO", positions=[(-1.1, 0, 0), (0, 0, 0), (1.21, 0, 0)])
    final = initial.copy()
    final.positions[0] = (2.18, 0, 0)
    with pytest.raises(ValueError, match="connectivity changed"):
        conformer_rows(initial, final)


def test_small_motion_and_identical_neighbor_counts_cannot_hide_changed_edges() -> None:
    # Both graphs are four-cycles. Which two edges are long changes even
    # though all four sites stay within the displacement limit.
    signs = np.array([[1, 1, 1], [1, -1, -1], [-1, 1, -1], [-1, -1, 1]])
    first = Atoms("C4", positions=signs * [0.54, 0.72, 0.72])
    second = Atoms("C4", positions=signs * [0.72, 0.54, 0.72])
    assert conformer_rows(first, first) == (0, 1, 2, 3)
    with pytest.raises(ValueError, match="does not preserve connectivity"):
        conformer_rows(first, second)


def _line(elements: str, *positions: float) -> Atoms:
    return Atoms(elements, positions=[(x, 0, 0) for x in positions])


@pytest.mark.parametrize(
    ("invalid", "reason"),
    [
        (Atoms(), "nonzero atom count"),
        (Atoms("Co"), "Unsupported element"),
        (Atoms("H", pbc=True), "nonperiodic"),
        (Atoms("H", masses=[2]), "mass"),
        (_line("H2", 0, np.nan), "finite"),
        (_line("H2", 0, 0), "close atoms"),
        (_line("H2", 0, 0.4), "close atoms"),
        (_line("CH", 0, 1.284), "Ambiguous distance"),
        (_line("CH", 0, 1.391), "Ambiguous distance"),
        (_line("CH", 0, 5.0), "connected molecule"),
        (_line("H3", 0, -0.74, 0.74), "coordination"),
        (_line("H3", -0.74, 0.74, 0), "coordination"),
    ],
)
def test_unverifiable_inputs_are_refused(invalid: Atoms, reason: str) -> None:
    with pytest.raises(ValueError, match=reason):
        conformer_rows(invalid, invalid)


def test_reject_changed_inventory_and_bad_target() -> None:
    pair = _line("CH", 0, 1.09)
    with pytest.raises(ValueError, match="atom count"):
        conformer_rows(pair, pair[:1])
    with pytest.raises(ValueError, match="elements"):
        conformer_rows(pair, _line("OH", 0, 0.96))
    with pytest.raises(ValueError, match="Ambiguous distance"):
        conformer_rows(pair, _line("CH", 0, 1.32))


def test_relaxation_tracks_equivalent_sites_and_rejects_a_new_bond():
    """Each small update can move equivalent sites further than one direct match."""
    from chemrefine.correspondence import conformer_reference

    start = Atoms("CCC", positions=[(-1.05, 1.05, 0), (0, 0, 0), (1.05, 1.05, 0)])
    first = start[[1, 2, 0]]
    second = start[[2, 1, 0]]
    second.positions[:, 2] += 0.25
    third = start[[1, 0, 2]]
    third.positions[:, 2] += 0.5
    reference = conformer_reference(start, [first, second, third])
    np.testing.assert_allclose(reference.positions, start.positions + np.array([0, 0, 0.5]))
    assert conformer_rows(reference, third) == (1, 0, 2)
    closed = start.copy()
    closed.positions[[0, 2], 0] = [-0.875, 0.875]
    with pytest.raises(ValueError, match="changed connectivity"):
        conformer_reference(start, [first, closed])
