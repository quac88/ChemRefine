"""Check dependency edits, parser outcomes, file interruptions and native disagreements."""

# ruff: noqa: S101 -- regression assertions
from dataclasses import replace
from itertools import product
from random import Random

import _chemrefine_planner_test as native
import pytest
from native_planner import NativePlanner
from test_cache import _cfg, _parents
from test_integrity import (
    test_incomplete_or_replaced_staging_file_cannot_be_published as interrupt,
)
from test_integrity import (
    test_one_conflicting_parent_blocks_reuse_before_archiving as conflict,
)
from test_integrity import (
    test_relative_manifest_paths_stay_with_the_step as containment,
)

from chemrefine import _decisions as d
from chemrefine import _integrity as i
from chemrefine import cache, io, lifecycle
from chemrefine.config import MinSample
from chemrefine.errors import ChemRefineError


@pytest.mark.parametrize("fault", ["swap", "truncate", "extra-link", "missing"])
def test_interrupted_publication(tmp_path, monkeypatch, fault):
    planner = NativePlanner()
    with d.using(planner.recovery):
        interrupt(tmp_path, monkeypatch, fault)
    assert "replacement" in planner.decisions


@pytest.mark.parametrize("name", ["../escaped", "", "x\x00y", "alias/file", "loop/file"])
def test_damaged_relative_references(tmp_path, name):
    with d.using(NativePlanner().recovery):
        containment(tmp_path, name)


def test_conflict_is_never_a_cache_miss(tmp_path):
    planner = NativePlanner()
    with d.using(planner.recovery):
        conflict(tmp_path)
    assert planner.decisions.count("input-proof") == 2


@pytest.mark.parametrize("terminated,converged", list(product([None, True, False], repeat=2)))
def test_engine_failure_precedence(terminated, converged):
    structure = replace(_parents("0")[0], terminated_normally=terminated, converged=converged)
    expected = lifecycle.failure_kind(structure)
    planner = NativePlanner()
    with d.using(planner.recovery):
        assert lifecycle.failure_kind(structure) is expected
    assert planner.decisions == ["diagnostic"]


@pytest.mark.parametrize("footer,cut", list(product([None, True, False], [True, False])))
def test_footer_precedes_cut_short(footer, cut):
    assert native.abnormal_v8(footer, cut) is (cut if footer is None else not footer)


@pytest.mark.parametrize(
    "case,expected",
    [
        ("missing", "MISSING_OUTPUT"),
        ("stopped", "NOT_TERMINATED_NORMALLY"),
        ("denied", "UNREADABLE"),
        ("invalid", "UNPARSEABLE"),
    ],
)
def test_parser_classifications(case, expected):
    assert native.diagnostic_v8(case, None, None) == expected


def test_dependency_scopes_across_workflow_edits(tmp_path):
    template = tmp_path / "template"
    template.write_bytes(b"v1")
    cfg = _cfg()
    parents = _parents("first", "second")
    model = tmp_path / "model.pt"
    model.write_bytes(b"v1")
    options = cfg.model_copy(update={"options": {"model_path": str(model)}})
    reference = cache.StepKey.of(cfg, parents, template)
    planner = NativePlanner()
    with d.using(planner.recovery):

        def key(step=cfg, rows=parents, **kw):
            return cache.StepKey.of(step, rows, template, **kw)

        assert key() == reference
        edited = cfg.model_copy(
            update={"sample": MinSample(method="min", count=1), "on_failure": "best"}
        )
        assert key(edited) == reference
        assert key(rows=parents[::-1]).row_keys == reference.row_keys[::-1]
        assert key(rows=parents[::-1]).fingerprint != reference.fingerprint
        changed = key(rows=(parents[0], replace(parents[1], energy_hartree=-1.0)))
        assert changed.row_keys[0] == reference.row_keys[0]
        assert changed.row_keys[1] != reference.row_keys[1]
        search = cache.ResolutionSpec({"target": "minimum"}, {"seed": 1})
        normal = key(resolution=search)
        other = key(resolution=replace(search, criterion={"target": "ts"}))
        repeat = key(resolution=replace(search, search={"seed": 2}))
        assert reference.row_keys == normal.row_keys == other.row_keys == repeat.row_keys
        assert len({k.fingerprint for k in (reference, normal, other, repeat)}) == 4
        assert normal.search_key == other.search_key != repeat.search_key
        for changes in [
            {"charge": 1},
            {"multiplicity": 2},
            {"engine_options": {"basis": "x"}},
            {"operation": "sp"},
        ]:
            assert set(key(**changes).row_keys).isdisjoint(reference.row_keys)
        for files in ({}, {"aux_files": {"file": model}}):
            for step in (options, cfg):
                model.write_bytes(b"v1")
                a = key(step, **files)
                model.write_bytes(b"v2")
                b = key(step, **files)
                assert (a != b) is (step is options or bool(files))
        template.write_bytes(b"v2")
        assert set(key().row_keys).isdisjoint(reference.row_keys)
    assert "dependencies" in planner.decisions


@pytest.mark.parametrize(
    "method,fact,expected,bad",
    [
        ("component_v8", i.Component(".."), False, True),
        ("manifest_path_v8", i.ManifestPath(False, ("a",), True), True, 1),
        ("diagnostic_v8", i.Diagnostic("denied"), "UNREADABLE", "MISSING_OUTPUT"),
        ("abnormal_v8", i.ExitEvidence(None, True), True, False),
        ("input_conflict_v8", i.InputProof(((True, True, False),)), True, False),
        ("dependencies_v8", i.Dependencies("search"), ("search",), ["criterion"]),
    ],
)
def test_faults_stop_the_driver(monkeypatch, method, fact, expected, bad):
    monkeypatch.setattr(native, method, lambda *_: bad)
    with (
        d.using(NativePlanner().recovery),
        pytest.raises(ChemRefineError, match=type(fact).__name__),
    ):
        d.choose(fact, expected)


def test_rejected_rename_retains_the_previous_result(tmp_path, monkeypatch):
    target = tmp_path / "step.json"
    target.write_bytes(b"before")
    monkeypatch.setattr(native, "replacement_v8", lambda *_: False)
    with d.using(NativePlanner().recovery), pytest.raises(ChemRefineError, match="Replacement"):
        io.atomic_write(target, b"after")
    assert list(tmp_path.iterdir()) == [target]
    assert target.read_bytes() == b"before"


def test_binding_rejects_unknown_kinds():
    with pytest.raises(ValueError):
        native.dependencies_v8("unknown", False, False)
    with pytest.raises(ValueError):
        native.dependencies_v8("step", False, True)
    with pytest.raises(ValueError):
        native.diagnostic_v8("unknown", None, None)
    with pytest.raises(ValueError):
        native.diagnostic_v8("denied", True, True)


@pytest.mark.parametrize("seed", range(8))
def test_generated_boundary_cases(seed):
    """Deterministic differential fuzzing with replayable seeds and non-UTF8 identifiers."""
    random = Random(seed)  # noqa: S311 -- fixed regression inputs
    alphabet = "abcδ/\0..\ud800_\N{SNOWMAN}"
    with d.using(NativePlanner().recovery):
        for _ in range(512):
            name = "".join(random.choices(alphabet, k=random.randrange(20)))
            assert i.safe_component(name) == (
                name not in {"", ".", ".."} and "/" not in name and "\0" not in name
            )
            fields = tuple(random.choices([False, True], k=3))
            assert i.Replacement(*fields).allowed() is all(fields)
            rows = tuple(
                tuple(random.choices([False, True], k=3)) for _ in range(random.randrange(12))
            )
            assert native.input_conflict_v8(rows) is ((True, True, False) in rows)


@pytest.mark.parametrize("damage", ["missing", "key", "digest", "duplicate", "extra", "null"])
def test_native_repair_validates_before_any_effect(tmp_path, damage):
    from test_integrity import test_repair_never_discards_a_parent_or_its_pending_failure as repair

    planner = NativePlanner()
    with d.using(planner.recovery):
        repair(tmp_path, damage)
    assert "cache" in planner.decisions
    if damage == "key":
        assert "rows" in planner.decisions
    if damage == "digest":
        assert "input-proof" in planner.decisions
