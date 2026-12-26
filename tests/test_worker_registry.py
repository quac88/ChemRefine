"""Exercise desktop environment selection and the original dev4 protocol offline."""

from __future__ import annotations

import json
from types import SimpleNamespace

import pytest

from chemrefine import __version__, compute, worker_setup
from chemrefine import remote_wire as wire
from chemrefine import worker_registry as registry
from chemrefine.errors import ConfigError
from chemrefine.gui.app import create_app


@pytest.fixture
def profiles(monkeypatch, tmp_path):
    for key in ("CONFIG", "STATE", "DATA"):
        monkeypatch.setenv(f"XDG_{key}_HOME", str(tmp_path / key))
    compute.add({"name": "lab", "kind": "cluster", "host": "alias", "max_cores": 4})
    monkeypatch.setattr(registry, "sys", SimpleNamespace(prefix=tmp_path / "python"))
    (tmp_path / "manifest.json").write_text(json.dumps({"worker_sha256": "1" * 64}))
    return compute.get_target("lab")


def test_settings_are_bound_to_exact_package_host_and_edition(profiles, tmp_path):
    original = registry.Runtime()
    assert registry.current(profiles) == original
    assert registry.options(profiles) == [original]
    assert registry.legacy(original.python) == original
    assert registry.legacy("~/scratch/.chemrefine-water-dev4/python").version == "2.0.0.dev4"
    assert registry.legacy(registry.BASE + "1.2.3rc1/bin/python").version == "1.2.3rc1"
    new = registry.Runtime(wheel="1" * 64, extra="pyscf")
    second = registry.Runtime(wheel="1" * 64, extra="pyscf", generation="2" * 24)
    registry.remember(profiles, new)
    registry.remember(profiles, second)
    assert registry.current(profiles) == second
    assert new.python != second.python != original.python
    assert registry.current(profiles.model_copy(update={"host": "different"})) == original
    with pytest.raises(ConfigError):
        registry.choose("lab", "other", new.key)
    with pytest.raises(ConfigError):
        registry.choose("lab", "alias", "/etc/python")
    registry.choose("lab", "alias", new.key)
    assert registry.current(profiles) == new
    registry.choose("lab", "alias", original.key)
    assert registry.current(profiles) == original
    assert len(registry.options(profiles)) == 3
    (tmp_path / "manifest.json").write_text(json.dumps({"worker_sha256": "2" * 64}))
    assert registry.options(profiles) == [original]


def test_damaged_environment_record_refuses_selection(profiles, monkeypatch):
    registry.remember(profiles, registry.Runtime())
    file = registry._directory(profiles) / "active.json"
    wire.save(file, registry.Runtime(version="1.0.0"))
    with pytest.raises(ConfigError, match="version"):
        registry.current(profiles)
    monkeypatch.setattr(registry.portable_files, "is_private", lambda *a, **kw: False)
    with pytest.raises(ConfigError, match="permissions"):
        registry.current(profiles)
    monkeypatch.setattr(registry.portable_files, "mkdir_private", lambda *a, **kw: None)
    with pytest.raises(ConfigError, match="registry"):
        registry.remember(profiles, registry.Runtime())


def test_private_switch_and_repair(profiles, monkeypatch):
    app = create_app(token="test", desktop=True)
    client = app.test_client()
    url = "http://127.0.0.1:51010"

    def post(body):
        return client.post(
            "/api/compute/worker-select",
            base_url=url,
            headers={"Origin": url, "X-ChemRefine-Token": "test"},
            json=body,
        )

    args = {"name": "lab", "host": "alias", "key": __version__}
    assert post({**args, "key": False}).status_code == 400
    assert post({**args, "unexpected": True}).status_code == 400
    assert post(args).status_code == 200
    monkeypatch.setattr(worker_setup, "_wheel", lambda: (b"empty", "1" * 64))
    calls = []
    monkeypatch.setattr(worker_setup, "_transfer", lambda *a: calls.append(a[1]))
    job = worker_setup.Installation("lab", confirm=True, extra="core", layout="repair")
    job.run()
    selected = registry.current(profiles)
    assert job.snapshot()["state"] == "complete" and selected.generation == job.log.attempt
    assert "repair" in calls[0]
    assert selected.python == job.snapshot()["python"]
    info = client.get(
        "/api/compute", headers={"X-ChemRefine-Token": "test"}, base_url=url
    ).get_json()
    row = next(t for t in info["targets"] if t["name"] == "lab")
    assert row["worker_key"] == selected.key and len(row["environments"]) == 2
    assert post(args).status_code == 200
    assert registry.current(profiles).wheel is None
    compute.remove("lab")
    compute.add({"kind": "cluster", "host": "other", "name": "lab", "max_cores": 4})
    with pytest.raises(ConfigError, match="profile changed"):
        worker_setup._send("alias", True, job.log)


def test_binding_cannot_be_moved_between_two_launches(profiles, tmp_path):
    ticket = wire.Ticket(
        run_id="a" * 20, nonce="b" * 64, digest="c" * 64, payload="e" * 64, workflows=1
    )
    selected = registry.Runtime(version="2.0.0rc1")
    assert registry.bound(tmp_path, ticket) is None
    registry.bind(tmp_path, ticket, selected)
    assert registry.bound(tmp_path, ticket) == selected
    with pytest.raises(ConfigError, match="identity"):
        registry.bound(tmp_path, ticket.model_copy(update={"nonce": "e" * 64}))
