"""Compare scientific records across the two planners using the real cache files."""

# ruff: noqa: S101 -- pytest assertions
import json
from dataclasses import replace
from itertools import permutations

import numpy as np
import pytest
import replay
from ase import Atoms
from native_planner import NativePlanner
from replay_snapshot import snapshot

from chemrefine import _decisions, cache, quantities
from chemrefine.config import StepConfig
from chemrefine.errors import CacheError
from chemrefine.state import StepInputs, StepResults, Structure


def _rows():
    # Two H atoms have the same element but distinct coordinates and force vectors.
    xyz = np.array([[0.0, -0.0, 0.0], [1.8, 0.0, 0.0], [-0.4, 1.7, 1e-13]])
    gradient = np.array([[0.1, 0, 0], [-0.2, 0.3, 0], [0.1, -0.3, 0]])
    water = Structure(
        id="001-2",
        atoms=Atoms("OH2", positions=quantities.convert(xyz, "bohr", "angstrom")),
        parent_id="001",
        resolved_from="001-2_m9_neg",
        energy_hartree=-76.12345678901234,
        forces_ev_per_a=quantities.convert(-gradient, "hartree/bohr", "ev/angstrom"),
        converged=True,
        terminated_normally=True,
        enthalpy_hartree=-76.01,
        gibbs_hartree=-76.02,
        energy_zpe_hartree=-76.03,
        frequencies={6: -45.25, 7: 1650.0, 8: 3760.5},
        imaginary_freqs={6: -45.25},
        normal_modes=np.ones((3, 3, 9)),
    )
    missing = Structure("μ", Atoms("He"))
    zero = Structure(
        id="0",
        atoms=Atoms("H2", positions=[[0, 0, 0], [0, 0, 0.74]]),
        energy_hartree=0.0,
        forces_ev_per_a=np.zeros((2, 3)),
        frequencies={5: 4400.0},
        imaginary_freqs={},
        converged=False,
    )
    return water, missing, zero


def _step(rows):
    cfg = StepConfig(step=2, engine="fake", operation="opt_sp")
    return cfg, cache.StepKey.of(cfg, rows, None)


def _save(step, rows):
    cfg, key = _step(rows)
    cache.save(
        step_cfg=cfg,
        key=key,
        results=StepResults(rows),
        step_dir=step,
        chemrefine_version="2.0.0",
    )
    return key


def _stamp(step):
    return {
        p.name: (p.stat().st_ino, p.stat().st_mtime_ns, p.read_bytes())
        for p in (step / "_cache").iterdir()
    }


@pytest.mark.parametrize("kind", ["no-results", "empty-geometry", "empty-forces"])
def test_zero_length_legacy_blocks_keep_their_shapes_and_presence(tmp_path, kind):
    """Legacy list conversion collapses an empty frame to (0,), but no blocks yield (0, 3)."""
    rows = ()
    if kind != "no-results":
        forces = np.empty((0, 3)) if kind == "empty-forces" else None
        rows = (Structure("0", Atoms(), forces_ev_per_a=forces),)
    trees = []
    for label, decide in [("python", None), ("rust", NativePlanner().recovery)]:
        case = replay.ReplayCase(tmp_path / label, tmp_path / "unused")
        step = case.output_dir
        with _decisions.using(decide):
            key = _save(step, rows)
            back = cache.load_if_valid(key=key, step_dir=step)
        assert back is not None and len(back.results.structures) == len(rows)
        with np.load(step / "_cache/arrays.npz", allow_pickle=False) as arrays:
            assert arrays["positions"].shape == ((0,) if rows else (0, 3))
            assert arrays["forces"].shape == ((0,) if kind == "empty-forces" else (0, 3))
            assert arrays["forces_present"].tolist() == ([kind == "empty-forces"] if rows else [])
        trees.append(snapshot(case))
    assert trees[0] == trees[1]


@pytest.mark.parametrize("order", list(permutations(range(3))))
def test_mixed_scientific_rows_survive_planner_handoffs(tmp_path, order):
    """Lengths, masks, missing values and scientific units survive every record order."""
    trees = []
    for rust_first in (True, False):
        case = replay.ReplayCase(tmp_path / str(rust_first), tmp_path / "unused")
        step = case.output_dir / "step2"
        rows = _rows()
        ordered = tuple(rows[i] for i in order)
        cfg, key = _step(ordered)
        jobs = StepInputs(
            tuple((step / f"{s.id}.inp", step / f"{s.id}.out", s.id) for s in ordered)
        )
        planner = NativePlanner()
        with _decisions.using(planner.recovery if rust_first else None):
            cache.save_manifest(
                jobs, step, operation=cfg.operation, engine=cfg.engine, stamp=key.manifest_stamp()
            )
            cache.save_result_records(ordered, step, cfg.step)
            planner.decisions.clear()
            _save(step, ordered)
        before = _stamp(step)
        with _decisions.using(None if rust_first else planner.recovery):
            loaded = cache.load_if_valid(key=key, step_dir=step)
            assert loaded is not None and loaded.parent_ids == key.parent_ids
            assert "scientific" in planner.decisions
            assert loaded.cache_format == "v2.0"
            assert cache.load_manifest_provenance(step).rows == key.manifest_rows()
            assert _step(loaded.results.structures)[1] == key
            for sent, got in zip(ordered, loaded.results.structures, strict=True):
                assert cache.structure_record(got) == cache.structure_record(sent)
                assert got.normal_modes is None
                assert got.atoms.positions.tobytes() == sent.atoms.positions.tobytes()
                if sent.forces_ev_per_a is not None:
                    assert got.forces_ev_per_a.tobytes() == sent.forces_ev_per_a.tobytes()
                    assert not got.forces_ev_per_a.flags.writeable
                record = json.loads((step / f"step2_{sent.id}.result.json").read_bytes())
                assert record == {"result_format": "v1.0", **cache.structure_record(sent)}
        assert _stamp(step) == before
        with np.load(step / "_cache/arrays.npz", allow_pickle=False) as arrays:
            assert arrays["forces_present"].tolist() == [i != 1 for i in order]
            assert np.diff(arrays["position_offsets"]).tolist() == [len(s.atoms) for s in ordered]
            assert np.diff(arrays["forces_offsets"]).tolist() == [
                len(s.atoms) for s in ordered if s.forces_ev_per_a is not None
            ]
        trees.append(snapshot(case))
    assert trees[0] == trees[1]


@pytest.mark.parametrize(
    "change", ["id", "swap-H", "position", "energy", "order", "charge", "spin", "method"]
)
def test_cache_identity_follows_the_exact_inputs(tmp_path, change):
    rows = _rows()
    water = rows[0]
    cfg, key = _step(rows)
    changed = rows
    kwargs = {}
    if change == "order":
        changed = rows[::-1]
    elif change == "charge":
        kwargs["charge"] = 1
    elif change == "spin":
        kwargs["multiplicity"] = 3
    elif change == "method":
        kwargs["engine_options"] = {"method": "other"}
    else:
        if change == "id":
            water = replace(water, id="1-2")
        elif change == "swap-H":
            water = replace(water, atoms=water.atoms[[0, 2, 1]])
        elif change == "position":
            water = replace(water, atoms=water.atoms.copy())
            water.atoms.positions[1, 0] = np.nextafter(water.atoms.positions[1, 0], 2.0)
        else:
            water = replace(water, energy_hartree=float(np.nextafter(water.energy_hartree, 0.0)))
        changed = (water, *rows[1:])
    revised = cache.StepKey.of(cfg, changed, None, **kwargs)
    assert revised.fingerprint != key.fingerprint
    _save(tmp_path, rows)
    before = _stamp(tmp_path)
    for decide in (None, NativePlanner().recovery):
        with _decisions.using(decide):
            assert cache.load_if_valid(key=revised, step_dir=tmp_path) is None
            assert cache.load_if_valid(key=key, step_dir=tmp_path) is not None
        assert _stamp(tmp_path) == before


@pytest.mark.parametrize("where", ["coordinates", "forces"])
@pytest.mark.parametrize("bad", [float("nan"), float("inf"), -float("inf")])
def test_nonfinite_values_leave_a_good_cache_untouched(tmp_path, where, bad):
    rows = _rows()
    _save(tmp_path, rows)
    before = _stamp(tmp_path)
    water = rows[0]
    if where == "coordinates":
        water = replace(water, atoms=water.atoms.copy())
        water.atoms.positions[2, 1] = bad
    else:
        forces = water.forces_ev_per_a.copy()
        forces[2, 1] = bad
        water = replace(water, forces_ev_per_a=forces)
    errors = []
    for decide in (None, NativePlanner().recovery):
        with (
            _decisions.using(decide),
            pytest.raises(CacheError, match=f"non-finite {where}") as caught,
        ):
            _save(tmp_path, (water, *rows[1:]))
        errors.append((type(caught.value), caught.value.exit_code, str(caught.value)))
        assert _stamp(tmp_path) == before
    assert errors[0] == errors[1]


@pytest.mark.parametrize(
    "field", ["energy_hartree", "gibbs_hartree", "frequencies", "imaginary_freqs"]
)
@pytest.mark.parametrize("bad", [float("nan"), float("inf"), -float("inf")])
def test_nonfinite_metadata_preserves_json_refusal(tmp_path, field, bad):
    """The JSON writer's ValueError must not become a planner error or a new cache hit."""
    rows = _rows()
    key = _save(tmp_path, rows)
    before = _stamp(tmp_path)
    value = {6: bad} if field in ("frequencies", "imaginary_freqs") else bad
    # A different geometry exposes a write of the sidecar before the
    # serializer has rejected the new metadata.
    atoms = rows[0].atoms.copy()
    atoms.positions[0, 0] += 0.1
    invalid = replace(rows[0], atoms=atoms, **{field: value})
    errors = []
    for decide in (None, NativePlanner().recovery):
        with _decisions.using(decide), pytest.raises(ValueError) as caught:
            _save(tmp_path, (invalid, *rows[1:]))
        errors.append((type(caught.value), str(caught.value)))
        assert _stamp(tmp_path) == before
        assert cache.load_if_valid(key=key, step_dir=tmp_path) is not None
    assert errors[0] == errors[1]


@pytest.mark.parametrize(
    "damage", ["positions", "forces", "forces_present", "truncated", "missing"]
)
def test_a_damaged_or_reordered_sidecar_is_not_a_valid_hit(tmp_path, damage):
    key = _save(tmp_path, _rows())
    sidecar = tmp_path / "_cache/arrays.npz"
    if damage == "missing":
        sidecar.unlink()
    elif damage == "truncated":
        sidecar.write_bytes(sidecar.read_bytes()[:24])
    else:
        with np.load(sidecar, allow_pickle=False) as source:
            data = dict(source)
        # Equal lengths and species make neither swapped H row safe to reuse.
        data[damage][[1, 2]] = data[damage][[2, 1]]
        np.savez(sidecar, **data)
    _refuse_read(tmp_path, key, match=None)


def _refuse_read(step, key, *, match="layout"):
    """Direct loads diagnose damage, while recovery treats a corrupt pair as a cache miss."""
    before = _stamp(step)
    errors = []
    for decide in (None, NativePlanner().recovery):
        with _decisions.using(decide):
            with pytest.raises(CacheError, match=match) as caught:
                cache.load(step)
            assert cache.load_if_valid(key=key, step_dir=step) is None
        errors.append((type(caught.value), caught.value.exit_code, str(caught.value)))
        assert _stamp(step) == before
    assert errors[0] == errors[1]


def _new_arrays(step):
    key = _save(step, _rows())
    with np.load(step / "_cache/arrays.npz", allow_pickle=False) as source:
        return key, dict(source)


def _write_pair(step, arrays, *, same_bytes=False):
    """Bypass the digest mismatch path, exercising the independent scientific checks."""
    document = step / "_cache/step.json"
    np.savez(document.with_name("arrays.npz"), **arrays)
    header = json.loads(document.read_bytes())
    if same_bytes:
        assert header["arrays_digest"] == cache._arrays_digest(arrays)
    else:
        header["arrays_digest"] = cache._arrays_digest(arrays)
        cache.write_json(document, header, indent=None)


@pytest.mark.parametrize(
    "member,index,value",
    [
        ("position_offsets", 0, 1),
        ("position_offsets", 1, 2),
        ("position_offsets", 2, -1),
        ("position_offsets", -1, 7),
        ("forces_offsets", 0, 1),
        ("forces_offsets", 1, 2),
        ("forces_offsets", 1, 4),
        ("forces_offsets", -1, 6),
        ("forces_present", 0, False),
        ("forces_present", 1, True),
        ("forces_present", 2, False),
    ],
)
def test_wrong_block_boundaries_are_refused_even_in_a_paired_cache(tmp_path, member, index, value):
    """The two files agree on the bytes, yet the slices no longer fit the declared atoms."""
    key, arrays = _new_arrays(tmp_path)
    assert arrays[member][index] != value
    arrays[member][index] = value
    _write_pair(tmp_path, arrays)
    _refuse_read(tmp_path, key)


@pytest.mark.parametrize("damage", ["axis", "dtype"])
@pytest.mark.parametrize(
    "member,wrong_dtype",
    [
        ("positions", np.uint64),
        ("forces", np.uint64),
        ("position_offsets", np.float64),
        ("forces_offsets", np.float64),
        ("forces_present", np.uint8),
    ],
)
def test_same_payload_bytes_cannot_hide_different_shapes_or_dtypes(
    tmp_path, damage, member, wrong_dtype
):
    """Reshape or reinterpret the member, preserving every payload byte and pairing key."""
    key, arrays = _new_arrays(tmp_path)
    original = arrays[member]
    if damage == "axis":
        arrays[member] = original.reshape(3 if original.ndim == 2 else 1, -1)
    else:
        arrays[member] = original.view(wrong_dtype)
    altered = arrays[member]
    assert altered.shape != original.shape or altered.dtype != original.dtype
    assert altered.tobytes() == original.tobytes()
    assert np.isfinite(altered).all()
    _write_pair(tmp_path, arrays, same_bytes=True)
    _refuse_read(tmp_path, key)


@pytest.mark.parametrize("member", ["positions", "forces"])
@pytest.mark.parametrize("bad", [float("nan"), float("inf"), -float("inf")])
def test_a_matching_digest_does_not_make_nonfinite_arrays_usable(tmp_path, member, bad):
    key, arrays = _new_arrays(tmp_path)
    arrays[member][1, 2] = bad
    _write_pair(tmp_path, arrays)
    _refuse_read(tmp_path, key)


@pytest.mark.parametrize("member", ["positions", "forces"])
def test_flipped_byte_order_of_one_member_cannot_reinterpret_values(tmp_path, member):
    key, arrays = _new_arrays(tmp_path)
    original = arrays[member]
    arrays[member] = original.view(original.dtype.newbyteorder())
    assert np.isfinite(arrays[member]).all()
    assert not np.array_equal(arrays[member], original)
    _write_pair(tmp_path, arrays, same_bytes=True)
    _refuse_read(tmp_path, key)


def test_consistently_foreign_byte_order_round_trips(tmp_path):
    """A genuine cross-machine cache keeps the numbers when its byte order changes."""
    key, arrays = _new_arrays(tmp_path)
    for name, array in arrays.items():
        if array.itemsize > 1:
            arrays[name] = array.byteswap().view(array.dtype.newbyteorder())
    _write_pair(tmp_path, arrays)
    before = _stamp(tmp_path)
    for decide in (None, NativePlanner().recovery):
        with _decisions.using(decide):
            data = cache.load_if_valid(key=key, step_dir=tmp_path)
            assert data is not None
            assert data.fingerprint == key.fingerprint
            assert [cache.structure_record(s) for s in data.results.structures] == [
                cache.structure_record(s) for s in _rows()
            ]
        assert _stamp(tmp_path) == before
