"""Prove that scientific snapshots outlive the original workspace and never grant execution."""

from __future__ import annotations

import json
import os
import sqlite3
import stat
from concurrent.futures import ThreadPoolExecutor
from contextlib import closing

import pytest
from catalog_samples import manifest
from pydantic import ValidationError

from chemrefine import catalog, io
from chemrefine.catalog import Catalog
from chemrefine.catalog_models import (
    Attempt,
    Observation,
    PathGroup,
    ResultManifest,
    SourceFrame,
    Stage,
    Task,
    canonical,
)
from chemrefine.errors import CacheError, ChemRefineError, ConfigError


@pytest.fixture
def db(tmp_path):
    store = Catalog(tmp_path / "lab")
    assert not store.initialized()
    store.initialize()
    assert store.initialized()
    return store


def _attempt():
    task = Task(task_index=0, structure_id="0", input_sha256="2" * 64, exit_code=0)
    return Attempt(
        attempt_id="1" * 32,
        step=1,
        ntasks=1,
        cpus_per_task=2,
        gpus=0,
        script_sha256="3" * 64,
        state="drained",
        tasks=(task,),
    )


def _scientific():
    base = manifest()
    stage = base.steps[0]
    water = stage.observations[0]
    source = SourceFrame(
        structure_id="0",
        source_digest="0" * 64,
        source_index=0,
        atom_ids=("O", "H1", "H2"),
        symbols=water.symbols,
        positions_angstrom=water.positions_angstrom,
        atom_maps=(1, 3, 2),
        isotopes=(0, 2, 0),
        charge=0,
        multiplicity=1,
    )
    perm = (0, 2, 1)
    result = water.model_copy(
        update={
            "atom_ids": tuple(source.atom_ids[i] for i in perm),
            "source_rows": perm,
            "positions_angstrom": tuple(source.positions_angstrom[i] for i in perm),
            "evaluation_id": "e" * 64,
            "xyz_sha256": "f" * 64,
            "output_sha256": "a" * 64,
            "forces_ev_per_a": ((0.0, 0.0, 0.0), (-0.2, 0.0, 0.0), (0.2, 0.0, 0.0)),
            "frequencies": ((3, 88.1), (4, 1600.0)),
            "imaginary_freqs": (),
        }
    )
    other = result.model_copy(
        update={"structure_id": "0", "evaluation_id": "b" * 64, "energy_hartree": -75.0}
    )
    ordered = stage.model_copy(update={"observations": (other, result), "selected": (1,)})
    model = base.model_copy(
        update={
            "evidence": "scientific",
            "frames": (source,),
            "steps": (ordered,),
            "attempts": (_attempt(),),
        }
    )
    return ResultManifest.model_validate_json(model.model_dump_json())


def test_roundtrip_preserves_units_atom_order_and_all_occurrences(db, tmp_path):
    run = _scientific()
    assert db.ingest(run) == {"created": True, "revision": run.revision}
    assert db.get(run.revision) == run
    assert db.verify() == {"runs": 1, "observations": 2, "objects": 3}
    values = db.observations()
    assert [r["selection_rank"] for r in values] == [None, 0]
    row = db.observations(engine="pyscf", selected=True)[0]
    assert row["energy_hartree"] == -76.27 and row["formula"] == "H2O"
    assert row["geometry"] != row["forces"]
    assert db.observations(geometry=row["geometry"]) == values
    assert db.observations(geometry="0" * 64) == []
    assert db.observations(engine="unused") == []
    assert db.observations(offset=1, limit=1) == [row]
    assert db.search("h2o", evidence="scientific") == [run.summary()]
    assert db.search("H2O", evidence="cache") == []
    assert db.search("%") == []
    assert db.search("PYS", engine="pyscf")[0]["minimum_energy_hartree"] == -76.27
    assert db.search("b" * 64)[0]["selected"] == 1
    path = tmp_path / "copy.json"
    db.export(run.revision, path)
    assert stat.S_IMODE(path.stat().st_mode) == 0o600
    copy = Catalog(tmp_path / "member")
    copy.initialize()
    assert copy.import_file(path)["created"]
    assert copy.get(run.revision) == run
    assert copy.bundle(run.revision) == path.read_bytes()
    assert copy.reindex() == db.verify()
    assert not copy.ingest_bundle(path.read_bytes(), expected_revision=run.revision)["created"]
    with pytest.raises(ChemRefineError):
        copy.export(run.revision, path)


def test_duplicate_submissions_are_atomic_and_distinct_repetitions_share_only_payloads(db):
    run = _scientific()
    with ThreadPoolExecutor(max_workers=6) as pool:
        reports = list(pool.map(lambda _: Catalog(db.root).ingest(run), range(12)))
    assert sum(r["created"] for r in reports) == 1
    assert len(list((db.root / "manifests").iterdir())) == 1
    with pytest.raises(ConfigError, match="conflict"):
        db.ingest(run.model_copy(update={"label": "unreviewed edit"}))
    changed = run.model_copy(update={"run_id": "9cf3" * 8})
    with pytest.raises(ConfigError, match="identity"):
        db.ingest(changed)
    assert db.search() == [run.summary()]
    repeat = changed.model_copy(
        update={"attempts": (_attempt().model_copy(update={"attempt_id": "b" * 32}),)}
    )
    other = run.model_copy(update={"producer": "second-source"})
    for addition in (repeat, other):
        assert db.ingest(addition)["created"]
    assert db.verify() == {"runs": 3, "objects": 3, "observations": 6}
    assert len(list((db.root / "objects").iterdir())) == 3
    assert len(db.search(engine="pyscf")) == 3
    assert db.search("second-source") == [other.summary()]
    assert repeat.run_id.encode() not in db.bundle(other.revision)
    assert db.search(limit=1, offset=1) == db.search()[1:2]


def test_atomic_recovery_after_failure_between_manifest_and_index(db, monkeypatch):
    run = manifest()
    db.ingest(run)
    newer = manifest("9" * 32)
    sync = catalog._sync

    def crash(path):
        if path.name == "manifests":
            raise OSError("simulated loss of power")
        sync(path)

    with monkeypatch.context() as patch:
        patch.setattr(catalog, "_sync", crash)
        with pytest.raises(ChemRefineError):
            db.ingest(newer)
    with pytest.raises(CacheError, match="Reindex"):
        db.search()
    # The manifest was committed. A retried publication recovers it exactly once.
    assert not db.ingest(newer)["created"]
    assert db.verify()["runs"] == 2
    assert db.get(run.revision) == run


def test_precommit_failure_never_publishes_partial_data(db, monkeypatch):
    run = manifest()
    atomic = io.atomic_write

    def crash(path, data, *, mode):
        if path.parent.name == "manifests":
            raise OSError("interrupted before publication")
        atomic(path, data, mode=mode)

    with monkeypatch.context() as patch:
        patch.setattr(io, "atomic_write", crash)
        with pytest.raises(ChemRefineError):
            db.ingest(run)
    assert db.reindex() == {"runs": 0, "objects": 0, "observations": 0}
    assert db.search() == []
    assert db.ingest(run)["created"]


def test_corruption_does_not_repair_or_replace_data_implicitly(db):
    run = manifest()
    db.ingest(run)
    path = next((db.root / "objects").iterdir())
    original = path.read_bytes()
    path.write_bytes(b"bad")
    for action in [
        lambda: db.get(run.revision),
        db.verify,
        db.reindex,
        lambda: db.ingest(run),
        lambda: db.ingest(manifest("9" * 32)),
    ]:
        with pytest.raises(CacheError, match="object"):
            action()
    assert path.read_bytes() == b"bad"
    assert db.search() == [run.summary()]
    path.write_bytes(original)
    record = db.root / "manifests" / run.revision
    old = record.read_bytes()
    record.write_bytes(old.replace(b"Example", b"Changed"))
    with pytest.raises(CacheError, match="binding"):
        db.get(run.revision)
    record.write_bytes(old.replace(path.name.encode(), b"../escape"))
    with pytest.raises(CacheError, match="reference"):
        db.get(run.revision)
    record.write_bytes(old)
    assert db.verify()["runs"] == 1


def test_damaged_index_can_be_rebuilt_without_a_run_directory(db):
    run = manifest()
    db.ingest(run)
    index = db.root / "index.sqlite3"
    with closing(sqlite3.connect(index)) as sql, sql:
        sql.execute("UPDATE stages SET charge=22")
    with pytest.raises(CacheError, match="disagrees"):
        db.verify()
    db.reindex()
    assert db.observations()[0]["charge"] == 0
    with closing(sqlite3.connect(index)) as sql, sql:
        sql.execute("DELETE FROM runs")
    with pytest.raises(CacheError, match="Unindexed"):
        db.ingest(run)
    with closing(sqlite3.connect(index)) as sql, sql:
        sql.execute("PRAGMA user_version=77")
    with pytest.raises(CacheError, match="version"):
        db.verify()
    index.unlink()
    with pytest.raises(CacheError):
        db.search()
    (db.root / "manifests" / ".tmp_unused.part").write_text("broken")
    assert db.reindex() == db.verify()
    assert db.get(run.revision) == run
    (db.root / "manifests" / "bad-name").write_bytes(b"")
    with pytest.raises(ConfigError, match="revision"):
        db.reindex()
    assert db.search() == [run.summary()]


def test_readonly_search_and_project_permissions(db, tmp_path, monkeypatch):
    monkeypatch.setenv("HOME", str(tmp_path))
    monkeypatch.setenv("XDG_DATA_HOME", "relative")
    assert catalog.default_root() == tmp_path / ".local/share/chemrefine/results"
    monkeypatch.setenv("XDG_DATA_HOME", str(tmp_path / "data"))
    assert catalog.default_root() == tmp_path / "data/chemrefine/results"
    for args in (
        {"limit": 0},
        {"offset": -1},
        {"limit": True},
        {"evidence": "unverified"},
        {"query": "x" * 129},
    ):
        with pytest.raises(ConfigError):
            db.search(**args)
    assert stat.S_IMODE(db.root.stat().st_mode) == 0o700
    with pytest.raises(ConfigError, match="empty"):
        db.initialize()
    with pytest.raises(ConfigError, match="revision"):
        db.get("a" * 64)
    redirect = tmp_path / "link"
    redirect.symlink_to(db.root)
    with pytest.raises(ConfigError, match="symlinks"):
        Catalog(redirect).search()
    db.root.chmod(0o750)
    with pytest.raises(ConfigError, match="private"):
        db.search()
    db.root.chmod(0o700)
    (db.root / "FORMAT").write_bytes(b"unknown")
    with pytest.raises(ConfigError, match="format"):
        db.initialized()


def test_untrusted_bundle_validation_precedes_writes(db, tmp_path, monkeypatch):
    run = manifest()
    data = {
        "version": "chemrefine.result-bundle/1",
        "manifest": run.model_dump(mode="json"),
        "revision": run.revision,
    }
    assert db.verify()["objects"] == 0
    for delta in (
        {"version": "future"},
        {"extra": True},
        {"revision": "0" * 64},
        {"manifest": {"x": 1}},
        {"manifest": {"x": float("nan")}},
    ):
        with pytest.raises(ConfigError):
            db.ingest_bundle(json.dumps({**data, **delta}).encode())
    with pytest.raises(ConfigError):
        db.ingest_bundle(b'{"version":1,"version":2}')
    with pytest.raises(ConfigError):
        db.ingest_bundle(canonical(data), expected_revision="0" * 64)
    data["manifest"].pop("version")
    with pytest.raises(ConfigError):
        db.ingest_bundle(canonical(data))
    assert not list((db.root / "objects").iterdir())
    with pytest.raises(ConfigError):
        db.import_file(tmp_path / "missing")
    fifo = tmp_path / "pipe"
    os.mkfifo(fifo)
    with pytest.raises(ConfigError, match="regular"):
        db.import_file(fifo)
    monkeypatch.setattr(catalog, "MAX_BUNDLE_BYTES", 16)
    with pytest.raises(ConfigError, match="limit"):
        db.ingest_bundle(b"x" * 17)
    big = tmp_path / "large"
    big.write_bytes(b"x" * 32)
    with pytest.raises(ConfigError, match="limit"):
        db.import_file(big)


def test_checked_contracts_refuse_partial_records(db):
    run = _scientific()
    stage = run.steps[0]
    o = stage.observations[0]
    changes: list[dict[str, object]] = [
        {"symbols": ("O", "H", "Qz")},
        {"atom_ids": ("a", "a", "b")},
        {"pbc": (True, False, False)},
        {"forces_ev_per_a": ((1.0, 0.0, 0.0),)},
        {"frequencies": ((1, 3.0), (1, 4.0))},
        {"energy_hartree": float("inf")},
    ]
    for change in changes:
        with pytest.raises(ValidationError):
            Observation.model_validate({**o.model_dump(), **change})
    stage_changes: list[dict[str, object]] = [
        {"selected": (2,)},
        {"paths": (PathGroup(input_id="0", points=(), saddle=2),)},
    ]
    for change2 in stage_changes:
        with pytest.raises(ValidationError):
            Stage.model_validate({**stage.model_dump(), **change2})
    with pytest.raises(ValidationError):
        Attempt.model_validate(
            {
                **_attempt().model_dump(),
                "tasks": (_attempt().tasks[0].model_copy(update={"task_index": 3}),),
            }
        )
    for delta in [
        {"steps": (stage.model_copy(update={"number": 2}),)},
        {"producer": "../escape"},
        {"label": " private "},
        {"label": "crn:v1:private"},
        {"ended_at": 0.0},
        {"attempts": (_attempt(), _attempt())},
        {"frames": ()},
        {"frames": (run.frames[0], run.frames[0])},
        {"evidence": "cache", "frames": ()},
        {"steps": manifest().steps},
        *[
            {
                "steps": (
                    stage.model_copy(
                        update={"observations": (o.model_copy(update={field: value}), o)}
                    ),
                )
            }
            for field, value in (("structure_id", "missing"), ("source_rows", (1, 0, 2)))
        ],
    ]:
        with pytest.raises(ConfigError):
            db.ingest(run.model_copy(update=delta))
    assert db.search() == []


def test_expansion_limit_on_both_sides_of_publication(db, monkeypatch):
    result = manifest()
    db.ingest(result)
    monkeypatch.setattr(catalog, "_MAX_EXPANDED", 1)
    with pytest.raises(ConfigError, match="blocks"):
        db.ingest(manifest("9" * 32))
    with pytest.raises(CacheError, match="object"):
        db.get(result.revision)


def test_public_capture_never_creates_an_output_tree(tmp_path):
    from chemrefine.config import Config, StepConfig

    cfg = Config(output_dir=tmp_path / "outputs", steps=[StepConfig(step=1, engine="fake")])
    with pytest.raises(ConfigError, match="completed"):
        catalog.capture(cfg, "lab", "Missing")
    assert not cfg.output_dir.exists()
