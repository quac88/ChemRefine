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
