"""Local, bounded scientific observations from explicit portable records.

These operations neither run a solver nor claim to parse an opaque native file.
A source locator names a user-supplied extraction. The surrounding evidence
envelope binds the actual input values and controls to the derived result.
Frames are isolated, in angstroms, with atoms in a declared stable order.
"""

from __future__ import annotations

import itertools
import json
import math
from copy import deepcopy
from typing import Any

import numpy as np
from ase.data import atomic_numbers
from numpy.typing import NDArray

from chemrefine.errors import ConfigError
from chemrefine.nms import displace_along_mode
from chemrefine.quantities import HARTREE_TO_KCALMOL
from chemrefine.role_numbers import portable_digest as digest

_Row = dict[str, Any]
_Array = NDArray[np.float64]


def _check(condition: object, reason: str) -> None:
    """Reject incompatible records without echoing submitted values."""
    if not condition:
        raise ConfigError(reason)


def _fields(value: Any, required: str, optional: str = "") -> _Row:
    """Keep each supported variant closed to unimplemented claims."""
    keys = set(required.split())
    _check(
        isinstance(value, dict) and keys <= value.keys() <= keys.union(optional.split()),
        f"Check record fields. Required fields are {required or 'none'}.",
    )
    return dict(value)


def _name(value: Any) -> str:
    """Require a nonempty local identifier or descriptor."""
    _check(
        isinstance(value, str)
        and value.isprintable()
        and 0 < len(value) <= 180
        and value.strip() == value,
        "Supply a short, nonempty identifier or convention.",
    )
    return str(value)


def _integer(value: Any, minimum: int = 0) -> int:
    """Do not accept flags or fractional numbers as indices."""
    _check(type(value) is int and minimum <= value <= 1_000_000_000, "Expected a valid integer.")
    return int(value)


def _number(value: Any) -> float:
    """Bound magnitudes as well as rejecting nonfinite or implicit conversions."""
    _check(
        type(value) in (int, float) and abs(value) <= 1e20,
        "Expected a finite number in the declared units.",
    )
    return float(value)


def _items(value: Any, limit: int = 1024) -> list[Any]:
    """Bound materialized work independently of its JSON size."""
    _check(
        isinstance(value, list) and 1 <= len(value) <= limit, f"Supply 1 to {limit} ordered items."
    )
    return list(value)


def _array(value: Any, *shape: int) -> _Array:
    """Check every value and dimension before interpreting an imported tensor."""
    row = [value]
    for size in shape:
        _check(
            all(isinstance(axis, list) and len(axis) == size for axis in row),
            f"Expected a tensor of shape {shape}.",
        )
        row = [item for axis in row for item in axis]
    return np.array([_number(item) for item in row], dtype=float).reshape(shape)


def _frame(frame: Any) -> _Array:
    """Read a D01 isolated frame. No coordinate-only inference of atom identity."""
    f = _fields(frame, "id atoms xyz unit")
    _name(f["id"])
    _check(f["unit"] == "angstrom", "Use angstrom coordinates for an isolated frame.")
    atoms = _items(f["atoms"], 512)
    seen = set()
    for atom in atoms:
        a = _fields(atom, "id element isotope")
        identity = _name(a["id"])
        _check(
            identity not in seen and atomic_numbers.get(_name(a["element"]), 0) > 0,
            "Atoms need distinct IDs and valid chemical symbols.",
        )
        _integer(a["isotope"])
        seen.add(identity)
    return _array(f["xyz"], len(atoms), 3)


def _state(state: Any, frame: _Row) -> str:
    """Verify that a molecular state is compatible with the supplied nuclei."""
    d = _fields(state, "id charge multiplicity")
    n = sum(atomic_numbers[a["element"]] for a in frame["atoms"]) - _integer(d["charge"], -1000)
    spin = _integer(d["multiplicity"], 1) - 1
    _check(
        n >= spin and (n - spin) % 2 == 0, "Charge and spin do not match this molecular inventory."
    )
    return _name(d["id"])


def _source(row: Any) -> _Row:
    """Retain a native section locator without reading a client-controlled path."""
    ref = _fields(row, "job_id file_role section reader")
    return {k: _name(v) for k, v in ref.items()}


def _solvent(i: _Row, s: _Row) -> _Row:
    """Record the requested continuum separately from verified effective settings."""
    _fields(i, "D13")
    request = _fields(i["D13"], "solvent model reference")
    _fields(s, "dielectric")
    dielectric = _number(s["dielectric"])
    _check(dielectric >= 1, "Relative permittivity must be at least one.")
    return {
        "D11": {
            "kind": "continuum",
            "solvent": _name(request["solvent"]),
            "continuum_model": _name(request["model"]),
            "reference": _name(request["reference"]),
            "parameters": {"relative_permittivity": dielectric},
            "status": "requested",
        }
    }


def _shielding(i: _Row, s: _Row) -> _Row:
    """Inspect an externally extracted isotropic shielding. Do not infer a shift."""
    _fields(i, "D01 D10 D13")
    frame = i["D01"]
    _frame(frame)
    state = _state(i["D10"], frame)
    spec = _fields(i["D13"], "method basis property")
    _fields(s, "source structure_ref state_ref evaluation_id site shielding_ppm")
    _check(
        s["structure_ref"] == frame["id"]
        and s["state_ref"] == state
        and spec["property"] == "isotropic_shielding"
        and s["site"] in {a["id"] for a in frame["atoms"]},
        "Provide isotropic shielding for a mapped atom and matching geometry and state.",
    )
    atom = next(a for a in frame["atoms"] if a["id"] == s["site"])
    source = _source(s["source"])
    return {
        "D19": source,
        "D40": {
            "structure_ref": frame["id"],
            "state_ref": state,
            "evaluation_id": _name(s["evaluation_id"]),
            "site": s["site"],
            "isotope": atom["isotope"],
            "quantity": spec["property"],
            "shielding": _number(s["shielding_ppm"]),
            "unit": "ppm",
            "method": _name(spec["method"]),
            "basis": _name(spec["basis"]),
            "source": source,
        },
    }


def _series(value: Any, start: _Row) -> list[_Row]:
    """Bind a sequence to its first frame and reject drift in mapped rows."""
    frames = _items(value)
    _check(
        len(frames) >= 2 and frames[0] == start,
        "Require an ordered sequence beginning at the supplied geometry.",
    )
    for frame in frames:
        _frame(frame)
        _check(
            frame["atoms"] == start["atoms"],
            "An inventory or atom order changed within this segment.",
        )
    _check(
        len({frame["id"] for frame in frames}) == len(frames),
        "Use unique revisions along each segment.",
    )
    return frames


def _path(role: str, i: _Row, s: _Row) -> _Row:
    """Import one traced branch or a complete two-ended band with declared controls."""
    saddle = role == "T16"
    _fields(i, "D01 D10 D12 D13 D16 D17" if saddle else "D01 D10 D12 D13")
    _fields(s, "source frames rendered_endpoints" if role == "T18" else "source frames")
    spec = _fields(i["D13"], "method metric count state_ref")
    request = _fields(
        i["D12"],
        "reaction_id start_ref direction mode hessian"
        if saddle
        else "reaction_id start_ref product_ref",
    )
    start = i["D01"] if saddle else _items(i["D01"], 2)[0]
    _frame(start)
    frames = _series(s["frames"], start)
    method = _name(spec["method"])
    _check(
        method in {"T16": ("IRC",), "T17": ("NEB", "IDPP"), "T18": ("FSM", "GSM")}[role]
        and request["start_ref"] == start["id"]
        and _integer(spec["count"], 2) == len(frames)
        and spec["state_ref"] == _state(i["D10"], start),
        "Reconcile the method, state, geometry and number of images.",
    )
    path = {
        "reaction_ref": _name(request["reaction_id"]),
        "method": method,
        "metric": _name(spec["metric"]),
        "point_index": list(range(len(frames))),
        "frames": frames,
        "state_ref": spec["state_ref"],
        "geometry_refs": [f["id"] for f in frames],
        "connectivity": "unassessed",
    }
    if saddle:
        assessment, motion = i["D16"], i["D17"]
        mode = _integer(request["mode"])
        _check(
            assessment["structure_ref"] == motion["structure_ref"] == start["id"]
            and assessment["state_ref"] == motion["state_ref"] == spec["state_ref"]
            and assessment["evaluation_id"] == motion["evaluation_id"]
            and assessment["complete"] is True
            and assessment["converged"] is True
            and assessment["candidate_class"] == "first-order saddle"
            and assessment["imaginary_indices"] == [mode]
            and _integer(motion["mode_index"]) == mode
            and _number(motion["frequency_cm1"]) < 0
            and motion["is_imaginary"] is True
            and request["direction"] in ("forward", "reverse"),
            "A directed branch needs a matched saddle and its inspected imaginary mode.",
        )
        path.update(
            kind="directed_branch",
            direction=request["direction"],
            mode=mode,
            hessian=_name(request["hessian"]),
        )
    else:
        _check(
            i["D01"] == [start, frames[-1]] and request["product_ref"] == frames[-1]["id"],
            "Both mapped endpoints must match the first and last images.",
        )
        if role == "T18":
            _check(
                s["rendered_endpoints"] == i["D01"],
                "The rendered string input must retain both ordered endpoints.",
            )
        path["kind"] = "interpolation" if method == "IDPP" else "extracted_band"
    return {"D19": _source(s["source"]), "D14": path}


def _trajectory(i: _Row, s: _Row) -> _Row:
    """Verify one continuous fixed-inventory isolated trajectory with an explicit clock."""
    _fields(i, "D01 D10 D13")
    _fields(s, "frames step time_fs segment source")
    spec = _fields(i["D13"], "ensemble timestep_fs stride initial_conditions state_ref")
    frames = _series(s["frames"], i["D01"])
    _check(
        spec["state_ref"] == _state(i["D10"], frames[0]),
        "The trajectory state differs from the supplied state.",
    )
    dt = _number(spec["timestep_fs"])
    stride = _integer(spec["stride"], 1)
    steps = [_integer(n) for n in _items(s["step"])]
    times = [_number(t) for t in _items(s["time_fs"])]
    _check(
        dt > 0
        and len(times) == len(steps) == len(frames)
        and all(b - a == stride for a, b in itertools.pairwise(steps))
        and all(
            b > a and math.isclose(b - a, dt * stride, rel_tol=1e-8)
            for a, b in itertools.pairwise(times)
        ),
        "Keep continuous time samples in one segment. Separate gaps, restarts and changed strides.",
    )
    return {
        "D19": _source(s["source"]),
        "D15": {
            "frames": frames,
            "step": steps,
            "time_fs": times,
            "segment": _name(s["segment"]),
            "ensemble": _name(spec["ensemble"]),
            "timestep_fs": dt,
            "stride": stride,
            "pbc": [False] * 3,
            "initial_conditions": _name(spec["initial_conditions"]),
            "state_ref": spec["state_ref"],
            "continuity": "complete",
        },
    }


def _thermal(i: _Row, s: _Row) -> _Row:
    """Add one zero-point correction to the matched electronic energy."""
    _fields(i, "D03 D13 D19")
    _fields(s, "structure_ref state_ref evaluation_id zpe_hartree")
    e = _fields(
        i["D03"], "id structure_ref state_ref evaluation_id energy_hartree convention reference"
    )
    spec = _fields(i["D13"], "temperature_k pressure_pa standard_state treatment")
    _check(
        e["convention"] == "electronic"
        and all(_name(e[k]) == s[k] for k in ("structure_ref", "state_ref", "evaluation_id")),
        "Thermal corrections require the same electronic evaluation, geometry and state.",
    )
    _check(
        _number(spec["temperature_k"]) > 0 and _number(spec["pressure_pa"]) > 0,
        "Specify positive thermal conditions.",
    )
    _name(spec["standard_state"])
    _name(spec["treatment"])
    correction = _number(s["zpe_hartree"])
    _check(correction >= 0, "Supply a nonnegative zero-point correction.")
    return {
        "D06": {
            "energy_ref": _name(e["id"]),
            "thermal_source": _source(i["D19"]),
            "structure_ref": e["structure_ref"],
            "state_ref": e["state_ref"],
            "reference": _name(e["reference"]),
            "conditions": spec,
            "contribution": "absolute",
            "zpe_hartree": correction,
            "energy_zpe_hartree": _number(e["energy_hartree"]) + correction,
        }
    }


def _modes(role: str, i: _Row, s: _Row) -> _Row:
    """Use only the requested Cartesian mode on its exact geometry and row order."""
    frame = i["D01"]
    xyz = _frame(frame)
    ids = [a["id"] for a in frame["atoms"]]
    spec = _fields(i["D13"], "state_ref evaluation_id")
    _name(spec["state_ref"])
    _name(spec["evaluation_id"])
    modes = _fields(
        i["D05"],
        "structure_ref atom_ids state_ref evaluation_id frequencies_cm1",
        "vectors convention",
    )
    frequencies = [_number(f) for f in _items(modes["frequencies_cm1"], 3 * len(ids))]
    _check(
        modes["structure_ref"] == frame["id"]
        and modes["atom_ids"] == ids
        and all(modes[k] == v for k, v in spec.items()),
        "Mode geometry, row order, state or evaluation does not match.",
    )
    if role == "T26":
        _fields(i, "D01 D05 D13", "D04 D19")
        _fields(s, "threshold_cm1 max_force_ev_per_a")
        cutoff = _number(s["threshold_cm1"])
        tolerance = _number(s["max_force_ev_per_a"])
        _check(
            cutoff >= 0 and tolerance > 0,
            "Use a nonnegative frequency cutoff and positive force tolerance.",
        )
        indices = [n for n, f in enumerate(frequencies) if f < -cutoff]
        zero = [n for n, f in enumerate(frequencies) if abs(f) <= cutoff]
        count = 3 * len(ids) - (5 if np.linalg.matrix_rank(xyz - xyz[0]) == 1 else 6)
        complete = count == len(frequencies)
        verdicts = []
        if "D04" in i:
            force = _fields(i["D04"], "structure_ref atom_ids state_ref forces_ev_per_a")
            _check(
                all(force[k] == modes[k] for k in ("structure_ref", "state_ref", "atom_ids")),
                "Residual forces need the same geometry, state and atom order.",
            )
            residual = _array(force["forces_ev_per_a"], len(ids), 3)
            verdicts.append(bool(np.max(np.linalg.norm(residual, axis=1)) <= tolerance))
        if "D19" in i:
            record = _fields(i["D19"], "structure_ref state_ref converged source")
            _source(record["source"])
            _check(
                record["structure_ref"] == frame["id"]
                and record["state_ref"] == spec["state_ref"]
                and type(record["converged"]) is bool,
                "Supply matching optimizer evidence.",
            )
            verdicts.append(record["converged"])
        converged = all(verdicts) if verdicts else None
        candidate = "undetermined"
        if complete and not zero and converged:
            candidate = ["minimum", "first-order saddle", "higher-order saddle"][
                min(len(indices), 2)
            ]
        return {
            "D16": {
                "structure_ref": frame["id"],
                "converged": converged,
                "imaginary_count": len(indices),
                "imaginary_indices": indices,
                "candidate_class": candidate,
                "scope": "isolated, unconstrained vibrations",
                "zero_modes": zero,
                "complete": complete,
                "threshold_cm1": cutoff,
                **spec,
            }
        }
    _fields(i, "D01 D05 D13" if role == "T22" else "D01 D05 D13 D19")
    _fields(s, "mode_index displacement_angstrom" if role == "T22" else "mode_index pairs")
    mode = _integer(s["mode_index"])
    _check(
        mode < len(frequencies) and modes.get("convention") == "cartesian_unit_norm",
        "Select an available zero-based Cartesian mode with Euclidean unit norm.",
    )
    vector = _array(modes["vectors"][str(mode)], len(ids), 3)
    _check(
        math.isclose(float(np.linalg.norm(vector)), 1.0, abs_tol=1e-6),
        "Normalize the Cartesian vector first.",
    )
    if role == "T22":
        delta = _number(s["displacement_angstrom"])
        _check(0 < delta <= 5, "Use a positive mode displacement no larger than 5 angstrom.")
        forward, reverse = displace_along_mode(xyz, vector, displacement=delta)
        _check(not np.array_equal(forward, reverse), "Displacement is below coordinate precision.")
        return {
            "D01": [
                {
                    **frame,
                    "id": f"displaced-{sign}-{digest([frame, mode, points.tolist()])}",
                    "xyz": points.tolist(),
                }
                for sign, points in (("plus", forward), ("minus", reverse))
            ]
        }
    pairs = []
    for pair in _items(s["pairs"]):
        _check(isinstance(pair, list) and len(pair) == 2, "Specify a pair of atom IDs.")
        a, b = (ids.index(atom) for atom in pair)
        offset = xyz[b] - xyz[a]
        length = float(np.linalg.norm(offset))
        _check(length > 0, "Two distinct mapped atoms must have nonzero separation.")
        pairs.append(
            {
                "atoms": pair,
                "distance_angstrom": length,
                "derivative": float(offset @ (vector[b] - vector[a])) / length,
            }
        )
    norms = np.linalg.norm(vector, axis=1)
    return {
        "D17": {
            "structure_ref": frame["id"],
            "mode_index": mode,
            "frequency_cm1": frequencies[mode],
            "is_imaginary": frequencies[mode] < 0,
            "source": _source(i["D19"]),
            "motion_scope": "requested pairs, supplied phase",
            "top_atoms": [
                {
                    "id": ids[n],
                    "magnitude": float(norms[n]),
                    "fraction": float(norms[n] / norms.sum()),
                }
                for n in np.argsort(-norms, kind="stable")
            ],
            "pair_projections": pairs,
            **spec,
        }
    }


def _relative(i: _Row, s: _Row) -> _Row:
    """Compare one ordered population on a single energy convention and reference."""
    _fields(s, "")
    spec = _fields(i["D13"], "energy_type scope")
    quantity = spec["energy_type"]
    family = "D03" if quantity == "energy_hartree" else "D06"
    _fields(i, "D02 D13 " + family)
    _check(
        quantity in ("energy_hartree", "energy_zpe_hartree", "enthalpy_hartree", "gibbs_hartree"),
        "Select electronic, zero-point corrected, enthalpy or Gibbs energy.",
    )
    group = [_name(label) for label in _items(i["D02"])]
    rows = _items(i[family])
    _check(
        len(set(group)) == len(group) and [r["structure_ref"] for r in rows] == group,
        "Match each distinct survivor to its own energy in source order.",
    )
    _name(rows[0]["reference"])
    _name(rows[0]["state_ref"])
    if family == "D03":
        _check(
            rows[0]["convention"] in ("electronic", "total_molecular", "model_potential"),
            "Supply a common primary energy convention.",
        )
    else:
        conditions = _fields(
            rows[0]["conditions"], "temperature_k pressure_pa standard_state treatment"
        )
        _check(
            _number(conditions["temperature_k"]) > 0 and _number(conditions["pressure_pa"]) > 0,
            "Use positive temperature and pressure.",
        )
        _name(conditions["standard_state"])
        _name(conditions["treatment"])
        _check(
            all(r["contribution"] == "absolute" for r in rows),
            "Relative energies require absolute totals, not corrections.",
        )
    for key in ("state_ref", "reference", "convention" if family == "D03" else "conditions"):
        _check(
            bool(rows[0][key]) and all(r[key] == rows[0][key] for r in rows),
            "Use comparable energies with the same state, reference and conditions.",
        )
    energies = [_number(r[quantity]) for r in rows]
    baseline = min(energies)
    return {
        "D18": {
            "comparison_set": group,
            "reference": group[energies.index(baseline)],
            "energy_type": quantity,
            "scope": _name(spec["scope"]),
            "energies": energies,
            "relative_energies": [(e - baseline) * HARTREE_TO_KCALMOL for e in energies],
            "unit": "kcal/mol",
        }
    }


def _integrals(i: _Row, s: _Row) -> _Row:
    """Convert full restricted spatial tensors and doubly occupied orbitals to D21."""
    _fields(i, "D13 D20")
    _fields(s, "")
    spec = _fields(i["D13"], "order unit representation active_space")
    _check(
        spec
        == {
            "order": "chemist",
            "unit": "Eh",
            "representation": "restricted",
            "active_space": "full",
        },
        "This conversion requires full restricted spatial integrals in chemist order and hartree.",
    )
    tensors = _fields(
        i["D20"], "structure_ref state_ref orbital_frame occupations hc h1e h2e packing"
    )
    _check(tensors["packing"] == "full", "Unpack the two-electron tensor before conversion.")
    occupations = _items(tensors["occupations"], 12)
    n = len(occupations)
    _check(
        all(_integer(x) in (0, 2) for x in occupations),
        "Only restricted occupations of 0 or 2 are supported.",
    )
    one = _array(tensors["h1e"], n, n)
    two = _array(tensors["h2e"], n, n, n, n)
    _check(
        all(
            np.allclose(x, y, atol=1e-10, rtol=0)
            for x, y in ((one, one.T), (two, two.swapaxes(0, 1)), (two, two.transpose(2, 3, 0, 1)))
        ),
        "Check real one-body symmetry and two-body chemist ordering.",
    )
    spins = [x // 2 for x in occupations]
    return {
        "D21": {
            "orbital_frame": _name(tensors["orbital_frame"]),
            "structure_ref": _name(tensors["structure_ref"]),
            "state_ref": _name(tensors["state_ref"]),
            "mode_order": "alpha_then_beta",
            "particles": [sum(spins), sum(spins)],
            "occupations": [spins, spins.copy()],
            "nuclear_repulsion": _number(tensors["hc"]),
            "offsets": {},
            "one_body": one.tolist(),
            "two_body": two.tolist(),
            **spec,
        }
    }


def _roots(i: _Row, s: _Row) -> _Row:
    """Compute a root gap or a one-particle density from retained amplitudes."""
    _fields(i["D13"], "problem_ref")
    problem = _name(i["D13"]["problem_ref"])
    if "D22" in i:
        _fields(i, "D13 D22")
        _fields(s, "reference_root")
        roots = _fields(i["D22"], "problem_ref energies energy_convention", "diagnostics")
        _check(
            roots["problem_ref"] == problem
            and roots["energy_convention"] in ("absolute_total", "electronic"),
            "Use energies from the same molecular problem on one absolute convention.",
        )
        energies = [_number(e) for e in _items(roots["energies"])]
        ref = _integer(s["reference_root"])
        if "diagnostics" in roots:
            diagnostics = _items(roots["diagnostics"])
            _check(
                len(diagnostics) == len(energies),
                "Supply diagnostics for every root in source order.",
            )
            for row in diagnostics:
                _fields(row, "", "spin_squared residual_norm")
                for number in row.values():
                    _check(_number(number) >= 0, "Report finite nonnegative diagnostics.")
        return {
            "D22": {
                **roots,
                "reference_root": ref,
                "excitation_gaps": [e - energies[ref] for e in energies],
            }
        }
    _fields(i, "D13 D23")
    _fields(s, "bra ket")
    states = _fields(i["D23"], "mode_frame problem_ref num_modes particle_count roots")
    width = _integer(states["num_modes"], 1)
    particles = _integer(states["particle_count"], 1)
    _check(
        width <= 32 and particles <= width and states["problem_ref"] == problem,
        "Use at most 32 modes and one fixed particle sector and orbital frame.",
    )
    vectors: dict[int, dict[int, complex]] = {}
    for root in _items(states["roots"], 16):
        entry = _fields(root, "index determinants amplitudes")
        index = _integer(entry["index"])
        _check(index not in vectors, "Root indices must be unique.")
        vector: dict[int, complex] = {}
        for key, z in zip(
            _items(entry["determinants"], 256), _items(entry["amplitudes"], 256), strict=True
        ):
            _check(
                isinstance(key, str) and len(key) == width and set(key) <= {"0", "1"},
                "Supply one bit per mode, mode zero at the right.",
            )
            bits = int(key, 2)
            _check(
                bits.bit_count() == particles and bits not in vector,
                "Check determinant uniqueness and particle count.",
            )
            vector[bits] = complex(*_array(z, 2))
        _check(
            math.isclose(sum(abs(z) ** 2 for z in vector.values()), 1.0, abs_tol=1e-8),
            "Each retained root must be normalized.",
        )
        vectors[index] = vector
    bra, ket = _integer(s["bra"]), _integer(s["ket"])
    left = vectors[bra]
    gamma = np.zeros((width, width), dtype=complex)
    for bits, z in vectors[ket].items():
        for q in range(width):
            if not bits & (1 << q):
                continue
            middle = bits ^ (1 << q)
            for p in range(width):
                if middle & (1 << p):
                    continue
                flips = (bits & ((1 << q) - 1)).bit_count() + (middle & ((1 << p) - 1)).bit_count()
                gamma[p, q] += (-1) ** flips * left.get(middle | (1 << p), 0j).conjugate() * z
    return {
        "D24": {
            "mode_frame": _name(states["mode_frame"]),
            "problem_ref": problem,
            "root_pair": [bra, ket],
            "particle_count": particles,
            "density_origin": "state" if bra == ket else "transition",
            "one_body": np.stack((gamma.real, gamma.imag), axis=-1).tolist(),
            "representation": "[real, imaginary], mode zero least significant bit",
        }
    }


def evaluate(role: str, inputs: _Row, settings: _Row) -> _Row:
    """Produce a single supported variant, or explicitly refuse incomplete evidence."""
    try:
        if role in ("T16", "T17", "T18"):
            result = _path(role, inputs, settings)
        elif role in ("T22", "T26", "T27"):
            result = _modes(role, inputs, settings)
        else:
            result = {
                "T07": _solvent,
                "T11": _shielding,
                "T19": _trajectory,
                "T21": _thermal,
                "T31": _relative,
                "T35": _integrals,
                "T36": _roots,
            }[role](inputs, settings)
    except (KeyError, IndexError, TypeError, ValueError, OverflowError, AttributeError):
        raise ConfigError(
            "Missing or invalid evidence. Check record fields, dimensions and references."
        ) from None
    return deepcopy(result)


def examples() -> dict[str, _Row]:
    """Small synthetic inputs for exploring each action. No external files are required."""
    source = {
        "job_id": "demo",
        "file_role": "output",
        "section": "example",
        "reader": "manual-extract-v1",
    }
    a = {
        "id": "a",
        "atoms": [
            {"id": "H1", "element": "H", "isotope": 1},
            {"id": "H2", "element": "H", "isotope": 1},
        ],
        "xyz": [[0, 0, 0], [0, 0, 0.74]],
        "unit": "angstrom",
    }
    b = {**a, "id": "b", "xyz": [[0, 0, 0], [0, 0, 0.79]]}
    c = {**a, "id": "c", "xyz": [[0, 0, 0], [0, 0, 0.84]]}
    state = {"id": "singlet", "charge": 0, "multiplicity": 1}
    mode = {"state_ref": "singlet", "evaluation_id": "freq-1"}
    vibrational = {
        "D01": a,
        "D13": mode,
        "D05": {
            **mode,
            "structure_ref": "a",
            "atom_ids": ["H1", "H2"],
            "frequencies_cm1": [-300],
            "convention": "cartesian_unit_norm",
            "vectors": {"0": [[0, 0, -0.70710678], [0, 0, 0.70710678]]},
        },
    }
    energy = {
        "id": "e1",
        "structure_ref": "a",
        "state_ref": "singlet",
        "evaluation_id": "freq-1",
        "energy_hartree": -1.12,
        "convention": "electronic",
        "reference": "same method and basis",
    }
    path = {"metric": "cartesian", "count": 3, "state_ref": "singlet"}
    endpoints = {
        "D10": state,
        "D01": [a, c],
        "D12": {"reaction_id": "example", "start_ref": "a", "product_ref": "c"},
    }
    data = {"frames": [a, b, c], "source": source}
    result: _Row = {}

    def add(code: str, note: str, records: _Row, **settings: Any) -> None:
        result[code] = {"description": note, "inputs": records, "settings": settings}

    add(
        "T07",
        "Record a requested continuum convention. The calculation template must implement it.",
        {"D13": {"solvent": "water", "model": "continuum", "reference": "1 M"}},
        dielectric=78.3,
    )
    add(
        "T11",
        "Check one externally extracted isotropic shielding in ppm. This does not derive a shift.",
        {
            "D01": a,
            "D10": state,
            "D13": {"method": "example", "basis": "example", "property": "isotropic_shielding"},
        },
        source=source,
        structure_ref="a",
        state_ref="singlet",
        evaluation_id="nmr-1",
        site="H1",
        shielding_ppm=26.0,
    )
    add(
        "T17",
        "Verify extracted band images against both endpoints. IDPP denotes interpolation only.",
        {**endpoints, "D13": {**path, "method": "IDPP"}},
        **data,
    )
    add(
        "T18",
        "Inspect both rendered endpoints and a manually extracted two-ended string.",
        {**endpoints, "D13": {**path, "method": "GSM"}},
        rendered_endpoints=[a, c],
        **data,
    )
    add(
        "T19",
        "Verify constant sampling in one isolated trajectory. Split restarts and gaps first.",
        {
            "D10": state,
            "D01": a,
            "D13": {
                "state_ref": "singlet",
                "stride": 2,
                "timestep_fs": 0.5,
                "ensemble": "NVE",
                "initial_conditions": "demo",
            },
        },
        step=[0, 2, 4],
        time_fs=[0.0, 1.0, 2.0],
        segment="run-1",
        **data,
    )
    add(
        "T21",
        "Add a zero-point correction in hartree once, to the matching electronic energy.",
        {
            "D03": energy,
            "D19": source,
            "D13": {
                "temperature_k": 298.15,
                "pressure_pa": 101325,
                "standard_state": "1 atm",
                "treatment": "harmonic",
            },
        },
        **mode,
        structure_ref="a",
        zpe_hartree=0.005,
    )
    add(
        "T22",
        "Create both signed displacements from a unit Cartesian vibrational vector.",
        vibrational,
        mode_index=0,
        displacement_angstrom=0.1,
    )
    add(
        "T26",
        "Assess a complete isolated vibrational subspace with independent stationarity evidence.",
        {
            **vibrational,
            "D04": {
                "structure_ref": "a",
                "atom_ids": ["H1", "H2"],
                "state_ref": "singlet",
                "forces_ev_per_a": [[0, 0, 0], [0, 0, 0]],
            },
        },
        threshold_cm1=10,
        max_force_ev_per_a=0.01,
    )
    add(
        "T27",
        "Rank atomic motion and project the signed vector onto requested atom pairs.",
        {**vibrational, "D19": source},
        mode_index=0,
        pairs=[["H1", "H2"]],
    )
    add(
        "T16",
        "Verify an externally extracted directed branch. One branch cannot prove connectivity.",
        {
            "D01": a,
            "D10": state,
            "D12": {
                "reaction_id": "example",
                "start_ref": "a",
                "mode": 0,
                "direction": "forward",
                "hessian": "recomputed",
            },
            "D13": {**path, "method": "IRC"},
            **_modes("T26", result["T26"]["inputs"], result["T26"]["settings"]),
            **_modes("T27", result["T27"]["inputs"], result["T27"]["settings"]),
        },
        **data,
    )
    add(
        "T31",
        "Compare survivor energies in kcal/mol against the lowest reported member.",
        {
            "D02": ["a", "b"],
            "D13": {"energy_type": "energy_hartree", "scope": "survivors"},
            "D03": [
                energy,
                {
                    **energy,
                    "id": "e2",
                    "evaluation_id": "evaluation-2",
                    "structure_ref": "b",
                    "energy_hartree": -1.11,
                },
            ],
        },
    )
    add(
        "T35",
        "Check full real restricted integrals in chemist order and resolve both spin occupations.",
        {
            "D13": {
                "order": "chemist",
                "unit": "Eh",
                "representation": "restricted",
                "active_space": "full",
            },
            "D20": {
                "structure_ref": "a",
                "state_ref": "singlet",
                "orbital_frame": "orthonormal-example",
                "occupations": [2],
                "hc": 0.71,
                "h1e": [[-1.2]],
                "h2e": [[[[0.67]]]],
                "packing": "full",
            },
        },
    )
    add(
        "T36",
        "Compute a state or transition one-body density. Mode zero is the rightmost bit.",
        {
            "D13": {"problem_ref": "demo"},
            "D23": {
                "mode_frame": "demo",
                "problem_ref": "demo",
                "num_modes": 2,
                "particle_count": 1,
                "roots": [
                    {"index": 0, "determinants": ["01", "10"], "amplitudes": [[0.8, 0], [0.6, 0]]}
                ],
            },
        },
        bra=0,
        ket=0,
    )
    return {code: dict(json.loads(json.dumps(item))) for code, item in result.items()}
