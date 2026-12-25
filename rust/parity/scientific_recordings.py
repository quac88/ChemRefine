"""Check scientific joins using real native outputs, without running a provider.

The archives predate the private labels. Tests explicitly supply row and evaluation
references from the fixtures. Reading the old cache alone gives no such proof.
"""

# ruff: noqa: S101 -- pytest assertions
import hashlib

import numpy as np
import pytest
import replay
from native_planner import NativePlanner

from chemrefine import _decisions, cache
from chemrefine import _scientific as s
from chemrefine.config import load_config
from chemrefine.engines._script.contract import forces_from_gradient
from chemrefine.engines._script.output import parse_output
from chemrefine.engines.mlip.train.base import labelled_atoms, split_structures
from chemrefine.engines.orca.output.coordinator import parse_dft_from_text
from chemrefine.engines.orca.output.ensembles import parse_pes
from chemrefine.quantities import HARTREE_TO_EV


def _pair(energy, forces, expected):
    with _decisions.using(None):
        assert s.pair(energy, forces) == expected
    planner = NativePlanner()
    with _decisions.using(planner.recovery):
        assert s.pair(energy, forces) == expected
    assert "pair" in planner.decisions


def _sha(path):
    return hashlib.sha256(path.read_bytes()).hexdigest()


def _geometry(structure):
    """Reference the ordered geometry independently of energy, method and lineage ID."""
    return hashlib.sha256(
        structure.atoms.numbers.tobytes() + structure.atoms.positions.tobytes()
    ).hexdigest()


@pytest.fixture
def waters(tmp_path):
    case = replay.extract_case(replay.recording("mlip_train"), tmp_path)
    config = load_config(case.config_path)
    step = case.captured / "step1_labels"
    labels = cache.load(step)
    first, second = labels.results.structures
    assert first.energy_hartree == -74.963012925724
    assert second.energy_hartree == -74.964672025326
    source = _sha(config.input)
    proofs = []
    for frame, row in enumerate((first, second)):
        native = step / row.id / f"step1_{row.id}.out"
        (parsed,) = parse_dft_from_text(native.read_text(encoding="utf-8"))
        assert tuple(row.atoms.get_chemical_symbols()) == parsed.symbols == ("O", "H", "H")
        assert np.array_equal(parsed.positions, row.atoms.positions)
        assert parsed.energy_hartree == row.energy_hartree
        assert parsed.forces_ev_per_a.tobytes() == row.forces_ev_per_a.tobytes()
        proofs.append(
            {
                "source": f"{source}:{frame}",
                "geometry": _geometry(row),
                "state": f"{config.charge}:{config.multiplicity}",
                "settings": labels.fingerprint,
                "evaluation": _sha(native),
                "attempt": native.relative_to(case.captured).as_posix(),
            }
        )
    return case, first, second, proofs


def _label(evidence, ids=("oxygen", "left", "right"), rows=(0, 1, 2)):
    return s.Label(s.Provenance(**evidence) if evidence else None, ids, rows)


def test_training_labels_keep_the_gradient_sign_and_the_evaluated_geometry(waters):
    case, first, second, proofs = waters
    # Independently read the actual raw gradient rows and compare the script/ORCA
    # paths byte for byte, including the sign of a zero gradient.
    for row in (first, second):
        text = (case.captured / "step1_labels" / row.id / f"step1_{row.id}.out").read_text()
        block = text.rsplit("CARTESIAN GRADIENT", 1)[1].splitlines()[3:6]
        assert [line.split()[:2] for line in block] == [["1", "O"], ["2", "H"], ["3", "H"]]
        raw = [list(map(float, line.split(":")[1].split())) for line in block]
        planner = NativePlanner()
        with _decisions.using(planner.recovery):
            (native,) = parse_dft_from_text(text)
            converted = forces_from_gradient(raw, row.atoms)
            training = labelled_atoms(row)
        assert planner.decisions.count("units") == 3
        assert converted.tobytes() == native.forces_ev_per_a.tobytes()
        assert converted.tobytes() == row.forces_ev_per_a.tobytes()
        assert training.get_potential_energy() == row.energy_hartree * HARTREE_TO_EV
        assert training.get_forces().tobytes() == converted.tobytes()
        assert row.atoms.calc is None and not row.forces_ev_per_a.flags.writeable

    assert second.energy_hartree < first.energy_hartree
    assert abs(second.forces_ev_per_a[0, 0] - first.forces_ev_per_a[0, 0]) == pytest.approx(
        0.8193846770911777, rel=0, abs=1e-14
    )
    # Energy sorting now places water B first. The original force array at index 0 belongs to A.
    _pair(_label(proofs[1]), _label(proofs[1]), "match")
    _pair(_label(proofs[1]), _label(proofs[0]), "conflict")


def test_archived_training_split_remains_eligible_without_inventing_provenance(waters):
    """Ordinary Structure rows have no verified atom map or evaluation references."""
    _, first, second, _ = waters
    ranked = (second, first)
    planner = NativePlanner()
    verdicts = []

    def observe(fact):
        answer = planner.recovery(fact)
        if isinstance(fact, s.Pair):
            verdicts.append(answer)
        return answer

    def partition():
        return split_structures(ranked, valid_fraction=0.5, test_fraction=0, seed=73)

    with _decisions.using(None):
        expected = partition()
    with _decisions.using(observe):
        actual = partition()
    assert verdicts == ["unverified", "unverified"]
    assert planner.decisions.count("pair") == 2
    assert actual.counts() == expected.counts() == "1 train / 1 valid / 0 test"
    assert actual.train[0] is expected.train[0]
    assert actual.valid[0] is expected.valid[0]
    assert {actual.train[0].id, actual.valid[0].id} == {"0", "1"}


@pytest.mark.parametrize(
    "field", ["source", "geometry", "state", "settings", "evaluation", "attempt"]
)
def test_one_conflicting_reference_is_enough(waters, field):
    _, _, _, (a, b) = waters
    other = {"state": "0:3", "settings": "different-model"}.get(field, b[field])
    assert other != a[field]
    _pair(_label(a), _label({**a, field: other}), "conflict")


def test_model_output_on_the_same_geometry_is_a_new_evaluation(waters):
    case, _, second, (_, b) = waters
    path = case.captured / "step6_mace_model/1/step6_1.json"
    (model,) = parse_output(path, label="MACE", fallback=second.atoms)
    assert np.array_equal(second.atoms.positions, model.positions)
    assert model.energy_hartree == -75.33151031129445
    assert model.energy_hartree != second.energy_hartree
    assert not np.array_equal(model.forces_ev_per_a, second.forces_ev_per_a)
    prediction = {
        **b,
        "settings": _sha(case.root / "templates/trained.py"),
        "evaluation": _sha(path),
        "attempt": path.relative_to(case.captured).as_posix(),
    }
    _pair(_label(prediction), _label(prediction), "match")
    _pair(_label(prediction), _label(b), "conflict")


def test_equivalent_elements_do_not_authorize_an_unmatched_permutation(waters):
    _, _, _, (a, _) = waters
    reordered = ("oxygen", "right", "left")
    rows = (0, 2, 1)
    _pair(_label(a), _label(a, ids=reordered), "conflict")
    _pair(_label(a), _label(a, rows=rows), "conflict")
    with _decisions.using(NativePlanner().recovery):
        remapped = s.compose(_label(a), rows)
        assert remapped == _label(a, reordered, rows)
        assert s.compose(remapped, rows) == _label(a)
    _pair(_label(a), remapped, "conflict")
    _pair(remapped, _label(a, reordered, rows), "match")


def test_missing_values_are_distinct_from_missing_provenance(waters):
    _, _, _, (a, _) = waters
    _pair(None, _label(a), "missing-energy")
    _pair(_label(a), None, "missing-forces")
    _pair(_label(None), _label(a), "unverified")
    _pair(_label(a), _label(None), "unverified")
    _pair(_label(None), _label(None), "unverified")


def test_hcn_preserves_scan_order_and_distinct_evaluations_under_one_id(tmp_path):
    case = replay.extract_case(replay.recording("ts_path"), tmp_path)
    scan, ts, settled = (case.captured / n for n in ("step1_scan", "step2_ts", "step3_settle"))
    frames = parse_pes(scan / "0/step1_0.out")
    sampled = cache.load(scan).results.structures
    assert len(frames) == len(sampled) == 8
    assert [r.id for r in sampled] == [f"0-{i}" for i in range(8)]
    assert [r.energy_hartree for r in sampled] == [frame.energy_hartree for frame in frames]
    assert max(sampled, key=lambda r: r.energy_hartree) is sampled[5]
    point = sampled[5]
    (saddle,) = cache.load(ts).results.structures
    (minimum,) = cache.load(settled).results.structures
    rows = (point, saddle, minimum)
    assert {r.id for r in rows} == {"0-5"} and {r.parent_id for r in rows} == {"0"}
    assert len({_geometry(r) for r in rows}) == 3
    assert [r.imaginary_freqs for r in rows] == [None, {6: -1426.16}, {}]
    assert [r.energy_hartree for r in rows] == [-5.38763956484, -5.38737353282, -5.50406622361]
    for upstream, directory in ((point, ts), (saddle, settled)):
        proof = cache.load_manifest_provenance(directory)
        assert proof.rows["0-5"][1] == cache.structure_digest(upstream)
    assert all(row.forces_ev_per_a is None for row in rows)

    assert minimum.resolved_from == "0-5_m6_pos"
    attempt = settled / "0-5/attempt1"
    promoted = attempt / "0-5_m6_pos/step3_0-5_m6_pos.out"
    assert promoted.read_bytes() == (settled / "0-5/step3_0-5.out").read_bytes()
    child = attempt / "0-5_m6_neg"
    old = child / "attempt1/step3_0-5_m6_neg.out"
    retry = child / "step3_0-5_m6_neg.out"
    before, after = [parse_dft_from_text(p.read_text())[0] for p in (old, retry)]
    assert before.terminated_normally and not before.converged
    assert after.terminated_normally and after.converged
    assert _sha(old) != _sha(retry)


@pytest.mark.parametrize("step", ["step2_ts", "step3_settle"])
def test_last_gradient_can_precede_the_final_evaluation(tmp_path, step):
    """The final HCN energy and an earlier gradient share one file and one atom order."""
    case = replay.extract_case(replay.recording("ts_path"), tmp_path)
    config = load_config(case.config_path)
    folder = case.captured / step
    path = folder / f"0-5/{step.split('_')[0]}_0-5.out"
    text = path.read_text(encoding="utf-8")
    end = text.index("CARTESIAN COORDINATES (ANGSTROEM)", text.rindex("CARTESIAN GRADIENT"))
    (earlier,) = parse_dft_from_text(text[:end])
    (final,) = parse_dft_from_text(text)
    assert earlier.symbols == final.symbols == ("H", "C", "N")
    assert earlier.forces_ev_per_a.shape == (3, 3) and final.forces_ev_per_a is None
    assert earlier.energy_hartree != final.energy_hartree
    assert not np.array_equal(earlier.positions, final.positions)

    def evidence(row, section):
        proof = s.Provenance(
            source=_sha(config.input),
            geometry=hashlib.sha256(row.positions.tobytes()).hexdigest(),
            state=f"{config.charge}:{config.multiplicity}",
            settings=cache.load_manifest_provenance(folder).fingerprint,
            evaluation=f"{_sha(path)}:{section.count('FINAL SINGLE POINT ENERGY')}",
            attempt=path.relative_to(case.captured).as_posix(),
        )
        return s.Label(proof, row.symbols, (0, 1, 2))

    energy = evidence(final, text)
    _pair(energy, None, "missing-forces")
    _pair(energy, evidence(earlier, text[:end]), "conflict")
