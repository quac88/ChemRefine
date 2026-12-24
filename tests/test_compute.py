"""Offline compute inventory and the authenticated GUI API, using only temporary stores."""

from __future__ import annotations

import json
import os
import stat
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path
from unittest.mock import Mock

import pytest

from chemrefine import compute, compute_ibm, io, slurm
from chemrefine.errors import ConfigError
from chemrefine.gui.app import create_app

_AUTH = {"X-ChemRefine-Token": "test"}
_TARGET = {"kind": "local", "name": "Desk_1", "max_cores": 4}
_SERVICE = {"kind": "ibm", "name": "Lab", "account": "Group-1", "instance": "My Instance"}
_URL = "/api/compute"


@pytest.fixture(autouse=True)
def store(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Path:
    """Hide both real configuration roots, including any SDK account directory."""
    monkeypatch.setenv("HOME", str(tmp_path))
    monkeypatch.setenv("XDG_CONFIG_HOME", str(tmp_path / "xdg"))
    return tmp_path / "xdg" / "chemrefine" / "compute.json"


@pytest.fixture
def client():
    return create_app(token="test").test_client()


def test_inventory_is_offline_and_read_only(client, store, monkeypatch):
    monkeypatch.setattr(os, "sched_getaffinity", lambda pid: {2, 5})
    monkeypatch.setattr(compute.socket, "gethostname", lambda: "host")
    monkeypatch.setattr(slurm, "sbatch_available", lambda: True)
    expected = {"kind": "local", "name": "here", "max_cores": 2, "max_gpus": None, "host": None}
    assert compute.get_target("here").model_dump() == expected
    response = client.get(_URL, headers=_AUTH)
    assert response.cache_control.no_store
    assert response.get_json() == {
        "targets": [expected],
        "services": [],
        "machine": {"hostname": "host", "cpus": 2, "slurm": True},
    }
    assert not store.parent.exists()


def test_relative_xdg_does_not_place_profiles_in_projects(tmp_path, monkeypatch):
    monkeypatch.chdir(tmp_path)
    monkeypatch.setenv("XDG_CONFIG_HOME", "relative")
    monkeypatch.delattr(os, "sched_getaffinity")
    monkeypatch.setattr(os, "cpu_count", lambda: None)
    assert compute.add(_TARGET)["machine"]["cpus"] == 1
    assert not Path("relative").exists()
    monkeypatch.delenv("XDG_CONFIG_HOME")
    assert compute.get_target("Desk_1").max_cores == 4
    assert (tmp_path / ".config/chemrefine/compute.json").is_file()


def test_local_and_remote_profiles_roundtrip_without_connecting(client, store, monkeypatch):
    probe = Mock()
    monkeypatch.setattr(compute_ibm, "check_ibm", probe)
    for record in (
        _TARGET,
        {"name": "hpc", "kind": "slurm", "max_cores": 36, "max_gpus": 0},
        {"name": "vm", "kind": "cloud", "host": "vm.prod", "max_cores": 8, "max_gpus": 1},
        {"name": "pc", "kind": "ssh", "host": "lab-workstation", "max_cores": 8},
        _SERVICE,
        {**_SERVICE, "name": "other", "instance": "crn:v1:bluemix:public:service:us:a/a:b::"},
    ):
        response = client.post(_URL, json=record, headers=_AUTH)
        assert response.status_code == 200
        assert response.get_json() == compute.inventory()
    assert stat.S_IMODE(store.parent.stat().st_mode) == 0o700
    assert stat.S_IMODE(store.stat().st_mode) == 0o600
    assert json.loads(store.read_bytes())["version"] == 1
    assert compute.get_target("Desk_1").model_dump() == {**_TARGET, "host": None, "max_gpus": None}
    assert compute.get_target("vm").host == "vm.prod"
    assert compute.get_target("hpc").max_gpus == 0
    assert compute.get_service("Lab").model_dump() == _SERVICE
    assert len(compute.inventory()["services"]) == 2
    with pytest.raises(ConfigError, match="Unknown compute service"):
        compute.get_service("hpc")
    with pytest.raises(ConfigError, match="Unknown compute target"):
        compute.get_target("Lab")
    reply = client.delete(f"{_URL}/Lab", headers=_AUTH)
    assert reply.status_code == 200
    assert reply.get_json() == compute.inventory()
    assert [s["name"] for s in reply.get_json()["services"]] == ["other"]
    assert client.delete(f"{_URL}/Lab", headers=_AUTH).status_code == 400
    assert client.delete(f"{_URL}/here", headers=_AUTH).status_code == 400
    probe.assert_not_called()


@pytest.mark.parametrize(
    "bad",
    [{**_TARGET, "max_cores": value} for value in (0, -1, True, None, "4", 2.5)]
    + [{**_TARGET, "max_gpus": value} for value in (-1, False, "1", 0.1)]
    + [{**_TARGET, "name": value} for value in ("here", "a/b", ".hidden", "bad\n", "x" * 65, 5)]
    + [
        {**_TARGET, "kind": "ssh", "host": host}
        for host in ("a b", "user@host", "-flag", "ssh://lab", "a;id", "a\nb", "", None, 1)
    ]
    + [
        {**_TARGET, "host": "lab"},
        {**_TARGET, "kind": "slurm", "host": "lab"},
        {**_TARGET, "kind": "cloud"},
        {**_TARGET, "kind": "unknown"},
        {**_TARGET, "api_key": "NEVER_REVEAL"},
        {**_SERVICE, "token": "NEVER_REVEAL"},
        {**_SERVICE, "NEVER_REVEAL": "x"},
        {**_SERVICE, "instance": "Auto"},
        {**_SERVICE, "instance": None},
        {**_SERVICE, "instance": " "},
        {**_SERVICE, "account": ""},
        {**_SERVICE, "account": "a\nNEVER_REVEAL"},
        {**_SERVICE, "account": "--key"},
        {"name": "ibm", "kind": "ibm", "account": "foo"},
        {"name": "bad", "kind": "local"},
        [],
    ],
)
def test_bad_fields_are_refused_without_echo_or_persistence(client, bad, store):
    response = client.post(_URL, json=bad, headers=_AUTH)
    assert response.status_code == 400
    assert response.get_json()["exit_code"] == 2
    assert "NEVER_REVEAL" not in response.text
    assert not store.exists()


def test_duplicate_fields_or_malformed_json_are_rejected(client):
    for body in (b'{"name":"x","name":"y"}', b"NEVER_REVEAL", b"\xff", b"[" * 1200):
        response = client.post(_URL, data=body, headers=_AUTH)
        assert response.status_code == 400
        assert "NEVER_REVEAL" not in response.text


def test_ibm_setup_and_linking_validate_the_same_selectors():
    compute.validate_ibm_selectors("Group-1", "My Instance")
    with pytest.raises(ConfigError, match="explicit instance"):
        compute.validate_ibm_selectors("Group-1", "AUTO")


def test_invalid_name_never_reaches_the_store():
    invalid_names: list[object] = [42, [], "../NEVER_REVEAL"]
    for function in (compute.get_target, compute.get_service, compute.remove):
        for invalid in invalid_names:
            with pytest.raises(ConfigError, match="Invalid compute profile name"):
                function(invalid)


def test_profile_creation_never_replaces_an_existing_binding(store):
    compute.add(_TARGET)
    original = store.read_bytes()
    for record in (_TARGET, _SERVICE):
        with pytest.raises(ConfigError, match="already in use"):
            compute.add({**record, "name": _TARGET["name"]})
        assert store.read_bytes() == original


def test_only_an_explicit_authorized_check_looks_up_one_service(client, monkeypatch):
    check = Mock(return_value={"backends": ["device"]})
    monkeypatch.setattr(compute_ibm, "check_ibm", check)
    compute.add(_SERVICE)
    path = f"{_URL}/check"
    payload = {"name": "Lab"}
    assert client.get(_URL).status_code == 401
    assert client.post(_URL, json=_TARGET).status_code == 401
    assert client.delete(f"{_URL}/Lab").status_code == 401
    assert client.post(path, json=payload).status_code == 401
    for bad in ({"name": 4}, {**payload, "account": "NEVER_REVEAL"}, {}, {"name": "here"}):
        response = client.post(path, json=bad, headers=_AUTH)
        assert response.status_code == 400
        assert "NEVER_REVEAL" not in response.text
    check.assert_not_called()
    response = client.post(path, json=payload, headers=_AUTH)
    assert response.cache_control.no_store
    assert response.get_json() == {"backends": ["device"]}
    check.assert_called_once_with("Group-1", "My Instance")
    check.side_effect = ConfigError("Connection failed.")
    response = client.post(path, json=payload, headers=_AUTH)
    assert response.status_code == 400
    assert response.get_json() == {"error": "Connection failed.", "exit_code": 2}


@pytest.mark.parametrize(
    "doc",
    [
        {},
        {"version": 2, "profiles": []},
        {"version": True, "profiles": []},
        {"version": 1, "profiles": [_TARGET, _TARGET]},
        {"version": 1, "profiles": [{**_TARGET, "name": "here"}]},
        {"version": 1, "profiles": [{**_SERVICE, "api_key": "NEVER_REVEAL"}]},
        {"version": 1, "profiles": [], "extra": True},
        "invalid",
    ],
)
def test_broken_store_never_leaks_or_gets_overwritten(store, doc):
    store.parent.mkdir(parents=True, mode=0o700)
    raw = json.dumps(doc).encode()
    store.write_bytes(raw)
    store.chmod(0o600)
    for operation in (compute.inventory, lambda: compute.add(_TARGET), lambda: compute.remove("x")):
        with pytest.raises(ConfigError, match="Invalid or unsupported") as exc:
            operation()
        assert "NEVER_REVEAL" not in str(exc.value)
        assert store.read_bytes() == raw


def test_unsafe_storage_is_never_followed_or_replaced(store, tmp_path):
    compute.add(_TARGET)
    store.chmod(0o644)
    with pytest.raises(ConfigError, match="0600"):
        compute.inventory()
    store.unlink()
    store.symlink_to(tmp_path / "missing")
    with pytest.raises(ConfigError, match="0600"):
        compute.add(_SERVICE)
    assert store.is_symlink()
    store.parent.chmod(0o777)
    with pytest.raises(ConfigError, match="directory"):
        compute.inventory()


def test_filesystem_refusals_leave_the_original_intact(store, monkeypatch):
    compute.add(_TARGET)
    original = store.read_bytes()
    with monkeypatch.context() as patch:
        patch.setattr(Path, "read_bytes", Mock(side_effect=PermissionError))
        with pytest.raises(ConfigError, match="Cannot read"):
            compute.inventory()
    monkeypatch.setattr(io, "atomic_write", Mock(side_effect=OSError("NEVER_REVEAL")))
    with pytest.raises(ConfigError, match="Cannot save") as exc:
        compute.add(_SERVICE)
    assert "NEVER_REVEAL" not in str(exc.value)
    assert store.read_bytes() == original


def test_concurrent_edits_do_not_lose_profiles():
    entries = [{**_TARGET, "name": f"t-{n}"} for n in range(12)]
    with ThreadPoolExecutor(max_workers=6) as workers:
        list(workers.map(compute.add, entries))
        list(workers.map(compute.remove, [e["name"] for e in entries[:6]]))
    assert {t["name"] for t in compute.inventory()["targets"]} == {
        "here",
        *(e["name"] for e in entries[6:]),
    }
