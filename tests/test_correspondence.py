"""Conservative source-row recovery through unordered Cartesian optimization tables."""

from __future__ import annotations

from itertools import permutations

import numpy as np
import pytest
from ase import Atoms

from chemrefine import correspondence
from chemrefine.correspondence import track_rows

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
