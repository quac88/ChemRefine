"""Compare workflow consumers using the real extension and the Python reference."""

# ruff: noqa: S101 -- regression assertions
from dataclasses import replace
from itertools import product
from typing import get_args

import _chemrefine_planner_test as native
import numpy as np
import pytest
from native_planner import NativePlanner
from test_engines_mlip_training import _labelled
from test_nms import _h2, _modes

from chemrefine import _decisions as d
from chemrefine import _handoff as h
from chemrefine import _scientific as s
from chemrefine import filtering, nms
from chemrefine.config import EnergyType, MinSample
from chemrefine.engines.mlip.train.base import split_structures
from chemrefine.errors import ChemRefineError, ConfigError
from chemrefine.state import StepResults


@pytest.mark.parametrize("kind", [None, *get_args(EnergyType)])
@pytest.mark.parametrize("grouped", [False, True])
def test_every_combination_of_energy_fields(kind, grouped):
    """Keep distinct occurrences of one ID, including ties and legacy byte sequences."""
    rows = tuple(
        replace(
            _h2("repeat", energy=energy),
            gibbs_hartree=gibbs,
            enthalpy_hartree=enthalpy,
            energy_zpe_hartree=zpe,
            parent_id=("z", "a", None, "\ud800")[i % 4],
        )
        for i, (energy, gibbs, enthalpy, zpe) in enumerate(product((None, -1.0), repeat=4))
    )
    sample = (
        None
        if kind is None
        else MinSample(method="min", count=0, by_parent=grouped, energy_type=kind)
    )
    planner = NativePlanner()
    for decide in (None, planner.recovery):
        with d.using(decide):
            selected = filtering.apply(StepResults(rows), sample).structures
        size = 16 if kind is None else 8 if kind == "electronic" else 4
        assert len(selected) == size
        if decide is None:
            reference = [id(row) for row in selected]
        else:
            assert [id(row) for row in selected] == reference
    assert "selection" in planner.decisions


@pytest.mark.parametrize(
    "required, verdict",
    [
        ((("a", "1"), ("a", "2")), "match"),
        ((("a", "2"), ("a", "1")), "revision"),
        ((("a", None), ("a", "1")), "revision"),
        ((("a", None), ("b", "2")), "order"),
        ((("a", "1"),), "count"),
        ((("a", "1"), ("a", "\u2003")), "unverified"),
    ],
)
def test_repeated_parent_evidence(required, verdict):
    with d.using(NativePlanner().recovery):
        assert h.Parents((("a", "1"), ("a", "2")), required).check() == verdict


@pytest.mark.parametrize("strict", [False, True])
def test_first_unusable_training_label(strict):
    origin = s.Provenance("frame", "xyz", "state", "settings", "final", "attempt")
    good = s.Label(origin, ("H1", "H2"), (0, 1))
    other = good._replace(provenance=origin._replace(attempt="retry"))
    legacy = s.Label(None, (), ())
    evidence = {
        "match": s.Pair(good, good),
        "unverified": s.Pair(legacy, legacy),
        "conflict": s.Pair(good, other),
        "missing-energy": s.Pair(None, good),
        "missing-forces": s.Pair(good, None),
    }
    with d.using(NativePlanner().recovery):
        for statuses in product(evidence, repeat=3):
            wanted = next(
                (
                    (i, x)
                    for i, x in enumerate(statuses)
                    if x != "match" and (strict or x != "unverified")
                ),
                None,
            )
            assert (
                h.training(map(evidence.__getitem__, statuses), require_verified=strict) == wanted
            )


@pytest.mark.parametrize("n", [1, 2, 3, 5, 10, 21])
@pytest.mark.parametrize("valid,test", [(0, 0), (0.001, 0.5), (0.3, 0.2), (0.6, 0.4)])
def test_train_split_preserves_every_seeded_occurrence(n, valid, test):
    rows = [_labelled(str(i)) for i in range(n)]
    planner = NativePlanner()

    def split(decide):
        with d.using(decide):
            try:
                parts = split_structures(rows, valid_fraction=valid, test_fraction=test, seed=822)
            except ConfigError as exc:
                return str(exc)
        ordered = parts.train + parts.valid + parts.test
        assert [int(row.id) for row in ordered] == np.random.default_rng(822).permutation(
            n
        ).tolist()
        return tuple(
            tuple(row.id for row in group) for group in (parts.train, parts.valid, parts.test)
        )

    assert split(None) == split(planner.recovery)
    assert {"training", "partition"} <= set(planner.decisions)


@pytest.mark.parametrize("target", ["random", "minimum"])
@pytest.mark.parametrize("freq", [None, {}, {1: -88.0}])
@pytest.mark.parametrize(
    "tensor",
    [
        None,
        _modes(1),
        _modes(2)[:1],
        _modes(2)[:, :, 0],
        _modes(2) * 0,
        _modes(2) * np.nan,
        _modes(2),
    ],
    ids=["absent", "short", "wrong-shape", "wrong-rank", "missing-column", "nonfinite", "ok"],
)
def test_frequency_consumer_keeps_warnings_and_geometries(caplog, tensor, freq, target):
    row = replace(_h2("a"), normal_modes=tensor, frequencies=freq, imaginary_freqs={1: -88.0})
    planner = NativePlanner()

    def observe(decide):
        caplog.clear()
        with d.using(decide):
            children = nms._children_for(row, nms.NmsOptions(target=target, seed=7))
        return caplog.messages, [(c.id, c.parent_id, c.atoms.positions.tobytes()) for c in children]

    assert observe(None) == observe(planner.recovery)
    assert "modes" in planner.decisions
    if tensor is not None and tensor.ndim == 3 and target == "minimum":
        assert "column" in planner.decisions


@pytest.mark.parametrize(
    "function, args",
    [
        (native.training_v7, (["unrecognized"], True)),
        (native.selection_v7, ([], "free", False)),
        (native.partition_v7, (True, 0, 0, False)),
        (native.partition_v7, (2, -1, 0, False)),
        (native.column_v7, (False, 2, [2, 3], [2, 3])),
        (native.column_v7, (0, 1, [True, 3], [1, 3])),
        (native.column_v7, (0, 1, [1, 3], [True, 3])),
        (native.column_v7, (2**65, 2, [2, 3], [2, 3])),
    ],
)
def test_invalid_binding_inputs_are_refused(function, args):
    with pytest.raises((ValueError, TypeError, OverflowError)):
        function(*args)


@pytest.mark.parametrize(
    "method,observation,expected,bad",
    [
        ("selection_v7", h.Selection((), None, False), ([[0]], []), ([[False]], [])),
        ("selection_v7", h.Selection((), None, False), ([], [1]), ([], [True])),
        ("selection_v7", h.Selection((), None, False), ([], []), (((),), [])),
        ("training_v7", h.Training(("conflict",), True), (0, "conflict"), (False, "conflict")),
        ("partition_v7", h.Partition(2, 0, 0, True), (1, 2), (True, 2)),
        ("parents_v7", h.Parents((), ()), "match", "unverified"),
        ("modes_v7", h.Modes(True, True, False), "missing-frequencies", "ready"),
        ("column_v7", h.Column(1, 1, (2, 3), (2, 3)), "outside", "ready"),
    ],
)
def test_corrupt_answers_stop_the_consumer(monkeypatch, method, observation, expected, bad):
    planner = NativePlanner()
    monkeypatch.setattr(native, method, lambda *_: bad)
    with (
        d.using(planner.recovery),
        pytest.raises(ChemRefineError, match=type(observation).__name__),
    ):
        d.choose(observation, expected)
