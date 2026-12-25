"""Molecular geometry actions distinguish hypotheses, observations and selection."""

from __future__ import annotations

import math
from copy import deepcopy

import pytest

from chemrefine import role_geometry as geom
from chemrefine import role_observations as observations
from chemrefine.errors import ConfigError
from chemrefine.role_numbers import portable_digest as digest


@pytest.fixture(scope="module")
def examples():
    return geom.examples()


def _case(examples, code):
    row = deepcopy(examples[code])
    return row["inputs"], row["settings"]


@pytest.mark.parametrize("code", [f"T{i}" for i in range(49, 62)])
def test_every_role_refuses_unknown_controls_and_replays_without_changes(examples, code):
    x, s = _case(examples, code)
    expected = geom.evaluate(code, x, s)
    assert expected == geom.evaluate(code, x, s)
    assert (x, s) == _case(examples, code)
    for arg in (x, s):
        arg["ignored"] = True
        with pytest.raises(ConfigError):
            geom.evaluate(code, x, s)
        del arg["ignored"]


@pytest.mark.parametrize("invalid", [False, "bond_order", -1, float("inf")])
def test_contact_measurement_does_not_assign_bonds(examples, invalid):
    x, s = _case(examples, "T50")
    graph = geom.evaluate("T50", x, s)
    assert graph["D34"]["decision"] == "unresolved"
    assert graph["D34"]["accepted"] is None
    assert graph["D33"]["edges"] == [["H1", "H2"]]
    assert graph["D35"]["pairs"][0]["angstrom"] == pytest.approx(0.72)
    assert geom.evaluate("T51", x, {})["D35"] == graph["D35"]
    with pytest.raises(ConfigError):
        geom.evaluate("T51", x, {"scale": invalid})


@pytest.mark.parametrize(
    "change", ["geometry", "edge", "distance", "candidate", "type", "reason", "no_graph", "repeat"]
)
def test_topology_requires_geometry_bound_candidates(examples, change):
    x, s = _case(examples, "T52")
    if change == "geometry":
        x["D01"]["xyz"][1][1] = 1
    elif change == "edge":
        x["D33"]["edges"][0][0] = "bogus"
    elif change == "distance":
        x["D35"]["pairs"][0]["angstrom"] = 1
    elif change == "candidate":
        x["D34"]["candidates"] = []
    elif change == "type":
        x["D33"]["scope"] = "full covalent graph"
    elif change == "reason":
        s["reason"] = " "
    elif change == "no_graph":
        del x["D33"]
    else:
        x["D33"]["edges"].append(["H2", "H1"])
    with pytest.raises(ConfigError):
        geom.evaluate("T52", x, s)


def test_review_revisions_can_withhold_without_a_graph(examples):
    x, s = _case(examples, "T52")
    initial = geom.evaluate("T52", x, s)["D34"]
    assert initial["previous"] == digest(x["D34"])
    assert initial["accepted"] == digest(x["D33"])
    x = {"D01": x["D01"], "D13": x["D13"], "D34": initial}
    revised = geom.evaluate("T52", x, {"decision": "reject", "reason": "Missing scope"})["D34"]
    assert revised["accepted"] is None and revised["previous"] == digest(initial)


@pytest.mark.parametrize(
    "defect",
    [
        "wrong isotope",
        "duplicate",
        "unknown",
        "partial",
        "coincide",
        "periodic",
        "bad axes",
        "too many",
        "repeated IDs",
    ],
)
def test_correspondence_checks_isotopes_and_both_inventories(examples, defect):
    x, s = _case(examples, "T49")
    right = x["D01"]["right"]
    if defect == "wrong isotope":
        right["atoms"][0]["isotope"] = 2
    elif defect == "duplicate":
        s["mapping"]["H1"] = "H2"
    elif defect == "unknown":
        right["atoms"][0]["element"] = "Xx"
    elif defect == "partial":
        del s["mapping"]["H3"]
    elif defect == "coincide":
        right["xyz"][0] = right["xyz"][1]
    elif defect == "periodic":
        right["pbc"] = True
    elif defect == "bad axes":
        right["xyz"][0] = [1.0]
    elif defect == "too many":
        right["atoms"] *= 100
    else:
        right["atoms"][2]["id"] = "H1"
    with pytest.raises(ConfigError):
        geom.evaluate("T49", x, s)


def _trajectory():
    row = observations.examples()["T19"]
    d15 = observations.evaluate("T19", row["inputs"], row["settings"])["D15"]
    assert d15["time_fs"] == [0.0, 1.0, 2.0]
    frames = d15["frames"]
    # Two samples establish the baseline, then a change persists for two samples.
    frames[1]["xyz"] = deepcopy(frames[0]["xyz"])
    frames[2]["xyz"][1][2] = 1.45
    frames.append({**deepcopy(frames[-1]), "id": "d"})
    d15["time_fs"].append(3.0)
    d15["step"].append(6)
    return {"D15": d15, "D13": {"policy": "isolated contact analysis"}}


def test_contact_persistence_requires_baseline_and_continuous_support():
    x = _trajectory()
    s = {"reaction": "dissociation", "persistence": 2}
    row = geom.evaluate("T53", x, s)["D36"]
    assert row["event_status"] == "geometric candidates only"
    assert row["events"] == [
        {
            "atoms": ["H1", "H2"],
            "contact": False,
            "segment": "run-1",
            "start_fs": 2.0,
            "supported_through_fs": 3.0,
        }
    ]
    assert row["edits"] == {"broken": [["H1", "H2"]], "formed": []}
    x["D01"] = x["D15"]["frames"][0]
    assert geom.evaluate("T53", x, {**s, "persistence": 3})["D36"]["events"] == []
    x["D15"]["frames"][3]["xyz"] = x["D01"]["xyz"]
    assert geom.evaluate("T53", x, s)["D36"]["events"] == []


@pytest.mark.parametrize(
    "damage", ["clock", "step", "pbc", "gap", "identity", "hold", "repeat", "start"]
)
def test_trajectory_gap_order_and_periodicity_block_events(damage):
    x = _trajectory()
    d = x["D15"]
    s: dict[str, object] = {"reaction": "change"}
    if damage == "clock":
        d["time_fs"][1] = 1.1
    elif damage == "step":
        d["step"][3] += 1
    elif damage == "pbc":
        d["pbc"][0] = True
    elif damage == "gap":
        d["continuity"] = "missing"
    elif damage == "identity":
        d["frames"][2]["atoms"] = list(reversed(d["frames"][2]["atoms"]))
    elif damage == "hold":
        s["persistence"] = 1
    elif damage == "repeat":
        d["frames"][3]["id"] = "c"
    else:
        x["D01"] = d["frames"][1]
    with pytest.raises(ConfigError):
        geom.evaluate("T53", x, s)


def test_reaction_comparison_separates_motion_and_endpoint_claims(examples):
    x, s = _case(examples, "T54")
    result = geom.evaluate("T54", x, s)["D37"]
    assert result["endpoint_match"] and result["motion"] == "not evaluated"
    assert result["event_status"] == "endpoint difference only"
    assert result["path_coverage"] == "not evaluated"
    spec = {"structure_ref": "candidate", "state_ref": "doublet", "evaluation_id": "eval"}
    x["D16"] = {
        **spec,
        "complete": True,
        "converged": True,
        "candidate_class": "first-order saddle",
        "imaginary_indices": [0],
    }
    with pytest.raises(ConfigError):
        geom.evaluate("T54", x, s)
    pairs = [{"atoms": ["H1", "H2"], "derivative": 0.3}]
    x["D17"] = {
        **spec,
        "mode_index": 0,
        "frequency_cm1": -320.0,
        "is_imaginary": True,
        "pair_projections": pairs,
    }
    assert geom.evaluate("T54", x, s)["D37"]["motion"] == "inconclusive"
    pairs.append({"atoms": ["H3", "H2"], "derivative": -0.1})
    for sign in (1, -1):
        pairs[0]["derivative"] = 0.3 * sign
        pairs[1]["derivative"] = -0.1 * sign
        assert geom.evaluate("T54", x, s)["D37"]["motion"] == "consistent"
    pairs[1]["derivative"] = -0.1
    assert geom.evaluate("T54", x, s)["D37"]["motion"] == "inconsistent"
    x["D17"]["evaluation_id"] = "other"
    with pytest.raises(ConfigError):
        geom.evaluate("T54", x, s)
    del x["D16"], x["D17"]
    x["D12"]["edits"]["formed"] = []
    assert not geom.evaluate("T54", x, s)["D37"]["endpoint_match"]
    x["D36"]["edits"]["formed"] = []
    with pytest.raises(ConfigError):
        geom.evaluate("T54", x, s)


def test_rigid_assembly_preserves_internal_geometry_and_provenance(examples):
    x, s = _case(examples, "T56")
    s["right"] = [
        {
            "atoms": ["H1", "H2", "H3"],
            "rotation": [[0, -1, 0], [1, 0, 0], [0, 0, 1]],
            "translation": [10.0, 1.0, 0.0],
        }
    ]
    result = geom.evaluate("T56", x, s)
    assert result["D01"]["right"]["xyz"][1] == pytest.approx([10, 1.72, 0])
    assert result["D38"]["source"] == digest(x["D01"])
    assert result["D32"]["placements"] == s
    x["D10"]["multiplicity"] = 1
    with pytest.raises(ConfigError):
        geom.evaluate("T56", x, s)


@pytest.mark.parametrize(
    "damage", ["mirror", "stretch", "missing", "repeat", "extra", "unreviewed"]
)
def test_assembly_refuses_ambiguous_or_nonrigid_placement(examples, damage):
    x, s = _case(examples, "T56")
    placement = s["left"][0]
    if damage == "mirror":
        placement["rotation"][0][0] = -1
    elif damage == "stretch":
        placement["rotation"][0][0] = 1.1
    elif damage == "missing":
        placement["atoms"].pop()
    elif damage == "repeat":
        placement["atoms"].append("H1")
    elif damage == "extra":
        placement["translation"].append(1)
    else:
        x["D34"]["right"]["decision"] = "unresolved"
    with pytest.raises(ConfigError):
        geom.evaluate("T56", x, s)


def _symmetry(examples, *, limit=10, anchors=None):
    """Three equivalent atoms with independent atom ID namespaces on both sides."""
    x, settings = _case(examples, "T56")
    sides = x["D01"]
    coords = [[0.0, 0.0, 0.0], [3.0, 0.0, 0.0], [0.0, 3.0, 0.0]]
    sides["left"]["xyz"] = coords
    # The right triangle rotated by 90 degrees around z, offset from the left plane.
    sides["right"]["xyz"] = [[0.0, 0.0, 1.0], [0.0, 3.0, 1.0], [-3.0, 0.0, 1.0]]
    sides["right"]["atoms"] = [
        {**atom, "id": name}
        for atom, name in zip(sides["right"]["atoms"], ["A", "B", "C"], strict=True)
    ]
    settings["right"] = [{**settings["right"][0], "atoms": ["A", "B", "C"]}]
    graphs = {}
    decisions = {}
    for side, frame in sides.items():
        context = {"D01": frame, "D13": x["D13"]}
        proposal = geom.evaluate("T50", context, {})
        graphs[side] = proposal["D33"]
        decisions[side] = geom.evaluate(
            "T52",
            {**context, **proposal},
            {"decision": "accept", "reason": "Checked pair contacts"},
        )["D34"]
    x["D34"] = decisions
    x["D33"] = graphs
    x["D12"] = {"reaction": "symmetry", "complete": True, "anchors": anchors or {}}
    mapping = {"H1": "A", "H2": "B", "H3": "C"}
    x["D12"] = geom.evaluate("T55", x, {"mapping": mapping})["D12"]
    del x["D33"]
    pair = geom.evaluate("T56", x, settings)["D38"]
    del x["D01"], x["D10"]
    x.update(D33=graphs, D38=pair)
    x.update(geom.evaluate("T57", x, {"limit": limit}))
    del x["D33"], x["D34"]
    return x


def test_enumeration_bound_independent_hydrogen_ids_and_inverse_projection(examples):
    bounded = _symmetry(examples, limit=4)
    assert not bounded["D32"]["complete"] and len(bounded["D32"]["maps"]) == 4
    x = _symmetry(examples)
    assert x["D32"]["complete"] and len(x["D32"]["maps"]) == 6
    anchored = _symmetry(examples, anchors={"H1": "A"})
    assert anchored["D32"]["complete"] and len(anchored["D32"]["maps"]) == 2
    del x["D12"]
    result = geom.evaluate("T58", x, {"index": 3})
    assert result["D32"]["rows"] == [1, 2, 0]
    assert result["D32"]["inverse_rows"] == [2, 0, 1]
    ordered = result["D38"]["right"]
    assert [atom["id"] for atom in ordered["atoms"]] == ["B", "C", "A"]
    assert ordered["xyz"] == [[0.0, 3.0, 1.0], [-3.0, 0.0, 1.0], [0.0, 0.0, 1.0]]
    assert result["D38"]["originals"] == x["D38"]
    with pytest.raises(ConfigError):
        geom.evaluate("T58", {**x, "D38": result["D38"]}, {"index": 3})
    with pytest.raises(ConfigError):
        geom.evaluate("T58", x, {"index": True})
    x["D32"]["maps"][3]["map"]["H1"] = "A"
    with pytest.raises(ConfigError):
        geom.evaluate("T58", x, {"index": 3})


def _rankable(x):
    context = {"D12": x["D12"], "D13": x["D13"]}
    pairs = []
    scores = []
    for k in range(len(x["D32"]["maps"])):
        pair = geom.evaluate(
            "T58", {"D38": x["D38"], "D32": x["D32"], "D13": x["D13"]}, {"index": k}
        )["D38"]
        path = geom.evaluate("T59", {**context, "D38": pair}, {"images": 4})["D14"]
        score = geom.evaluate("T60", {**context, "D38": pair, "D14": path}, {})["D39"]
        pairs.append(pair)
        scores.append(score)
    return {**context, "D39": scores[::-1], "D38": pairs}


def test_selection_of_ties_partial_and_empty_groups_with_explicit_outcomes(examples):
    data = _rankable(_symmetry(examples, anchors={"H1": "A"}))
    result = geom.evaluate("T61", data, {})
    assert result["D18"]["complete"]
    assert result["D18"]["ties"]
    assert sorted(result["D18"]["selected"]) == sorted(map(digest, data["D38"]))
    assert result["D18"]["selected"] == [digest(pair) for pair in result["D38"]]
    data["D12"]["failures"] = ["before-path"]
    withheld = geom.evaluate("T61", data, {})
    assert not withheld["D18"]["complete"] and not withheld["D38"]
    assert withheld["D18"]["failures"] == ["before-path"]
    assert geom.evaluate("T61", data, {"allow_partial": True})["D38"]
    bounded = _rankable(_symmetry(examples, limit=1))
    assert not geom.evaluate("T61", bounded, {})["D38"]
    assert len(geom.evaluate("T61", bounded, {"allow_partial": True})["D38"]) == 1
    assert geom.evaluate("T61", {**bounded, "D38": [], "D39": []}, {})["D18"]["selected"] == []


@pytest.mark.parametrize(
    "damage",
    [
        "method",
        "count",
        "gap",
        "wrong-axis",
        "partial",
        "reorder",
        "coordinates",
        "reaction",
        "stale-pair",
    ],
)
def test_incomplete_or_changed_paths_are_never_scored(examples, damage):
    x, s = _case(examples, "T60")
    path = x["D14"]
    if damage == "method":
        path["method"] = "unknown"
    elif damage == "count":
        path["count"] = 3
    elif damage == "gap":
        path["images"].pop(2)
    elif damage == "wrong-axis":
        path["images"][1]["atoms"][0]["isotope"] = 2
    elif damage == "partial":
        path["complete"] = False
    elif damage == "reorder":
        path["images"].reverse()
    elif damage == "coordinates":
        path["images"][1]["xyz"][0][0] += 1
    elif damage == "reaction":
        x["D12"]["reaction"] = "other"
    else:
        x["D38"]["right"]["xyz"][1][0] += 1
    with pytest.raises(ConfigError):
        geom.evaluate("T60", x, s)


@pytest.mark.parametrize(
    "field,invalid",
    [
        ("reaction", "other"),
        ("metric", "mass weighted"),
        ("path", "0" * 64),
        ("unit", "hartree"),
        ("value", 0),
        ("value", False),
        ("value", -1),
        ("value", math.nan),
        ("count", 3),
        ("pair", "foreign"),
    ],
)
def test_selection_requires_exact_score_and_reaction(examples, field, invalid):
    x, s = _case(examples, "T61")
    x["D39"][field] = invalid
    with pytest.raises(ConfigError):
        geom.evaluate("T61", x, s)


def test_scoring_is_geometric_and_reports_no_energy(examples):
    x, s = _case(examples, "T60")
    score = geom.evaluate("T60", x, s)["D39"]
    assert score["value"] == pytest.approx(math.sqrt(0.76**2 + 0.76**2))
    assert score["metric"] == "cartesian-3N"
    assert score["unit"] == "angstrom"
    assert score["path"] == digest(x["D14"])
    assert "energy" not in score


def test_provisional_anchors_constrain_the_subsequent_full_map(examples):
    x, _ = _case(examples, "T55")
    # Only H1-H2 is reviewed as a changing pair. Two spectator identities
    # remain interchangeable until the full, edit-aware search.
    for side, frame in x["D01"].items():
        frame["atoms"].append({"id": "H4", "element": "H", "isotope": 0})
        frame["xyz"].append([8.0, 0.0, 0.0])
        if side == "right":
            frame["xyz"][2] = [4.0, 0.0, 0.0]
        context = {"D01": frame, "D13": x["D13"]}
        graph = geom.evaluate("T50", context, {})
        x["D33"][side] = graph["D33"]
        x["D34"][side] = geom.evaluate(
            "T52",
            {**context, **graph},
            {"decision": "accept", "reason": "Checked reactant centre."},
        )["D34"]
    x["D10"] = {"charge": 0, "multiplicity": 1}
    anchors = {"H1": "H1", "H2": "H2"}
    hypothesis = geom.evaluate("T55", x, {"mapping": anchors})["D12"]
    assert hypothesis["anchors"] == anchors
    assert hypothesis["edits"] == {"broken": [["H1", "H2"]], "formed": []}
    x["D12"] = hypothesis
    with pytest.raises(ConfigError):
        geom.evaluate("T55", x, {"mapping": {"H1": "H1", "H2": "H1"}})
    x["D12"]["edits"]["broken"] = []
    with pytest.raises(ConfigError):
        geom.evaluate("T55", x, {"mapping": anchors})
