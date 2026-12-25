"""Exercise the catalog CLI with private directories and a temporary project socket."""

from __future__ import annotations

import json
import os
import socket
import subprocess
import sys
import tempfile
import threading
from pathlib import Path
from unittest.mock import Mock

import pytest
from catalog_samples import manifest
from typer.testing import CliRunner

from chemrefine import catalog_commands as commands
from chemrefine import catalog_service as service
from chemrefine import cli
from chemrefine.catalog import Catalog
from chemrefine.errors import ConfigError


@pytest.fixture(autouse=True)
def private(tmp_path, monkeypatch):
    monkeypatch.setenv("HOME", str(tmp_path))
    monkeypatch.setenv("XDG_CONFIG_HOME", str(tmp_path / "config"))
    monkeypatch.setenv("XDG_DATA_HOME", str(tmp_path / "data"))
    monkeypatch.setenv("XDG_STATE_HOME", str(tmp_path / "state"))
    monkeypatch.setattr(commands, "default_root", lambda: tmp_path / "private")
    monkeypatch.setattr(service, "default_root", commands.default_root)


def _call(*args, error=False):
    result = CliRunner().invoke(cli.app, ["catalog", *map(str, args)])
    if error:
        assert result.exit_code == ConfigError.exit_code, result.output
        assert not result.stdout
        return result.stderr
    assert result.exit_code == 0, (result.output, result.exception)
    assert not result.stderr
    return json.loads(result.stdout)


def test_catalog_is_discovered_without_loading_the_database():
    code = """
from chemrefine import cli
from typer.testing import CliRunner
import sys
assert 'catalog' in cli.SUBCOMMANDS
assert CliRunner().invoke(cli.app, ['--help']).exit_code == 0
assert 'chemrefine.catalog' not in sys.modules
assert 'chemrefine.catalog_commands' not in sys.modules
assert 'chemrefine.catalog_service' not in sys.modules
"""
    subprocess.run([sys.executable, "-c", code], check=True)
    help_result = CliRunner().invoke(cli.app, ["catalog", "--help"])
    assert help_result.exit_code == 0 and "archive" in help_result.stdout


def test_preview_and_archive_recheck_identity_before_writing(tmp_path, monkeypatch):
    config = tmp_path / "input.yaml"
    config.write_text("input: seed.xyz\nsteps: [{step: 1, engine: fake}]\n")
    sample = manifest()
    capture = Mock(return_value=sample)
    monkeypatch.setattr(commands, "capture", capture)
    options = [config, "--producer", "lab", "--label", "Example"]
    review = _call("preview", *options)
    assert review == {
        "revision": sample.revision,
        "manifest": sample.model_dump(mode="json"),
        "summary": sample.summary(),
    }
    assert capture.call_args.args[1:] == ("lab", "Example")
    assert not commands.default_root().exists()
    assert "Missing option" in _call("archive", *options, error=True)
    assert _call("init")["initialized"]
    capture.return_value = manifest(run_id="b" * 32)
    assert "revision differs" in _call(
        "archive", *options, "--approve", sample.revision, error=True
    )
    assert _call("list") == []
    capture.return_value = sample
    assert _call("archive", *options, "--approve", sample.revision) == {
        "revision": sample.revision,
        "created": True,
    }
    assert capture.call_count == 3
    assert _call("list") == [sample.summary()]
    assert _call("show", sample.revision) == review


def test_filters_verification_reindex_and_bundle_roundtrip(tmp_path):
    source = tmp_path / "source"
    options = ["--root", source]
    assert _call("init", *options)["root"] == str(source)
    db = Catalog(source)
    sample = manifest()
    db.ingest(sample)
    assert _call("search", "Example", "--engine", "pyscf", "--evidence", "cache", *options) == [
        sample.summary()
    ]
    assert _call("search", "Example", "--evidence", "scientific", *options) == []
    assert _call("list", "--limit", 1, "--offset", 1, *options) == []
    observations = _call("observations", "--selected", "--engine", "pyscf", *options)
    assert len(observations) == 1 and observations[0]["formula"] == "H2O"
    assert observations[0]["energy_hartree"] == -76.27
    assert (
        _call("observations", "--geometry", observations[0]["geometry"], *options) == observations
    )
    assert _call("observations", "--geometry", "0" * 64, *options) == []
    assert _call("verify", *options)["runs"] == 1
    assert _call("reindex", *options)["observations"] == 1
    destination = tmp_path / "water.bundle"
    assert _call("export", sample.revision, destination, *options) == {
        "revision": sample.revision,
        "destination": str(destination),
    }
    _call("init")
    assert _call("import", destination)["created"]
    assert not _call("import", destination)["created"]
    assert _call("show", sample.revision)["manifest"] == sample.model_dump(mode="json")
    assert "either" in _call("list", "--socket", tmp_path / "sock", *options, error=True)
    assert "either" in _call(
        "show", sample.revision, "--socket", tmp_path / "sock", *options, error=True
    )


@pytest.mark.skipif(not hasattr(socket, "SO_PEERCRED"), reason="Linux peer credentials")
def test_project_socket_commands_and_explicit_member_selection(tmp_path, monkeypatch):
    project = tmp_path / "published"
    db = Catalog(project)
    db.initialize()
    sample = manifest()
    db.ingest(sample)
    _call("init")
    with tempfile.TemporaryDirectory() as short:
        endpoint = Path(short) / "catalog.sock"
        options = ["--socket", endpoint]
        with service.listener(project, endpoint) as server:
            thread = threading.Thread(target=server.serve_forever, kwargs={"poll_interval": 0.01})
            thread.start()
            try:
                assert _call("list", *options) == [sample.summary()]
                assert _call("search", "Example", "--engine", "pyscf", "--limit", 1, *options) == [
                    sample.summary()
                ]
                assert _call("show", sample.revision, *options)["manifest"] == sample.model_dump(
                    mode="json"
                )
                assert _call("list") == []
                assert _call("pull", sample.revision, *options)["created"]
                assert _call("list") == [sample.summary()]
            finally:
                server.shutdown()
                thread.join(timeout=3)

        seen = []
        monkeypatch.setattr(
            service._Server, "serve_forever", lambda self: seen.append(self.members)
        )
        for flags in [[], ["--uid", "1201", "--uid", "1202"]]:
            result = CliRunner().invoke(
                cli.app, ["catalog", "serve", "--root", str(project), *map(str, options), *flags]
            )
            assert result.exit_code == 0, result.output
        assert seen == [{os.geteuid()}, {1201, 1202}]
