"""Source-row recovery through unordered optimization and assembly tables."""

from __future__ import annotations

import tarfile
from io import StringIO
from itertools import permutations
from pathlib import Path

import numpy as np
import pytest
from ase import Atoms
from ase.io import read as ase_read

from chemrefine import correspondence
from chemrefine.correspondence import retained_rows, retained_water_rows, track_rows

# The five printed Å tables from the local HF/STO-3G water optimization,
# including its final stationary-point evaluation. All z coordinates were zero.
_WATER_XY = (
    ((0.0, 0.0), (0.958, 0.0), (-0.24, 0.927)),
    ((-0.017818, -0.023370), (0.976878, 0.003862), (-0.241060, 0.946509)),
    ((-0.020309, -0.026499), (0.968860, 0.012624), (-0.230551, 0.940874)),
    ((-0.020098, -0.026217), (0.968553, 0.012642), (-0.230456, 0.940576)),
    ((-0.020089, -0.026207), (0.968557, 0.012631), (-0.230468, 0.940577)),
)


def _water(index=0):
    return Atoms("OH2", positions=[(x, y, 0.0) for x, y in _WATER_XY[index]])


def _line(*x):
    return Atoms("H" * len(x), positions=[(v, 0.0, 0.0) for v in x])


def test_water_maps_all_input_and_output_orders_through_multiple_cycles():
    # Each permutation is a gather from the original O,H_a,H_b reference order.
    # The observed row indices and the corresponding submitted indices differ.
    for initial in permutations(range(3)):
        source = _water()[list(initial)]
        for final in permutations(range(3)):
            tables = [
                _water(),
                _water(1)[[2, 0, 1]],
                _water(2)[[1, 0, 2]],
                _water(3)[[0, 2, 1]],
                _water(4)[list(final)],
            ]
            expected = tuple(initial.index(i) for i in final)
            assert track_rows(source, iter(tables)) == expected
            np.testing.assert_array_equal(tables[-1].positions, _water(4).positions[list(final)])
        np.testing.assert_array_equal(source.positions, _water().positions[list(initial)])


def test_first_match_is_linear_and_uses_the_xyz_writers_actual_rounding(monkeypatch):
    monkeypatch.setattr(correspondence, "_limits", lambda _: pytest.fail("unnecessary search"))
    # Python's six-place writer rounds this tie up. np.round gives 0.000002.
    source = _line(0.0000025, -1.0)
    assert track_rows(source, [_line(-1, 0.000003)]) == (1, 0)
    assert track_rows(_line(-0.0), [_line(0.0)]) == (0,)
    with pytest.raises(ValueError, match="moved"):
        track_rows(source, [_line(-1, 0.000002)])


def test_history_can_stream_reused_atoms_with_a_large_net_motion():
    source = _line(-1, 1)

    def moving():
        scratch = source.copy()
        for i in range(10):
            pair = [-1 + i * 0.1, 1 + i * 0.1]
            scratch.positions[:, 0] = pair[::-1] if i % 2 else pair
            yield scratch

    # The cumulative 0.9 Å displacement is resolvable only from the intervening steps.
    assert track_rows(source, moving()) == (1, 0)
    with pytest.raises(ValueError, match="motion"):
        track_rows(source, [source, _line(1.9, -0.1)])


def test_capture_seed_elements_before_advancing_a_reusing_iterator():
    seed = _water()

    def in_place():
        for i in range(2):
            frame = _water(i)[[2, 0, 1]]
            seed.numbers[:] = frame.numbers
            seed.positions[:] = frame.positions
            yield seed

    assert track_rows(seed, in_place()) == (2, 0, 1)


def test_many_identical_atoms_need_no_permutation_search():
    source = _line(*range(128))
    order = np.roll(np.arange(len(source)), 13)
    moved = source[order]
    moved.positions[:, 1] = 0.01
    assert track_rows(source, [source[::-1], moved]) == tuple(order)


@pytest.mark.parametrize(
    ("source", "frames", "reason"),
    [
        (Atoms(), [], "empty molecule"),
        (_water(), [], "Missing"),
        (_water(), [_water()[:2]], "atom count"),
        (_water(), [_water(), _water() + Atoms("H")], "atom count"),
        (_line(0), [_line(np.inf)], "finite"),
        (_line(np.nan), [_line(0)], "finite"),
        (Atoms("X"), [Atoms("X")], "real elements"),
        (_line(0), [Atoms("H", pbc=True)], "periodic"),
        (Atoms("H", masses=[2.0]), [_line(0)], "mass"),
        (_line(0, 0.00000049), [_line(0, 1)], "Ambiguous submitted"),
        (_water(), [_water()[[0, 1, 1]]], "repeated"),
        (_water(), [_water(1)], "First geometry"),
        (_line(0), [Atoms("O")], "unmatched"),
        (_line(0), [_line(0), Atoms("O")], "Element changed"),
        (_line(0), [_line(0), _line(0.35)], "motion"),
        (_line(-5, 5), [_line(-5, 5), _line(-4.5, 4.5)], "motion"),
        (_line(-0.1, 0.1), [_line(-0.1, 0.1), _line(0, 0)], "motion"),
    ],
)
def test_unsupported_observations_are_rejected(source, frames, reason):
    with pytest.raises(ValueError, match=reason):
        track_rows(source, frames)


def test_isotope_change_cannot_be_verified_by_an_element_only_table():
    labelled = _water()
    labelled.new_array("isotope", np.array([0, 2, 1]))
    with pytest.raises(ValueError, match="isotope"):
        track_rows(_water(), [_water(), labelled])


def test_moving_centres_cannot_cross_by_switching_elements():
    source = Atoms("CO", positions=[(-0.1, 0, 0), (0.1, 0, 0)])
    crossed = Atoms("CO", positions=[(0.09, 0, 0), (-0.09, 0, 0)])
    with pytest.raises(ValueError, match="Element changed"):
        track_rows(source, [source, crossed])


@pytest.mark.parametrize("reverse", [False, True])
def test_each_step_requires_separation_in_both_frames(reverse):
    # Unique nearest assignments alone would accept either direction. The movement
    # exceeds half the smaller frame's separation, with a valid margin at the other end.
    start, end = _line(0, 0.3), _line(-0.16, 0.46)
    if reverse:
        start, end = end, start
    with pytest.raises(ValueError, match="motion in frame 2"):
        track_rows(start, [start, end])


def test_half_gap_decision_has_a_rounding_margin():
    source = _line(0, 0.3)
    assert track_rows(source, [source, _line(-0.149997, 0.3)]) == (0, 1)
    with pytest.raises(ValueError, match="motion"):
        track_rows(source, [source, _line(-0.149999, 0.3)])


def test_an_intermediate_crossing_cannot_be_hidden_by_an_exact_final_match():
    source = _line(-0.1, 0.1)
    with pytest.raises(ValueError, match="motion in frame 3"):
        track_rows(source, [source, _line(-0.08, 0.08), _line(0, 0), source[::-1]])


def test_a_rotation_with_the_same_interatomic_distances_is_not_fitted():
    source = _line(-0.37, 0.37)
    rotated = source.copy()
    rotated.rotate(90, "z")
    with pytest.raises(ValueError, match="First geometry"):
        track_rows(source, [rotated])
    with pytest.raises(ValueError, match="motion"):
        track_rows(source, [source, rotated])


def test_recorded_mobile_docking_and_interleaved_solvent_additions():
    """Read real input and pose files independently of the engine's ensemble parser."""
    path = Path(__file__).parent / "data" / "e2e" / "recordings" / "host_guest.tar.xz"
    with tarfile.open(path) as archive:

        def frames(name):
            stream = archive.extractfile(name)
            assert stream is not None
            return ase_read(StringIO(stream.read().decode()), index=":", format="extxyz")

        (host,) = frames("water.xyz")
        poses = frames("captured_outputs/step1_dock/0/step1_0.docker.struc1.all.optimized.xyz")
        assert len(poses) == 2
        for i, pose in enumerate(poses):
            # Each pose has moved more than the per-cycle optimization bound.
            shifts = np.linalg.norm(pose.positions[:3] - host.positions, axis=1)
            assert 0.35 < shifts.max() < 0.5
            for order in permutations(range(4)):
                assert retained_rows(host, pose[list(order)]) == tuple(
                    j if j < 3 else None for j in order
                )
            first, second = frames(
                f"captured_outputs/step2_solvate/0-{i}/step2_0-{i}.solvator.solventbuild.xyz"
            )
            # Solute rows are fixed. The first added water moves when the second arrives.
            assert np.linalg.norm(second.positions[4:7] - first.positions[4:7], axis=1).max() > 0.2
            first_order = [4, 2, 6, 3, 0, 1, 5]
            shuffled = first[first_order]
            inherited = retained_rows(pose, shuffled, fixed=4)
            assert inherited == (None, 2, None, 3, 0, 1, None)
            # Supply the proven solute first for the next call. The returned
            # indices must address this exact view, not an assumed output prefix.
            view = sorted(range(7), key=lambda j: inherited[j] is None)
            previous = [first_order[j] for j in view]
            order2 = [6, 7, 1, 8, 4, 0, 2, 9, 5, 3]
            assert retained_rows(shuffled[view], second[order2], fixed=4) == tuple(
                previous.index(j) if j < 7 else None for j in order2
            )


def test_fixed_rows_follow_rendered_precision_without_claiming_the_new_atom():
    assert retained_rows(_line(2.5e-6), _line(1, 3e-6), fixed=1) == (None, 0)
    with pytest.raises(ValueError, match="fixed atom"):
        retained_rows(_line(2.5e-6), _line(1, 2e-6), fixed=1)


@pytest.mark.parametrize("fixed", [-1, 2, True, 0.5])
def test_invalid_fixed_scope(fixed):
    with pytest.raises(ValueError, match="fixed atom count"):
        retained_rows(_line(0), _line(0, 1), fixed=fixed)


@pytest.mark.parametrize(
    ("previous", "current", "fixed", "reason"),
    [
        (Atoms(), _line(0), 0, "nonempty"),
        (_line(0, 1), _line(0), 1, "atom loss"),
        (_line(0), _line(0, np.nan), 1, "finite"),
        (_line(0), Atoms("H", pbc=True), 1, "periodic"),
        (_line(0, 1e-8), _line(0, 1), 0, "coincident"),
        (_line(0), _line(0, 1e-8), 1, "coincident"),
        (_line(0), Atoms("O"), 1, "fixed atom"),
        (_line(0), Atoms("O"), 0, "retained atom"),
        (_line(0), _line(0.5, 3), 0, "retained atom"),
        (_line(0), _line(-0.2, 0.2), 0, "ambiguous"),
        (_line(0), _line(0.1, 0.28), 0, "ambiguous"),
        (_line(0, 1, 1.3), _line(0, 0.84, 1.46, 3), 1, "ambiguous"),
        (_line(0, 0.84, 1.46), _line(0, 1, 1.3, 3), 1, "ambiguous"),
    ],
)
def test_unsupported_additions_are_never_silently_relabelled(previous, current, fixed, reason):
    with pytest.raises(ValueError, match=reason):
        retained_rows(previous, current, fixed=fixed)


def test_cross_element_conflicts_can_veto_even_a_unique_within_element_match():
    source = Atoms("CO", positions=[(-0.1, 0, 0), (0.1, 0, 0)])
    crossed = Atoms("OCCl", positions=[(-0.1, 0, 0), (0.1, 0, 0), (0, 2, 0)])
    with pytest.raises(ValueError, match="elements"):
        retained_rows(source, crossed)
    # The old O is closer to the new C than the old C is, despite the
    # destination O now being farther from the original C.
    moved = Atoms("CO", positions=[(0.08, 0, 0), (0.45, 0, 0)])
    with pytest.raises(ValueError, match="elements"):
        retained_rows(source, moved)


def _translated_water(z):
    water = _water()
    water.translate([0.0, 0.0, z])
    return water


# Earlier solvent coordinates before and after the second insertion in two
# local live 6.1.1 water/chloride poses, rounded to the writer precision.
@pytest.mark.parametrize(
    ("before", "after"),
    [
        (
            [
                (0.858933, 0.110047, 2.877272),
                (0.605028, 0.113780, 1.940755),
                (0.371453, -0.616500, 3.278762),
            ],
            [
                (0.843461, -0.017917, 2.776073),
                (0.628577, -0.073366, 1.829399),
                (1.048825, -0.914914, 3.059847),
            ],
        ),
        (
            [
                (-0.977920, -0.076334, 2.791836),
                (-1.904451, 0.167544, 2.693769),
                (-0.604499, -0.070251, 1.895253),
            ],
            [
                (-1.178509, 0.030182, 2.612643),
                (-1.922486, -0.577569, 2.573890),
                (-0.751205, -0.014725, 1.738081),
            ],
        ),
    ],
)
def test_water_turns_preserve_hydrogens_past_the_single_atom_motion_bound(before, after):
    solute = _water()
    old = solute + Atoms("OH2", positions=before)
    new = solute + Atoms("OH2", positions=after) + _translated_water(-4)
    assert np.linalg.norm(new.positions[3:6] - old.positions[3:], axis=1).max() > 0.75
    with pytest.raises(ValueError, match="retained atom"):
        retained_rows(old, new, fixed=3)
    # The O is not necessarily the first row of a water. Swap the retained
    # hydrogens in the output and interleave the new atoms with the old ones.
    order = [7, 4, 3, 0, 2, 6, 5, 8, 1]
    for permutation in permutations([3, 4, 5]):
        prior = [0, 1, 2, *permutation]
        rows = retained_water_rows(old[prior], new[order], fixed=3)
        assert rows == tuple(prior.index(i) if i < 6 else None for i in order)


def test_multiple_waters_are_matched_by_oxygen_then_by_joint_direction():
    seed = Atoms("Cl", positions=[[0, 0, -4]])
    near, far = _water(), _translated_water(4)
    first_order = [0, 2, 1, 3]
    first = (seed + near)[first_order]
    near.rotate(40, "z")
    near.translate([0.3, 0, 0])
    second_order = [6, 3, 1, 4, 0, 2, 5]
    second = (seed + near + far)[second_order]
    inherited = retained_water_rows(first, second, fixed=1)
    assert inherited == tuple(first_order.index(i) if i < 4 else None for i in second_order)

    # Retain the old slots in previous row order. The second molecule was
    # first observed with H, O, H rows, interleaved with the original four.
    view = [inherited.index(i) for i in range(4)] + [
        j for j, i in enumerate(inherited) if i is None
    ]
    previous = [second_order[j] for j in view]
    assert previous == [0, 2, 1, 3, 6, 4, 5]
    # 80° and 0.6 Å aggregate motion can only be tracked stage by stage.
    near.rotate(40, "z", center=near.positions[0])
    near.translate([0.3, 0, 0])
    far.rotate(-35, "z")
    far.translate([-0.2, 0, 0])
    new = seed + near + far + _translated_water(8)
    order = [9, 5, 3, 4, 1, 0, 6, 8, 7, 2]
    assert retained_water_rows(second[view], new[order], fixed=1) == tuple(
        previous.index(i) if i < 7 else None for i in order
    )


def test_hydrogens_from_different_triples_cannot_be_regrouped():
    old = _water() + _translated_water(4)
    mixed = old[[0, 1, 5, 3, 4, 2]]
    with pytest.raises(ValueError, match="membership"):
        retained_water_rows(mixed, old + _translated_water(8), fixed=0)


def test_lost_hydrogen_cannot_be_replaced_by_a_third_hydrogen_at_another_oxygen():
    old = _water()
    new = old + _translated_water(4)
    new.positions[1] = [0, 0, 3]
    with pytest.raises(ValueError, match="exactly two"):
        retained_water_rows(old, new, fixed=0)


@pytest.mark.parametrize(
    ("angle", "message"), [(60, "60 degree limit"), (75, "unsupported solvent")]
)
def test_hydrogen_turn_at_or_above_limit(angle, message):
    rotated = _water()
    rotated.rotate(angle, "z")
    with pytest.raises(ValueError, match=message):
        retained_water_rows(_water(), rotated + _translated_water(4), fixed=0)


def test_two_permitted_assignments_cannot_be_resolved_by_row_order():
    # Deliberately narrow, synthetic geometry. Both permutations are inside 60°.
    old = Atoms("OH2", positions=[[0, 0, 0], [1, 0, 0], [0.8, 0.6, 0]])
    with pytest.raises(ValueError, match="Ambiguous"):
        retained_water_rows(old, old + _translated_water(4), fixed=0)


@pytest.mark.parametrize(
    ("previous", "current", "fixed", "reason"),
    [
        (_water(), _water(), 0, "one new water"),
        (_water(), _water() + _translated_water(4), 3, "water triples"),
        (_water(), _water() + _translated_water(4), 1, "water triples"),
        (_line(0, 1, 2), _line(0, 1, 2, 3, 4, 5), 0, "oxygen partner"),
        (_water(), _water() + Atoms("HOCl", positions=np.eye(3)), 0, "only H and O"),
        (_water(), _water() + _translated_water(0.6), 0, "oxygen partner"),
        (_water(), _translated_water(1) + _translated_water(4), 0, "retained atom"),
        (_water(), _water() + _water(), 0, "coincident"),
        (_water()[[0, 1, 1]], _water() + _translated_water(4), 0, "Coincident"),
    ],
)
def test_invalid_water_assembly(previous, current, fixed, reason):
    with pytest.raises(ValueError, match=reason):
        retained_water_rows(previous, current, fixed=fixed)


def test_fixed_hydrogen_cannot_be_claimed_by_the_solvent():
    seed = Atoms("H", positions=[[0, 0, 1]])
    old = seed + _water()
    with pytest.raises(ValueError, match="fixed solute hydrogen"):
        retained_water_rows(old, old + _translated_water(4), fixed=1)


def test_solvent_hydrogen_cannot_be_claimed_by_the_fixed_solute():
    old = _water() + _translated_water(4)
    new = old + _translated_water(8)
    new.positions[5] = [0, 0, -1]
    with pytest.raises(ValueError, match="oxygen partner"):
        retained_water_rows(old, new, fixed=3)


def test_water_membership_requires_unambiguous_bond_lengths():
    old = _water()
    new = old + _translated_water(4)
    new.positions[5] = [0, 0, 5.2]
    with pytest.raises(ValueError, match="oxygen partner"):
        retained_water_rows(old, new, fixed=0)
