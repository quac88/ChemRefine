"""On-disk boundaries exercised by the ordinary Python-only package."""

import json
import os
from pathlib import Path

import pytest
from test_step import _config, _seed_state

from chemrefine import _integrity, cache, io, step
from chemrefine.errors import CacheError, OutputTreeError


def _write_manifest(root, sid, path):
    manifest = cache.manifest_path(root)
    manifest.parent.mkdir(exist_ok=True, parents=True)
    manifest.write_text(
        json.dumps({"files": [{"input": "a.inp", "output": str(path), "id": sid}]}),
        encoding="utf-8",
    )


@pytest.mark.parametrize("sid", [".", "..", "../a", "a/b", "a\0b", ""])
def test_manifest_id_cannot_redirect_a_job(tmp_path, sid):
    _write_manifest(tmp_path, sid, "relative.out")
    with pytest.raises(CacheError, match="invalid job ID"):
        cache.load_manifest(tmp_path)


@pytest.mark.parametrize("name", ["../escaped", "", "x\0y", "alias/file", "loop/file"])
def test_relative_manifest_paths_stay_with_the_step(tmp_path, name):
    root = tmp_path / "step"
    _write_manifest(root, "a", name)
    (root / "alias").symlink_to(tmp_path)
    (root / "loop").symlink_to("loop")
    with pytest.raises(CacheError, match="manifest entry"):
        cache.load_manifest_provenance(root)


def test_old_absolute_references_and_internal_links_remain_readable(tmp_path):
    root = tmp_path / "step"
    external = tmp_path / "external.out"
    _write_manifest(root, "a", external)
    assert cache.load_manifest(root).files[0][1] == external
    (root / "alias").symlink_to("other")
    _write_manifest(root, "a", "alias/result.out")
    assert cache.load_manifest(root).files[0][1] == root / "alias/result.out"


@pytest.mark.parametrize("fault", ["swap", "truncate", "extra-link", "missing"])
def test_incomplete_or_replaced_staging_file_cannot_be_published(tmp_path, monkeypatch, fault):
    path = tmp_path / "step.json"
    path.write_bytes(b"old")
    sync = os.fsync

    def interrupt(fd):
        sync(fd)
        (staged,) = tmp_path.glob(".tmp_*.part")
        if fault == "swap":
            staged.unlink()
            staged.write_bytes(b"bad")
        elif fault == "truncate":
            os.ftruncate(fd, 1)
        elif fault == "extra-link":
            os.link(staged, tmp_path / "another")
        else:
            staged.unlink()

    monkeypatch.setattr(os, "fsync", interrupt)
    with pytest.raises(OutputTreeError, match=r"step\.json"):
        io.write_tree_file(path, b"new", atomic=True)
    assert path.read_bytes() == b"old"
    assert [p.read_bytes() for p in tmp_path.glob(".tmp_*.part")] == (
        [b"bad"] if fault == "swap" else []
    )
    monkeypatch.undo()
    io.write_tree_file(path, b"new", atomic=True)
    assert path.read_bytes() == b"new"


def test_one_conflicting_parent_blocks_reuse_before_archiving(tmp_path):
    cfg = _config(tmp_path)
    task = cfg.steps[0]
    root = cfg.step_dir(task)
    seed = _seed_state(["0", "1"])
    step.run_step(cfg, task, seed)
    cache.invalidate(root)
    manifest = cache.manifest_path(root)
    doc = json.loads(manifest.read_bytes())
    doc["files"][1]["parent_digest"] = "different"
    manifest.write_text(json.dumps(doc), encoding="utf-8")

    def tree():
        return {p: (p.stat().st_mtime_ns, p.read_bytes()) for p in root.rglob("*") if p.is_file()}

    before = tree()
    for action in [step.run_step, step.rebuild_cache_step]:
        with pytest.raises(CacheError, match="conflicting parent digest"):
            action(cfg, task, seed)
        assert tree() == before


def test_an_absent_digest_is_not_a_contradiction():
    current = {"x": ("key", "input")}
    for old in [{}, {"x": ("key", "")}, {"x": ("other", "old")}, {"x": ("key", "input")}]:
        _integrity.check_inputs(current, old)


def test_malformed_cached_id_cannot_be_a_downstream_path(tmp_path: Path):
    cfg = _config(tmp_path)
    task = cfg.steps[0]
    root = cfg.step_dir(task)
    step.run_step(cfg, task, _seed_state(["0"]))
    path = root / "_cache" / "step.json"
    doc = json.loads(path.read_bytes())
    doc["structures"][0]["id"] = "../bad"
    path.write_text(json.dumps(doc), encoding="utf-8")
    with pytest.raises(CacheError, match="structure ID"):
        cache.load(root)


@pytest.mark.parametrize(
    ("field", "value"),
    [
        ("frequencies", []),
        ("frequencies", {"1": 0.0, "01": 1.0}),
        ("imaginary_freqs", {"-1": -10.0}),
        ("frequencies", {"1": True}),
        ("energy_hartree", True),
        ("parent_id", 17),
        ("resolved_from", "../another"),
        ("terminated_normally", 0),
        ("converged", "true"),
        ("symbols", "H"),
        ("symbols", [1]),
    ],
)
def test_bad_scientific_metadata_is_a_cache_error(tmp_path, field, value):
    cfg = _config(tmp_path)
    task = cfg.steps[0]
    root = cfg.step_dir(task)
    step.run_step(cfg, task, _seed_state(["0"]))
    path = root / "_cache" / "step.json"
    data = json.loads(path.read_bytes())
    data["structures"][0][field] = value
    path.write_text(json.dumps(data), encoding="utf-8")
    with pytest.raises(CacheError):
        cache.load(root)


@pytest.mark.parametrize(
    "contents",
    [
        {},
        "",
        [{"structure_id": None, "kind": "output missing"}],
        [{"structure_id": "1", "kind": "output missing", "reason": True}],
    ],
)
def test_a_bad_ledger_does_not_prove_completion(tmp_path, contents):
    ledger = cache.failed_jobs_path(tmp_path)
    ledger.parent.mkdir()
    ledger.write_text(json.dumps(contents), encoding="utf-8")
    with pytest.raises(CacheError, match="failed-jobs ledger"):
        cache.load_failure_records(tmp_path)


@pytest.mark.parametrize(
    "body", [None, {"files": {}}, {"files": [{"input": "a", "output": "b", "id": None}]}]
)
def test_damaged_manifest_is_distinct_from_no_work(tmp_path, body):
    path = cache.manifest_path(tmp_path)
    path.parent.mkdir()
    path.write_text(json.dumps(body), encoding="utf-8")
    with pytest.raises(CacheError, match="corrupt manifest"):
        cache.load_manifest(tmp_path)


@pytest.mark.parametrize("damage", ["missing", "key", "digest", "duplicate", "extra", "null"])
def test_repair_never_discards_a_parent_or_its_pending_failure(tmp_path, damage):
    cfg = _config(tmp_path)
    task = cfg.steps[0]
    root = cfg.step_dir(task)
    rows = _seed_state(["0", "1"])
    step.run_step(cfg, task, rows)
    path = cache.manifest_path(root)
    doc = json.loads(path.read_bytes())
    files = doc["files"]
    if damage == "missing":
        files.pop()
    elif damage == "key":
        files[1]["row_key"] = "stale"
    elif damage == "digest":
        files[1]["parent_digest"] = "other"
    elif damage == "duplicate":
        files.append(dict(files[0], output=files[1]["output"]))
    elif damage == "extra":
        files.append({"input": "extra", "output": "extra.out", "id": "extra"})
    else:
        doc = None
    path.write_text(json.dumps(doc), encoding="utf-8")
    cache.failed_jobs_path(root).write_text(
        json.dumps([{"structure_id": "1", "kind": "output missing"}]), encoding="utf-8"
    )

    def snapshot():
        return {p: (p.stat().st_mtime_ns, p.read_bytes()) for p in root.rglob("*") if p.is_file()}

    before = snapshot()
    with pytest.raises(CacheError):
        step.run_step(cfg, task, rows)
    assert snapshot() == before
    if damage in {"duplicate", "extra", "null"}:
        with pytest.raises(CacheError):
            step.rebuild_cache_step(cfg, task, rows)
        assert snapshot() == before


def test_layout_and_provenance_come_from_a_single_read(tmp_path, monkeypatch):
    cfg = _config(tmp_path)
    task = cfg.steps[0]
    rows = _seed_state(["0", "1"])
    root = cfg.step_dir(task)
    step.run_step(cfg, task, rows)
    path = cache.manifest_path(root)
    original = cache.read_json
    reads = []

    def read(file, *args, **kwargs):
        if file == path:
            reads.append(file)
        return original(file, *args, **kwargs)

    monkeypatch.setattr(cache, "read_json", read)
    for action in (step.run_step, step.rebuild_cache_step):
        cache.invalidate(root)
        reads.clear()
        action(cfg, task, rows)
        assert reads == [path]


def test_legacy_repair_can_still_reparse_matching_jobs(tmp_path):
    _write_manifest(tmp_path, 0, "0.out")
    key = cache.StepKey(parent_ids=("0",), row_keys=("key",), parent_digests=("digest",))
    assert cache.load_repair_inputs(tmp_path, key) == cache.load_manifest(tmp_path)


@pytest.mark.parametrize("field", ["structures", "parent_ids"])
def test_cache_arrays_need_record_lists(tmp_path, field):
    cfg = _config(tmp_path)
    task = cfg.steps[0]
    root = cfg.step_dir(task)
    step.run_step(cfg, task, _seed_state(["0"]))
    path = root / "_cache" / "step.json"
    doc = json.loads(path.read_bytes())
    doc[field] = {}
    path.write_text(json.dumps(doc), encoding="utf-8")
    with pytest.raises(CacheError, match="lists"):
        cache.load(root)


def test_non_array_archive_member_is_a_cache_error(tmp_path):
    import zipfile

    sidecar = tmp_path / "arrays.npz"
    with zipfile.ZipFile(sidecar, "w") as archive:
        archive.writestr("positions.npy", b"not an array")
    with pytest.raises(CacheError, match="sidecar"):
        cache._read_arrays(sidecar)
