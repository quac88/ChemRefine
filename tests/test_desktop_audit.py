"""Lock and disclosure policy for the standalone distribution inventory."""

import json
import runpy
from collections.abc import Mapping
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import Mock

import pytest

AUDIT = Path(__file__).parents[1] / "packaging" / "desktop" / "audit.py"


def test_disjoint_groups_cover_every_desktop_and_offline_worker_distribution():
    module = runpy.run_path(str(AUDIT))
    entries = module["inventory"]()
    assert {row["scope"] for row in entries} >= {
        "macos-arm64",
        "macos-x86_64",
        "windows-x86_64",
        "linux-x86_64",
        "worker/worker_wheels",
        "builder",
    }
    groups = module["batches"](entries)
    assert sum(map(len, groups)) == len({(row["name"], row["version"]) for row in entries})
    assert {"proxy-tools", "pillow", "numpy"} <= {row["name"] for row in entries}
    for group in groups:
        assert len({pin.split("==")[0] for pin in group}) == len(group)


def test_unsigned_preview_exception_cannot_hide_other_findings(monkeypatch, tmp_path):
    module = runpy.run_path(str(AUDIT))
    finding = {
        "name": "pillow",
        "version": "13.0.0",
        "id": "CVE-2026-137940",
        "aliases": ["GHSA-rr9w-vmjp-9cg9"],
        "fixed_in": [],
    }
    allowed = module["preview_only"]
    assert allowed(finding)
    change: Mapping[str, object]
    for change in (
        {"fixed_in": ["13.0.1"]},
        {"version": "14.0.0"},
        {"name": "other"},
        {"aliases": []},
    ):
        assert not allowed({**finding, **change})
    output = tmp_path / "record.json"
    audit = module["audit"]
    monkeypatch.setitem(audit.__globals__, "inspect", lambda *_: [finding])
    with pytest.raises(SystemExit, match="blocked"):
        audit(output, False)
    audit(output, True)
    assert finding in json.loads(output.read_bytes())["findings"]


def test_no_missing_or_ambiguous_results_are_accepted(monkeypatch, tmp_path):
    module = runpy.run_path(str(AUDIT))
    pins = ["thing==1.0"]
    entry = {"name": "thing", "version": "1.0", "vulns": []}
    response = SimpleNamespace(returncode=0, stdout=json.dumps({"dependencies": [entry]}))
    run = Mock(return_value=response)
    monkeypatch.setattr(module["subprocess"], "run", run)
    inspect = module["inspect"]
    assert inspect(pins, tmp_path) == []
    assert "--disable-pip" in run.call_args.args[0]
    response.returncode = 1
    with pytest.raises(RuntimeError, match="Inconsistent"):
        inspect(pins, tmp_path)
    response.stdout = json.dumps({"dependencies": [{**entry, "skip_reason": "unsupported"}]})
    with pytest.raises(RuntimeError, match="coverage"):
        inspect(pins, tmp_path)
    response.returncode = 2
    with pytest.raises(RuntimeError, match="finish"):
        inspect(pins, tmp_path)
