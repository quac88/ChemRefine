"""Compare the Rust decision tables and check that a faulty planner cannot authorize work."""

# ruff: noqa: S101 -- pytest assertions
from itertools import product
from typing import get_args

import _chemrefine_planner_test as native
import pytest
import replay
from native_planner import rust_planner
from replay_snapshot import snapshot

from chemrefine import cache, recovery, step
from chemrefine.config import FailurePolicy, StepConfig, load_config
from chemrefine.errors import ChemRefineError
from chemrefine.recovery import Action


@pytest.mark.parametrize("mode", ["resume", "cache-only"])
@pytest.mark.parametrize("current", get_args(FailurePolicy))
@pytest.mark.parametrize("stored", [*get_args(FailurePolicy), "unknown"])
@pytest.mark.parametrize("failed", [False, True])
def test_hit(mode, current, stored, failed):
    """All policy changes, with and without a failure ledger, for each reader."""
    config = StepConfig(step=1, engine="fake", on_failure=current)
    stale = step._policy_conflict(stored, config)
    if failed and stale and mode == "cache-only":
        expected = "refuse"
    elif failed and (stale or config.leaves_failures_pending) and mode == "resume":
        expected = "repair"
    else:
        expected = "serve"
    assert native.cache_v2(mode, stored, current, failed) == expected


def test_miss_and_manifest():
    assert native.cache_v2("resume", None, "stop", False) == "manifest"
    assert native.cache_v2("cache-only", None, "stop", False) == "refuse"
    for mode, absent, empty, legacy in [
        ("resume", "full-run", "full-run", "refuse-unstamped"),
        ("rebuild", "refuse-absent", "inspect", "inspect"),
    ]:
        assert native.manifest_v2(mode, "absent") == absent
        assert native.manifest_v2(mode, "empty") == empty
        assert native.manifest_v2(mode, "legacy") == legacy
        assert native.manifest_v2(mode, "stamped") == "inspect"


def test_identity_and_search():
    for held, current in product(["", "A", "a"], repeat=2):
        assert native.fingerprint_v2(held, current) is (held == current)
        assert native.search_conflict_v2(False, held, current) is False
        assert native.search_conflict_v2(True, held, current) is (bool(held) and held != current)
        resume = "inspect" if held == current else "run"
        rebuild = "refuse-mismatch" if held and held != current else "inspect"
        assert native.artifact_stamp_v2("resume", held, current) == (
            resume if held else "refuse-unstamped"
        )
        assert native.artifact_stamp_v2("rebuild", held, current) == rebuild
    assert native.fingerprint_v2(None, "") is False


def test_ordered_differences():
    """ID order is lexical, independent of which manifest listed a parent first."""
    ids = ("2", "10", "0-1", "μ")
    maps = [
        {sid: key for sid, key in zip(ids, keys, strict=True) if key is not None}
        for keys in product([None, "", "A", "B"], repeat=len(ids))
    ]
    for current, stored in product(maps, repeat=2):
        changed = sorted(k for k in current if stored.get(k) != current[k])
        foreign = sorted(k for k in stored if current.get(k) != stored[k])
        missing = sorted(current.keys() - stored.keys())
        assert native.rows_v2(current, stored) == (changed, foreign, missing)


def test_unpaired_surrogates_preserve_row_identity_and_order():
    """Damaged IDs must remain distinct from each other and from their encoded text."""
    from native_planner import NativePlanner

    from chemrefine import _decisions as d

    first, second = chr(0xD800), chr(0xD801)
    ids = [second, "eda080", "μ", first, chr(0x10000), chr(0xE000), "2"]
    current = dict.fromkeys(ids, ("key", ""))
    stored = {sid: ("other", "") for sid in ids if sid != first}
    stored["eda080"] = current["eda080"]
    expected = ["2", "μ", first, second, chr(0xE000), chr(0x10000)]
    with d.using(NativePlanner().recovery):
        assert d.choose(d.Rows("resume", current, stored), expected) == expected
        differences = ([sid for sid in expected if sid != first], [first])
        assert d.choose(d.Rows("rebuild", current, stored), differences) == differences


def test_invalid_evidence():
    for mode in ("execute", "rebuild", "unknown"):
        with pytest.raises(ValueError):
            native.cache_v2(mode, "stop", "stop", False)
    with pytest.raises(ValueError):
        native.cache_v2("resume", None, "best", True)
    with pytest.raises(ValueError):
        native.cache_v2("resume", "stop", "unknown", True)
    with pytest.raises(ValueError):
        native.manifest_v2("cache-only", "empty")
    with pytest.raises(ValueError):
        native.manifest_v2("rebuild", "unknown")
    with pytest.raises(ValueError):
        native.product_v2("rebuild", "unknown")
    with pytest.raises(ValueError):
        native.product_v2("cache-only", "complete")
    with pytest.raises(ValueError):
        native.artifact_stamp_v2("execute", "then", "now")
    with pytest.raises(TypeError):
        native.rows_v2({"0": 1}, {})


@pytest.mark.parametrize(
    ("operation", "answer", "invalidate"),
    [
        ("fingerprint_v2", False, False),
        ("fingerprint_v2", ValueError("bad binding"), False),
        ("cache_v2", "repair", False),
        ("manifest_v2", "full-run", True),
        ("rows_v2", (["0"], [], []), True),
    ],
)
def test_disagreement_cannot_trigger_work(tmp_path, monkeypatch, operation, answer, invalidate):
    """Refuse wrong answers before archiving a matching row or reusing the wrong files."""
    case = replay.extract_case(replay.recording("conformers"), tmp_path)
    replay.relocate(case)
    config = load_config(case.config_path)
    if invalidate:
        cache.invalidate(config.step_dir(config.steps[0]))
    before = snapshot(case)

    def wrong(*args):
        if isinstance(answer, Exception):
            raise answer
        return answer

    with (
        monkeypatch.context() as fault,
        rust_planner(),
        pytest.raises(ChemRefineError, match="workflow planner"),
    ):
        fault.setattr(native, operation, wrong)
        recovery.execute(config, Action.RESUME)
    assert snapshot(case) == before
    assert recovery.execute(config, Action.RESUME) == 0


def test_malformed_stored_keys_are_mismatches_not_absences():
    """Even an escaped lone surrogate in damaged JSON must not count as unstamped."""
    from native_planner import NativePlanner

    from chemrefine import _decisions as d

    broken = chr(0xD800)
    with d.using(NativePlanner().recovery):
        assert not d.choose(d.Identity("fingerprint", broken, "current"), False)
        assert d.choose(d.Cache(True, True, broken, "skip", True), "repair") == "repair"
        assert d.choose(d.Search(True, broken, "current"), True)
        stamp = d.ArtifactStamp("rebuild", broken, "current")
        assert d.choose(stamp, "refuse-mismatch") == "refuse-mismatch"
