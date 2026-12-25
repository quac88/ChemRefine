"""The CLI and authenticated GUI expose the same safe, read-only resource report."""

from __future__ import annotations

import json
import sys
from types import ModuleType
from unittest.mock import Mock

import pytest
from typer.testing import CliRunner

from chemrefine import cli
from chemrefine.errors import ConfigError
from chemrefine.gui.app import create_app

_AUTH = {"X-ChemRefine-Token": "test"}
_URL = "/api/compute/resources"
_PATH = "study folder/input.yaml"
_ITEM = {
    "name": "here",
    "kind": "local",
    "cpus": 4,
    "gpus": None,
    "memory_gb": None,
    "route": "run",
    "prepared_image": False,
    "basis": "host",
    "provider": None,
    "region": None,
    "accelerator": None,
    "max_workers": 1,
    "max_minutes": None,
    "status": "unassessed",
    "issues": [],
    "unknowns": [],
    "steps": [],
}
_REPORT = {
    "schema": "chemrefine.resources/1",
    "resources": [
        _ITEM,
        {**_ITEM, "name": "lab", "kind": "elastic", "gpus": 0, "memory_gb": 16, "route": "cloud"},
    ],
    "services": [{"name": "research", "kind": "ibm", "route": "check"}],
}


@pytest.fixture
def describe(monkeypatch):
    module = ModuleType("chemrefine.resource_report")
    module.describe = Mock(return_value=_REPORT)
    monkeypatch.setitem(sys.modules, module.__name__, module)
    return module.describe


@pytest.fixture
def client():
    return create_app(token="test").test_client()


@pytest.mark.parametrize("path", [None, _PATH])
def test_cli_and_gui_return_the_unmodified_report(path, describe, client):
    args = ["compute", "resources", "--json"]
    if path is not None:
        args += ["--config", path]
    result = CliRunner().invoke(cli.app, args)
    assert result.exit_code == 0, result.output
    assert json.loads(result.stdout) == _REPORT
    describe.assert_called_once_with(path)
    describe.reset_mock()
    if path is None:
        response = client.get(_URL, headers=_AUTH)
        describe.assert_called_once_with()
    else:
        response = client.post(_URL, json={"config_path": path}, headers=_AUTH)
        describe.assert_called_once_with(path)
    assert response.status_code == 200 and response.cache_control.no_store
    assert response.get_json() == _REPORT


def test_cli_preserves_unknowns_and_separates_services_from_compute(describe):
    runner = CliRunner()
    listing = runner.invoke(cli.app, ["compute", "resources"])
    assert listing.exit_code == 0, listing.output
    assert (
        "here (local) · 4 CPUs · GPU count unknown · memory unknown · run · not assessed"
        in listing.stdout
    )
    assert "lab (elastic) · 4 CPUs · 0 GPUs · 16 GB RAM · cloud" in listing.stdout
    assert "research (ibm service) · check" in listing.stdout
    describe.return_value = {
        **_REPORT,
        "resources": [
            {
                **_ITEM,
                "status": "blocked",
                "issues": ["Insufficient CPUs."],
                "unknowns": ["GPU count unavailable."],
                "steps": [
                    {
                        "step": 1,
                        "engine": "first",
                        "ntasks": 1,
                        "cpus_per_task": 2,
                        "memory_mb": None,
                        "gpus": 0,
                    },
                    {
                        "step": 2,
                        "engine": "second",
                        "ntasks": 4,
                        "cpus_per_task": 1,
                        "memory_mb": 500,
                        "gpus": 1,
                    },
                ],
            },
            {**_ITEM, "name": "office", "status": "fits"},
            {**_ITEM, "name": "campus", "status": "unknown"},
        ],
    }
    fit = runner.invoke(cli.app, ["compute", "resources", "--config", _PATH])
    assert fit.exit_code == 0, fit.output
    assert "run · blocked" in fit.stdout
    assert "run · fits declared limits" in fit.stdout and "run · fit unknown" in fit.stdout
    assert "Blocked · Insufficient CPUs." in fit.stdout
    assert "Unknown · GPU count unavailable." in fit.stdout
    assert (
        "Step 1 (first) per job · 1 task · 2 CPUs/task · 0 GPUs · memory unspecified" in fit.stdout
    )
    assert "Step 2 (second) per job · 4 tasks · 1 CPU/task · 1 GPU · 500 MB RAM" in fit.stdout


def test_resources_rejects_unauthorized_or_ambiguous_inputs_before_assessment(describe, client):
    assert client.get(_URL).status_code == 401
    assert client.post(_URL, json={"config_path": _PATH}).status_code == 401
    for raw in (
        b"{}",
        b"null",
        b'{"config_path":"one","config_path":"two"}',
        b'{"config_path":"a","key":"PRIVATE"}',
        b'{"config_path": 1}',
        b'{"config_path":" "}',
        b'{"config_path":"bad\\u0000name"}',
    ):
        reply = client.post(_URL, data=raw, content_type="application/json", headers=_AUTH)
        assert reply.status_code == 400 and "PRIVATE" not in reply.text
    describe.assert_not_called()


def test_assessment_refusals_keep_the_cli_and_gui_error_contracts(describe, client):
    describe.side_effect = ConfigError("Unreadable workflow.")
    result = CliRunner().invoke(cli.app, ["compute", "resources", "--config", _PATH, "--json"])
    assert result.exit_code == ConfigError.exit_code
    assert result.stdout == "" and result.stderr.strip() == "ConfigError: Unreadable workflow."
    reply = client.post(_URL, json={"config_path": _PATH}, headers=_AUTH)
    assert reply.status_code == 400
    assert reply.get_json() == {"exit_code": ConfigError.exit_code, "error": "Unreadable workflow."}


def test_resource_listing_keeps_private_bindings_out_of_both_surfaces(
    tmp_path, monkeypatch, client
):
    from chemrefine import cloud_provider, compute, compute_ibm

    monkeypatch.setenv("HOME", str(tmp_path))
    monkeypatch.setenv("XDG_CONFIG_HOME", str(tmp_path / "profiles"))
    forbidden = Mock(side_effect=AssertionError("listing must stay offline"))
    monkeypatch.setattr(cloud_provider, "check_cloud", forbidden)
    monkeypatch.setattr(compute_ibm, "check_ibm", forbidden)
    compute.add({"name": "desk", "kind": "ssh", "host": "PRIVATE-host", "max_cores": 4})
    compute.add(
        {
            "name": "quantum",
            "kind": "ibm",
            "account": "PRIVATE-account",
            "instance": "PRIVATE-instance",
        }
    )
    compute.add(
        {
            "name": "batch",
            "kind": "elastic",
            "provider": "aws",
            "region": "us-east-1",
            "cpus": 4,
            "memory_gb": 8,
            "image_id": "docker:PRIVATE/team",
            "max_workers": 3,
            "max_minutes": 10,
            "hourly_usd": 1,
            "budget_usd": 4,
        }
    )
    listing = CliRunner().invoke(cli.app, ["compute", "resources", "--json"])
    assert listing.exit_code == 0, listing.output
    data = json.loads(listing.stdout)
    assert data == client.get(_URL, headers=_AUTH).get_json()
    assert {r["name"] for r in data["resources"]} == {"here", "desk", "batch"}
    assert [s["name"] for s in data["services"]] == ["quantum"]
    for field in ("PRIVATE", "image_id", "hourly_usd", "budget_usd"):
        assert field not in listing.output
    forbidden.assert_not_called()
