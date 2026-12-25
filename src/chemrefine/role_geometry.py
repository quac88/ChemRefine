"""Finite molecular evidence, correspondence and mapped endpoint operations.

The local format uses isolated XYZ frames in angstrom, atom IDs and explicit
correspondence. Candidate graphs are unweighted contact hypotheses. Nothing
here infers formal bond orders, transition states or reaction mechanisms.
"""

from __future__ import annotations

import itertools
import math
from collections.abc import Iterator
from copy import deepcopy
from typing import Annotated, Any, Literal

import numpy as np
from ase.data import atomic_numbers, covalent_radii
from pydantic import BaseModel, ConfigDict, Field

from chemrefine.catalog_models import canonical
from chemrefine.errors import ConfigError
from chemrefine.role_numbers import portable_digest as digest

Row = dict[str, Any]
Name = Annotated[str, Field(pattern=r"^[A-Za-z0-9][A-Za-z0-9_.-]{0,79}$")]


class _Model(BaseModel):
    """A closed record in an explicitly supported coordinate convention."""

    model_config = ConfigDict(strict=True, extra="forbid", allow_inf_nan=False)


class _Atom(_Model):
    """A local nucleus identity. Zero means no isotope specification."""

    id: Name
    element: Name
    isotope: int = Field(default=0, ge=0, le=400)


class _Frame(_Model):
    """An isolated, finite, ordered geometry."""

    id: Name
    atoms: list[_Atom] = Field(min_length=1, max_length=96)
    xyz: list[list[float]] = Field(min_length=1, max_length=96)
    unit: Literal["angstrom"]


def _require(ok: object, reason: str) -> None:
    """Turn unmet scientific preconditions into actionable refusals."""
    if not ok:
        raise ConfigError(reason)


class _Clock(_Model):
    """Single, isolated D15 segment with a complete, explicit acquisition clock."""

    frames: list[_Frame] = Field(min_length=2, max_length=256)
    time_fs: list[float]
    step: list[Annotated[int, Field(ge=0)]]
    timestep_fs: float = Field(gt=0)
    stride: int = Field(gt=0)
    continuity: Literal["complete"]
    segment: Name
    state_ref: Name
    ensemble: Name
    initial_conditions: Name
    pbc: list[bool] = Field(min_length=3, max_length=3)


class _State(_Model):
    """One conserved spin and charge scope for both sides of this route."""

    id: Name | None = None
    charge: int
    multiplicity: int = Field(ge=1)


class _Placement(_Model):
    """One rigid transform acting on an explicit set of local atom IDs."""

    atoms: list[Name] = Field(min_length=1, max_length=96)
    rotation: list[list[float]]
    translation: list[float]


class _Assignment(_Model):
    """A graph selection is specific to a geometry and an offered hypothesis."""

    frame: str
    candidates: list[str]
    decision: Literal["accept", "reject", "unresolved"]
    accepted: str | None
    previous: str | None = None
    reason: str | None = None


class _Graph(_Model):
    """This consumer only knows how to use unweighted contact edges."""

    frame: str
    edges: list[list[Name]]
    scope: Literal["two-centre contacts"]


class _Reaction(_Model):
    """One comparison group with an explicit account of omissions."""

    reaction: Name
    edits: dict[str, list[list[Name]]] | None = None
    state: str | None = None
    hypothesis: str | None = None
    anchors: dict[Name, Name] = Field(default_factory=dict)
    complete: bool = False
    failures: list[Name] = Field(default_factory=list)


def _fields(row: Row, required: str, optional: str = "") -> None:
    """Reject unsupported controls instead of computing an unintended protocol."""
    keys = set(required.split())
    _require(
        isinstance(row, dict) and keys <= row.keys() <= keys.union(optional.split()),
        "Check role input and setting names against the selected interface.",
    )


def _number(value: Any) -> float:
    """Booleans and strings are not measured values."""
    _require(type(value) in (int, float) and math.isfinite(value), "Expected a finite scalar.")
    return float(value)


def _name(value: Any) -> str:
    """Require one printable local revision ID, without paths or expressions."""
    return str(_Reaction(reaction=value).reaction)


def _state(record: Row, frame: Row) -> str:
    """Validate a common molecular state against all electrons."""
    state = _State.model_validate(record)
    n = sum(atomic_numbers[a["element"]] for a in frame["atoms"]) - state.charge
    spin = state.multiplicity - 1
    _require(
        n >= spin and (n - spin) % 2 == 0, "Check total charge and spin for the endpoint inventory."
    )
    return digest(record)


def _frame(value: object) -> Row:
    """Validate inventory and coordinates before using an atom identifier."""
    frame = _Frame.model_validate(value)
    _require(
        len({a.id for a in frame.atoms}) == len(frame.atoms) == len(frame.xyz),
        "Provide distinct atom IDs and one coordinate per nucleus.",
    )
    for a, point in zip(frame.atoms, frame.xyz, strict=True):
        _require(
            atomic_numbers.get(a.element, 0)
            and (not a.isotope or a.isotope >= atomic_numbers[a.element])
            and len(point) == 3
            and max(map(abs, point)) <= 1e6,
            "Use known elements and finite XYZ triples in angstrom.",
        )
    _require(
        all(math.dist(i, j) > 1e-6 for i, j in itertools.combinations(frame.xyz, 2)),
        "Coincident nuclei require a revised geometry or path.",
    )
    return frame.model_dump()


def _atoms(frame: Row) -> dict[str, tuple[str, int]]:
    """Return the immutable chemical inventory by local ID."""
    return {a["id"]: (a["element"], a["isotope"]) for a in frame["atoms"]}


def _map(a: Row, b: Row, mapping: dict[str, str]) -> Row:
    """Check a claimed bijection without selecting a symmetry representative."""
    left, right = _atoms(a), _atoms(b)
    _require(
        mapping.keys() == left.keys()
        and len(left) == len(right)
        and set(mapping.values()) == right.keys()
        and all(left[k] == right[v] for k, v in mapping.items()),
        "The map must cover both inventories exactly and preserve each element and isotope.",
    )
    return {
        "source": digest(a),
        "target": digest(b),
        "map": mapping,
        "rows": [list(right).index(mapping[key]) for key in left],
        "inverse_rows": [[mapping[k] for k in left].index(atom) for atom in right],
    }


def _edge(edge: list[str], ids: set[str]) -> tuple[str, str]:
    """Canonicalize an unordered, two-centre contact in a declared inventory."""
    _require(
        isinstance(edge, list) and len(edge) == 2 and len(set(edge)) == 2 and set(edge) <= ids,
        "Invalid contact or atom reference.",
    )
    return min(edge), max(edge)


def _contacts(frame: Row, factor: float) -> Row:
    """Measure all distances, recording the exact heuristic used for comparison."""
    _require(0.5 <= _number(factor) <= 2.0, "Choose a covalent-radius scale between 0.5 and 2.")
    measurements = []
    for i, j in itertools.combinations(range(len(frame["atoms"])), 2):
        a, b = frame["atoms"][i], frame["atoms"][j]
        cutoff = factor * sum(float(covalent_radii[atomic_numbers[x["element"]]]) for x in (a, b))
        length = math.dist(frame["xyz"][i], frame["xyz"][j])
        measurements.append(
            {
                "pair": sorted((a["id"], b["id"])),
                "angstrom": length,
                "cutoff": cutoff,
                "contact": length <= cutoff,
            }
        )
    return {
        "frame": digest(frame),
        "method": "scaled covalent radii",
        "scale": factor,
        "pairs": measurements,
    }


def _topology(role: str, x: Row, s: Row) -> Row:
    """Separate measured evidence from proposed and reviewed connectivity."""
    frame = _frame(x["D01"])
    if role == "T52":
        decision = x["D34"]
        _Assignment.model_validate(decision)
        _require(
            decision["frame"] == digest(frame), "The proposal belongs to a different geometry."
        )
        verdict = s["decision"]
        _require(
            verdict in ("accept", "reject", "unresolved")
            and isinstance(s["reason"], str)
            and s["reason"].strip(),
            "Record the review decision and its reason.",
        )
        graph = x.get("D33")
        chosen = None
        if "D35" in x:
            data = x["D35"]
            _require(
                data == _contacts(frame, data["scale"]),
                "Distance evidence differs from this geometry.",
            )
        if graph is not None:
            _graph_edges(graph, frame)
            _require(digest(graph) in decision["candidates"], "Use an offered candidate graph.")
        if verdict == "accept":
            _require(graph, "Choose an offered graph for this geometry before accepting.")
            chosen = digest(graph)
        return {
            "D34": {
                **decision,
                "decision": verdict,
                "accepted": chosen,
                "previous": digest(decision),
                "reason": s["reason"],
            }
        }
    data = _contacts(frame, s.get("scale", 1.2))
    if role == "T51":
        return {"D35": data}
    edges = [p["pair"] for p in data["pairs"] if p["contact"]]
    graph = {"frame": digest(frame), "edges": edges, "scope": "two-centre contacts"}
    return {
        "D33": graph,
        "D34": {
            "frame": digest(frame),
            "candidates": [digest(graph)],
            "decision": "unresolved",
            "accepted": None,
        },
        "D35": data,
    }


def _graph_edges(graph: Row, frame: Row) -> set[tuple[str, str]]:
    """Validate every edge against the exact local atom namespace."""
    item = _Graph.model_validate(graph)
    _require(item.frame == digest(frame), "The graph refers to another frame.")
    edges = {_edge(e, set(_atoms(frame))) for e in item.edges}
    _require(len(edges) == len(item.edges), "Duplicate contact in graph.")
    return edges


def _reviewed(d: Row, frame: Row) -> str:
    """Require an explicit reason and a prior review revision."""
    item = _Assignment.model_validate(d)
    _require(
        item.frame == digest(frame)
        and item.decision == "accept"
        and item.accepted in item.candidates
        and item.previous
        and item.reason
        and item.reason.strip(),
        "Supply reviewed graphs for both endpoints.",
    )
    return str(item.accepted)


def _graphs(a: Row, b: Row, x: Row) -> tuple[set[tuple[str, str]], set[tuple[str, str]]]:
    """Only compare reviewed graphs bound to the exact frames."""
    graphs = []
    _fields(x["D33"], "left right")
    _fields(x["D34"], "left right")
    for side, f in (("left", a), ("right", b)):
        g = x["D33"][side]
        d = x["D34"][side]
        _require(_reviewed(d, f) == digest(g), "The chosen graph is not the reviewed version.")
        graphs.append(_graph_edges(g, f))
    return graphs[0], graphs[1]


def _edits(
    graphs: tuple[set[tuple[str, str]], set[tuple[str, str]]], mapping: dict[str, str]
) -> Row:
    """Express each change using stable IDs from the left side."""
    left, right = graphs
    inv = {v: k for k, v in mapping.items()}
    product = {tuple(sorted((inv[u], inv[v]))) for u, v in right}
    return {
        "broken": [list(e) for e in sorted(left - product)],
        "formed": [list(e) for e in sorted(product - left)],
    }


def _tracking(x: Row, s: Row) -> Row:
    """Track sustained contact changes within one measured, uninterrupted clock.

    Contact persistence is geometric support, not an assertion of chemistry.
    A gap, restart, periodic image or inventory change requires a new segment.
    """
    clock = _Clock.model_validate(x["D15"])
    frames = [_frame(f) for f in clock.frames]
    first = frames[0]
    _require(
        not any(clock.pbc)
        and len(frames) == len(clock.step) == len(clock.time_fs)
        and len({f["id"] for f in frames}) == len(frames)
        and all(f["atoms"] == first["atoms"] for f in frames)
        and all(b - a == clock.stride for a, b in itertools.pairwise(clock.step))
        and all(
            math.isclose(b - a, clock.stride * clock.timestep_fs, rel_tol=1e-8)
            for a, b in itertools.pairwise(clock.time_fs)
        ),
        "Use a continuous nonperiodic time segment with unchanged atom order and frame IDs.",
    )
    _require("D01" not in x or _frame(x["D01"]) == first, "The trajectory must start at D01.")
    scale = _number(s.get("scale", 1.2))
    hold = s.get("persistence", 2)
    _require(
        type(hold) is int and 2 <= hold <= len(frames),
        "Choose at least two samples for persistence.",
    )
    contacts: list[set[tuple[str, str]]] = []
    for frame in frames:
        data = _contacts(frame, scale)
        contacts.append(
            {(row["pair"][0], row["pair"][1]) for row in data["pairs"] if row["contact"]}
        )
    events: list[Row] = []
    # Establish a baseline only after the same amount of support as a change.
    for pair in sorted(set().union(*contacts)):
        baseline = None
        for n in range(hold - 1, len(frames)):
            state = pair in contacts[n]
            if all((pair in row) == state for row in contacts[n + 1 - hold : n]):
                if baseline is not None and state != baseline:
                    events.append(
                        {
                            "atoms": list(pair),
                            "contact": state,
                            "segment": clock.segment,
                            "start_fs": clock.time_fs[n + 1 - hold],
                            "supported_through_fs": clock.time_fs[n],
                        }
                    )
                    _require(
                        len(events) <= 1024,
                        "Split the segment to inspect more than 1024 contact changes.",
                    )
                baseline = state
    atom_map = {a: a for a in _atoms(first)}
    return {
        "reaction": _name(s["reaction"]),
        "trajectory": digest(x["D15"]),
        "correspondence": _map(first, frames[-1], atom_map),
        "edits": _edits((contacts[0], contacts[-1]), atom_map),
        "events": sorted(events, key=lambda e: e["start_fs"]),
        "persistence": hold,
        "event_status": "geometric candidates only",
        "state_ref": clock.state_ref,
    }


def _motion(x: Row, edits: Row) -> str:
    """Test requested signed distance changes conditional on a matched imaginary mode."""
    stationary, motion = x["D16"], x["D17"]
    _require(
        all(
            _name(stationary[k]) == motion[k]
            for k in ("state_ref", "structure_ref", "evaluation_id")
        )
        and stationary["complete"] is True
        and stationary["converged"] is True
        and stationary["candidate_class"] == "first-order saddle"
        and stationary["imaginary_indices"] == [motion["mode_index"]]
        and motion["is_imaginary"] is True
        and _number(motion["frequency_cm1"]) < 0,
        "Match the complete saddle and imaginary mode by structure, evaluation, state and index.",
    )
    pairs = {}
    for entry in motion["pair_projections"]:
        pair = entry["atoms"]
        key = _edge(pair, {_name(atom) for atom in pair})
        _require(key not in pairs, "Repeated pair in motion evidence.")
        pairs[key] = _number(entry["derivative"])
    # The sign of a normal-mode vector is arbitrary. Require a single
    # consistent phase for every changing distance, never a per-pair choice.
    signed = [
        sign * pairs.get(tuple(edge), 0.0)
        for sign, k in ((1, "broken"), (-1, "formed"))
        for edge in edits[k]
    ]
    if not signed or min(map(abs, signed)) <= 1e-9:
        return "inconclusive"
    return "consistent" if min(signed) * max(signed) > 0 else "inconsistent"


def _assessment(x: Row) -> Row:
    """Report separate claim checks, withholding untested paths and mechanisms."""
    change = x["D36"]
    request = _Reaction.model_validate(x["D12"])
    _require(
        request.reaction == change["reaction"] and request.edits is not None,
        "Choose a matching reaction and an explicit edit hypothesis.",
    )
    _require(
        change["revision"] == digest({k: v for k, v in change.items() if k != "revision"}),
        "Changed endpoint comparison. Re-evaluate T53.",
    )
    _require(("D16" in x) == ("D17" in x), "Provide both saddle and motion evidence.")
    status = change["event_status"]
    _require(
        status in {"endpoint difference only", "geometric candidates only"},
        "A contact difference cannot certify a reaction.",
    )
    edits = change["edits"]
    result = {
        "reaction": request.reaction,
        "endpoint_match": request.edits == edits,
        "event_status": status,
        "change": change["revision"],
        "motion": _motion(x, edits) if "D17" in x else "not evaluated",
        "path_coverage": "not evaluated",
        "mechanism": "not established by endpoint comparison",
    }
    return {"D37": result}


def _hypothesis(a: Row, b: Row, x: Row, proposal: dict[str, str]) -> Row:
    """Allow a provisional reactive centre before choosing spectator assignments.

    A partial hypothesis constrains its named atoms. A later full enumeration
    must reproduce the proposed edits without unexplained spectator changes.
    """
    request = _Reaction.model_validate(x["D12"])
    state = _state(x["D10"], a)
    left, right = _atoms(a), _atoms(b)
    _require(
        request.state in (None, state)
        and sorted(left.values()) == sorted(right.values())
        and len(proposal) >= 1
        and len(set(proposal.values())) == len(proposal)
        and all(k in left and left[k] == right.get(v) for k, v in proposal.items())
        and all(proposal[k] == v for k, v in request.anchors.items()),
        "The provisional correspondence must preserve the anchored inventory and state.",
    )
    graphs = _graphs(a, b, x)
    anchors = request.anchors
    if len(proposal) < len(left):
        anchors = proposal
        graphs = (
            {e for e in graphs[0] if set(e) <= proposal.keys()},
            {e for e in graphs[1] if set(e) <= set(proposal.values())},
        )
    edits = _edits(graphs, proposal)
    _require(
        request.edits in (None, edits),
        "The proposed edit conflicts with the reviewed contact graphs.",
    )
    hypothesis = digest([a, b, x["D33"], x["D34"], proposal])
    return {
        "D12": {
            **x["D12"],
            "edits": edits,
            "state": state,
            "hypothesis": hypothesis,
            "anchors": anchors,
        }
    }


def _change(role: str, x: Row, s: Row) -> Row:
    """Retain separated claims for endpoint change, motion and reaction identity."""
    if role == "T54":
        return _assessment(x)
    if "D15" in x:
        row = _tracking(x, s)
    else:
        _fields(x["D01"], "left right")
        a, b = _frame(x["D01"]["left"]), _frame(x["D01"]["right"])
        if role == "T55":
            return _hypothesis(a, b, x, s["mapping"])
        mapping = _map(a, b, s["mapping"])
        if role == "T49":
            return {"D32": mapping}
        edits = _edits(_graphs(a, b, x), mapping["map"])
        row = {
            "reaction": _name(s["reaction"]),
            "correspondence": mapping,
            "edits": edits,
            "event_status": "endpoint difference only",
        }
    return {"D36": {**row, "revision": digest(row)}}


def _orient(frame: Row, placements: list[Row]) -> Row:
    """Apply explicit rigid placements without distorting any fragment."""
    atoms = _atoms(frame)
    positions = dict(zip(atoms, frame["xyz"], strict=True))
    placed: dict[str, list[float]] = {}
    for item in placements:
        _Placement.model_validate(item)
        rotate = np.asarray(item["rotation"], dtype=float)
        shift = np.asarray(item["translation"], dtype=float)
        _require(
            rotate.shape == (3, 3)
            and shift.shape == (3,)
            and np.allclose(rotate @ rotate.T, np.eye(3), atol=1e-9, rtol=0)
            and np.linalg.det(rotate) > 0,
            "Use proper rotations and three-component translations.",
        )
        for atom in item["atoms"]:
            _require(
                atom not in placed and atom in atoms, "Choose each fragment atom exactly once."
            )
            placed[atom] = (rotate @ positions[atom] + shift).tolist()
    _require(placed.keys() == atoms.keys(), "Place every atom in the assembly.")
    return _frame({**frame, "xyz": [placed[i] for i in atoms]})


def _assembly(x: Row, s: Row) -> Row:
    """Assemble two endpoint complexes using explicit rotations and translations."""
    request = _Reaction.model_validate(x["D12"])
    _fields(x["D01"], "left right")
    _fields(x["D34"], "left right")
    sides = {}
    for side in ("left", "right"):
        frame = _frame(x["D01"][side])
        decision = x["D34"][side]
        _Assignment.model_validate(decision)
        _reviewed(decision, frame)
        sides[side] = _orient(frame, s[side])
    state = _state(x["D10"], sides["left"])
    _require(
        request.state in (None, state)
        and sorted(_atoms(sides["left"]).values()) == sorted(_atoms(sides["right"]).values()),
        "Placement must preserve the state, inventory and isotope labels.",
    )
    pair = {
        "phase": "oriented",
        "reaction": request.reaction,
        "state": state,
        "request": _protocol(request),
        "placements": digest(s),
        "source": digest(x["D01"]),
        "assignments": digest(x["D34"]),
        **sides,
    }
    pair["revision"] = digest(pair)
    return {"D38": pair, "D01": sides, "D32": {"placements": s, "source": digest(x["D01"])}}


def _protocol(request: _Reaction) -> str:
    """Tie all candidates to the same request independent of final outcome accounting."""
    return digest(request.model_dump(exclude={"failures", "complete"}))


def _originals(pair: Row) -> tuple[Row, Row]:
    """Reject double projection or edits to the original placement."""
    _fields(pair, "phase reaction state request placements source assignments left right revision")
    _require(
        pair["phase"] == "oriented"
        and pair["revision"] == digest({k: v for k, v in pair.items() if k != "revision"}),
        "Use the original oriented pair before projecting rows.",
    )
    return _frame(pair["left"]), _frame(pair["right"])


def _mappings(x: Row, s: Row) -> Row:
    """Search bijections jointly, retaining ties and a hard limit on search work."""
    pair = x["D38"]
    request = _Reaction.model_validate(x["D12"])
    _require(
        pair["request"] == _protocol(request) and request.edits is not None,
        "Start from an oriented pair for this edit hypothesis.",
    )
    a, b = _originals(pair)
    left, right = _atoms(a), _atoms(b)
    anchors = request.anchors
    _require(
        sorted(left.values()) == sorted(right.values())
        and len(set(anchors.values())) == len(anchors)
        and all(key in left and left[key] == right.get(v) for key, v in anchors.items()),
        "Check fixed correspondence against both inventories.",
    )
    graphs = _graphs(a, b, x)
    limit = s.get("limit", 256)
    _require(type(limit) is int and 1 <= limit <= 4096, "Choose a search limit from 1 to 4096.")
    # Generate lazily, avoiding factorial-size permutation lists.
    keys = list(left)
    candidates = []
    retained_bytes = 0
    complete = True

    def search(mapping: dict[str, str]) -> Iterator[dict[str, str]]:
        """Produce compatible bijections in input atom order."""
        if len(mapping) == len(keys):
            yield dict(mapping)
            return
        atom = keys[len(mapping)]
        for match, signature in right.items():
            if (
                match not in mapping.values()
                and left[atom] == signature
                and (
                    anchors.get(atom) == match
                    or (atom not in anchors and match not in anchors.values())
                )
            ):
                mapping[atom] = match
                yield from search(mapping)
                del mapping[atom]

    for i, mapping in enumerate(search({})):
        if i >= limit:
            complete = False
            break
        if _edits(graphs, mapping) == x["D12"]["edits"]:
            candidate = _map(a, b, mapping)
            retained_bytes += len(canonical(candidate))
            _require(
                retained_bytes <= 1048576, "Reduce the search bound to retain all offered mappings."
            )
            candidates.append(candidate)
    result = {"pair": digest(pair), "complete": complete, "maps": candidates}
    return {"D32": {**result, "revision": digest(result)}}


def _mapped(x: Row, s: Row) -> Row:
    """Project both original endpoints once into the reactant row order."""
    pair = x["D38"]

    a, b = _originals(pair)
    claim = x["D32"]
    coverage = {"complete": False, "count": 1}
    if "maps" in claim:
        _fields(claim, "pair complete maps revision")
        _require(
            claim["pair"] == digest(pair)
            and type(claim["complete"]) is bool
            and claim["revision"] == digest({k: v for k, v in claim.items() if k != "revision"}),
            "Select an unchanged map generated for this pair.",
        )
        index = s["index"]
        _require(
            type(index) is int and 0 <= index < len(claim["maps"]), "Choose one offered atom map."
        )
        coverage = {"complete": claim["complete"], "count": len(claim["maps"])}
        claim = claim["maps"][index]
    else:
        _fields(s, "")
    mapping = _map(a, b, claim["map"])
    _require(mapping == claim, "Atom mapping or original frame changed.")
    # Preserve the product's local atom IDs, projecting coordinates and atoms together.
    product = _frame(
        {
            **b,
            "atoms": [b["atoms"][k] for k in mapping["rows"]],
            "xyz": [b["xyz"][k] for k in mapping["rows"]],
        }
    )
    mapped = {
        "phase": "mapped",
        "reaction": pair["reaction"],
        "source": digest(pair),
        "originals": pair,
        "projection": mapping,
        "coverage": coverage,
        "left": a,
        "right": product,
    }
    mapped["revision"] = digest(mapped)
    return {"D38": mapped, "D32": mapping, "D01": {"left": a, "right": product}}


def _bound(pair: Row, request: _Reaction) -> tuple[Row, Row]:
    """Rebuild the projection and check both axes before consuming an existing pair."""
    _require(
        pair["phase"] == "mapped"
        and pair["reaction"] == request.reaction
        and pair["originals"]["request"] == _protocol(request),
        "Choose a mapped pair belonging to the same reaction and protocol.",
    )
    verified = _mapped({"D38": pair["originals"], "D32": pair["projection"]}, {})["D38"]
    coverage = pair["coverage"]
    _fields(coverage, "complete count")
    _require(
        type(coverage["complete"]) is bool
        and type(coverage["count"]) is int
        and 1 <= coverage["count"] <= 4096,
        "Invalid map coverage.",
    )
    verified["coverage"] = coverage
    del verified["revision"]
    _require(
        {**verified, "revision": digest(verified)} == pair,
        "Projected frame or atom order has changed.",
    )
    return verified["left"], verified["right"]


def _images(a: Row, b: Row, number: int) -> list[Row]:
    """Use a fixed Cartesian convention with the original two endpoints exactly once."""
    _require(
        type(number) is int and 2 <= number <= 128, "Select 2 to 128 images including both ends."
    )
    images = [a]
    for i in range(1, number - 1):
        coords = np.array(a["xyz"]) + (np.array(b["xyz"]) - a["xyz"]) * (i / (number - 1))
        images.append(_frame({**a, "id": f"image-{i}", "xyz": coords.tolist()}))
    images.append(b)
    _require(len({f["id"] for f in images}) == number, "Path image IDs must be distinct.")
    return images


def _score(pair: Row, path: Row) -> Row:
    """Calculate only the declared Cartesian metric and retain the exact path identity."""
    points = [np.asarray(f["xyz"]) for f in path["images"]]
    length = math.fsum(
        math.dist(start.flatten(), end.flatten()) for start, end in itertools.pairwise(points)
    )
    return {
        "pair": digest(pair),
        "reaction": pair["reaction"],
        "path": digest(path),
        "metric": "cartesian-3N",
        "value": length,
        "unit": "angstrom",
        "method": path["method"],
        "count": len(points),
    }


def _path(role: str, x: Row, s: Row) -> Row:
    """Interpolate and measure one complete Cartesian path in a common row order."""
    pair = x["D38"]
    a, b = _bound(pair, _Reaction.model_validate(x["D12"]))
    number = s["images"] if role == "T59" else x["D14"]["count"]
    images = _images(a, b, number)
    path = {
        "pair": digest(pair),
        "images": images,
        "method": "linear",
        "count": number,
        "complete": True,
    }
    if role == "T59":
        return {"D14": path, "D01": images}
    _require(path == x["D14"], "Require the same complete path with all interpolated images.")
    return {"D39": _score(pair, path)}


def _select(x: Row, s: Row) -> Row:
    """Choose whole pairs, replay scores and distinguish partial from exhaustive decisions."""
    pairs = x["D38"] if isinstance(x["D38"], list) else [x["D38"]]
    scores = x["D39"] if isinstance(x["D39"], list) else [x["D39"]]
    request = _Reaction.model_validate(x["D12"])
    by_id = {score["pair"]: score for score in scores}
    _require(len(by_id) == len(scores) == len(pairs) <= 256, "Match every candidate to one score.")
    tol = _number(s.get("tie_tolerance", 1e-8))
    _require(
        0 <= tol <= 1 and type(s.get("allow_partial", False)) is bool,
        "Use a finite nonnegative tolerance of at most one angstrom and an explicit policy.",
    )
    ranked = []
    examined: dict[str, int] = {}
    counts: dict[str, int] = {}
    complete = request.complete and not request.failures
    sample_counts = set()
    budget = 0
    for pair in pairs:
        score = by_id[digest(pair)]
        _number(score["value"])
        _require(
            type(score["count"]) is int and 2 <= score["count"] <= 128, "Invalid path image count."
        )
        sample_counts.add(score["count"])
        budget += score["count"] * len(pair["left"]["atoms"])
        _require(
            budget <= 32768 and len(sample_counts) == 1,
            "Use a common coverage policy within the local scoring budget.",
        )
        spec = {"D38": pair, "D12": x["D12"]}
        path = _path("T59", spec, {"images": score["count"]})["D14"]
        _require(
            _score(pair, path) == score,
            "Score does not match the path, coordinates, units or protocol.",
        )
        group = pair["source"]
        examined[group] = examined.get(group, 0) + 1
        counts[group] = pair["coverage"]["count"]
        complete = complete and pair["coverage"]["complete"]
        ranked.append((score["value"], digest(pair), pair))
    complete = complete and counts == examined
    _require(len({r[1] for r in ranked}) == len(ranked), "Duplicate candidate pair.")
    ranked.sort(key=lambda r: r[:2])
    leaders = [row[2] for row in ranked if row[0] <= ranked[0][0] + tol]
    chosen = leaders if complete or s.get("allow_partial") else []
    return {
        "D18": {
            "reaction": request.reaction,
            "ranked": [r[1] for r in ranked],
            "ties": len(leaders) > 1,
            "scope": "declared complete group" if complete else "observed candidates only",
            "scores": [
                {"pair": item[1], "value": item[0], "path": by_id[item[1]]["path"]}
                for item in ranked
            ],
            "metric": "cartesian-3N",
            "unit": "angstrom",
            "failures": request.failures,
            "complete": complete,
            "selected": [digest(pair) for pair in chosen],
        },
        "D38": chosen,
    }


_SCHEMA = {
    "T49": ("D01", "", "mapping", ""),
    "T50": ("D01", "", "", "scale"),
    "T51": ("D01", "", "", "scale"),
    "T52": ("D01 D34", "D33 D35", "decision reason", ""),
    "T53": ("D01 D33 D34", "", "mapping reaction", ""),
    "T54": ("D12 D36", "D16 D17", "", ""),
    "T55": ("D01 D10 D12 D33 D34", "", "mapping", ""),
    "T56": ("D01 D10 D12 D34", "", "left right", ""),
    "T57": ("D38 D12 D33 D34", "", "", "limit"),
    "T58": ("D38 D32", "", "", "index"),
    "T59": ("D38 D12", "", "images", ""),
    "T60": ("D38 D12 D14", "", "", ""),
    "T61": ("D38 D12 D39", "", "", "tie_tolerance allow_partial"),
}


def evaluate(role: str, x: Row, s: Row) -> Row:
    """Run bounded mapping, contact or path work on data-only records."""
    try:
        required, optional, settings, controls = _SCHEMA[role]
        if role == "T53" and "D15" in x:
            required, optional, settings, controls = "D15", "D01", "reaction", "scale persistence"
        _fields(x, required + " D13", optional)
        _fields(s, settings, controls)
        _require(
            isinstance(x["D13"], dict) and x["D13"] and len(canonical([x, s])) <= 1048576,
            "Supply D13 with the effective comparison scope. Limit inputs to 1 MiB.",
        )
        if role in {"T50", "T51", "T52"}:
            result = _topology(role, x, s)
        elif role in {"T49", "T53", "T54", "T55"}:
            result = _change(role, x, s)
        elif role == "T56":
            result = _assembly(x, s)
        elif role == "T57":
            result = _mappings(x, s)
        elif role == "T58":
            result = _mapped(x, s)
        elif role in {"T59", "T60"}:
            result = _path(role, x, s)
        else:
            result = _select(x, s)
        _require(
            len(canonical(result)) <= 1048576,
            "Reduce the search or image budget to retain the result.",
        )
    except (
        KeyError,
        TypeError,
        ValueError,
        IndexError,
        ArithmeticError,
        AttributeError,
        RecursionError,
    ):
        raise ConfigError(
            "Check required fields, finite values, frame identity and atom references."
        ) from None
    return deepcopy(result)


def examples() -> dict[str, Row]:
    """Return one reproducible isolated hydrogen exchange with explicit local IDs."""
    atoms = [{"id": f"H{i}", "element": "H", "isotope": 0} for i in range(1, 4)]
    start = _frame(
        {
            "id": "reactants",
            "atoms": atoms,
            "unit": "angstrom",
            "xyz": [[0, 0, 0], [0.72, 0, 0], [2.2, 0, 0]],
        }
    )
    end = _frame({**start, "id": "products", "xyz": [[-0.76, 0, 0], [0.72, 0, 0], [1.44, 0, 0]]})
    frames = {"left": start, "right": end}
    mapping = {"mapping": {a["id"]: a["id"] for a in atoms}}
    settings = {"D13": {"scope": "isolated contacts and Cartesian coordinates", "version": 1}}
    rows: dict[str, Row] = {}

    def add(role: str, desc: str, inputs: Row, params: Row) -> Row:
        """Use the evaluated upstream products, never unrelated canned outputs."""
        rows[role] = {"description": desc, "inputs": {**settings, **inputs}, "settings": params}
        return evaluate(role, rows[role]["inputs"], params)

    add("T49", "Verify a supplied bijection between two isolated frames.", {"D01": frames}, mapping)
    proposal = add(
        "T50",
        "Propose contacts from scaled covalent radii. Review before use.",
        {"D01": start},
        {"scale": 1.2},
    )
    add(
        "T51",
        "Measure atom-pair distances and record cutoff evidence.",
        {"D01": start},
        {"scale": 1.2},
    )
    accepted = {"decision": "accept", "reason": "Reviewed the isolated diatomic fragment."}
    a = add(
        "T52",
        "Accept, reject or defer a specific contact graph for this frame.",
        {"D01": start, **proposal},
        accepted,
    )
    proposal2 = _topology("T50", {"D01": end}, {"scale": 1.2})
    b = _topology("T52", {"D01": end, **proposal2}, accepted)
    graphs = {
        "D33": {"left": proposal["D33"], "right": proposal2["D33"]},
        "D34": {"left": a["D34"], "right": b["D34"]},
    }
    request = {"reaction": "exchange"}
    change = add(
        "T53",
        "Compare mapped endpoints or evaluate sustained contacts within one D15 segment.",
        {"D01": frames, **graphs},
        {**mapping, **request},
    )
    state = {"D10": {"charge": 0, "multiplicity": 2}}
    hypothesis = add(
        "T55",
        "Propose edits under a full map or explicitly anchored reactive centre.",
        {"D01": frames, "D12": request, **state, **graphs},
        mapping,
    )
    add(
        "T54",
        "Compare observed and requested bond edits. This does not establish a mechanism.",
        {**change, **hypothesis},
        {},
    )
    placement = [
        {
            "atoms": list(mapping["mapping"]),
            "rotation": np.eye(3).tolist(),
            "translation": [0, 0, 0],
        }
    ]
    pair = add(
        "T56",
        "Apply one rigid transform per fragment on each side of a reaction.",
        {"D01": frames, **state, **hypothesis, "D34": graphs["D34"]},
        {"left": placement, "right": placement},
    )["D38"]
    options = add(
        "T57",
        "Enumerate compatible isotope-preserving bijections within a search budget.",
        {"D38": pair, **graphs, **hypothesis},
        {"limit": 256},
    )
    selected = add(
        "T58",
        "Apply a chosen map only once. Keep the original two geometries.",
        {"D38": pair, **options},
        {"index": 0},
    )["D38"]
    context = {"D38": selected, **hypothesis}
    path = add(
        "T59",
        "Generate a straight Cartesian interpolation including both endpoints.",
        context,
        {"images": 5},
    )["D14"]
    length = add(
        "T60",
        "Sum successive 3N Cartesian image distances in angstrom.",
        {**context, "D14": path},
        {},
    )
    add(
        "T61",
        "Select whole candidate pairs with a common metric for one reaction, preserving ties.",
        {**context, **length},
        {"tie_tolerance": 1e-8, "allow_partial": True},
    )
    return {code: deepcopy(data) for code, data in rows.items()}
