"""Exercise the verified scientific receipt consumer through the compiled binding."""

# ruff: noqa: S101 -- regression assertions
from dataclasses import replace
from itertools import permutations

import _chemrefine_planner_test as native
import pytest
from native_planner import NativePlanner
from test_scientific_evidence import _document, _input, _receipt, _split

from chemrefine import _decisions as d
from chemrefine import _evidence as e
from chemrefine.errors import ChemRefineError, ConfigError


@pytest.mark.parametrize("version", range(1, 6))
def test_explicit_training_uses_the_same_data_and_preserves_scope(version):
    receipt = _receipt(_document(version))
    planner = NativePlanner()
    row = _input()
    with d.using(None):
        reference = receipt.labels([row])
    with d.using(planner.recovery), e.using(receipt):
        assert receipt.labels([row]) == reference
        assert _split(row).train[0] is row
        with pytest.raises(ConfigError, match="scientific evidence"):
            _split(replace(row, forces_ev_per_a=row.forces_ev_per_a[::-1]))
        with pytest.raises(ConfigError, match="scientific evidence"):
            replace(receipt, fingerprint="wrong").labels([row])
    assert e.current() is None
    assert {"evidence", "training", "partition"} <= set(planner.decisions)


@pytest.mark.parametrize("n", [1, 2, 3, 4])
def test_added_atom_row_maps_must_be_explicit_in_every_order(n):
    original = ("a", "b", "c", "d")[:n]
    additions = ("guest", "solvent")
    inventory = original + additions
    with d.using(NativePlanner().recovery):
        for order in permutations(range(len(inventory))):
            ids = tuple(inventory[i] for i in order)
            rows = tuple(i if i < n else None for i in order)
            obs = e.Inventory(original, additions, ids, rows)
            assert obs.indices() == list(order)
            assert obs._replace(rows=order).indices() is None
            assert obs._replace(evaluated=ids[1:] + ids[:1]).indices() is None
            assert obs._replace(evaluated=ids[:-1] + ids[:1]).indices() is None


def test_evaluations_cannot_be_used_twice_or_for_another_structure():
    selected = (("same", "1"), ("same", "2"), ("different", "3"))
    with d.using(NativePlanner().recovery):
        for order in permutations(range(3)):
            obs = e.Binding("k", "k", selected, tuple(selected[i] for i in order))
            assert obs.indices() == list(order)
            assert obs._replace(selected=obs.selected * 2).indices() is None
            assert obs._replace(available=selected + selected[:1]).indices() is None
            assert obs._replace(selected=(("different", "1"),)).indices() is None
            assert obs._replace(selected=(("same", ""),)).indices() is None
            assert obs._replace(selected=()).indices() is None


@pytest.mark.parametrize("bad", [False, 0.0, -1, 2**65])
def test_binding_rejects_indices_before_conversion(bad):
    with pytest.raises((TypeError, OverflowError)):
        native.inventory_v8([b"a"], [], [b"a"], [bad])


@pytest.mark.parametrize("routine", ["binding_v8", "inventory_v8"])
@pytest.mark.parametrize("answer", [[False], [1], None])
def test_inconsistent_native_answer_cannot_fall_through_to_legacy_training(
    monkeypatch, routine, answer
):
    planner = NativePlanner()
    monkeypatch.setattr(native, routine, lambda *_: answer)
    with (
        d.using(planner.recovery),
        e.using(_receipt(_document())),
        pytest.raises(ChemRefineError, match="planner"),
    ):
        _split(_input())
