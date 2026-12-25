"""Unprivileged local broker tests. Pool operations are replaced before any requests."""

from __future__ import annotations

import json
import os
import secrets
import socket
import sqlite3
import tempfile
import threading
from concurrent.futures import ThreadPoolExecutor
from contextlib import contextmanager
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import Mock

import pytest
from typer.testing import CliRunner

import chemrefine
from chemrefine import sharing as share
from chemrefine import sharing_socket as wire
from chemrefine.errors import ConfigError
from chemrefine.sharing_commands import app

pytestmark = pytest.mark.skipif(not hasattr(socket, "SO_PEERCRED"), reason="Linux socket service")
_UID = os.geteuid() if hasattr(os, "geteuid") else -1
_OTHER = _UID + 1
_PLAN = {"action": "plan", "pool": "lab", "workflow": "water", "workers": 3}
_POLICY = share.Limits(
    workflows=["water"],
    workers=2,
    cpus=8,
    gpus=2,
    minutes=20,
    worker_minutes=80,
    cpu_minutes=320,
    gpu_minutes=80,
    budget_cents=404,
)


@pytest.fixture
def pool(monkeypatch):
    """The mock deliberately includes private data that no caller should receive."""
    result = {
        "workers": 2,
        "cpus": 8,
        "gpus": 2,
        "max_minutes": 20,
        "workflows": 3,
        "estimated_usd": 1.001,
        "digest": "f" * 64,
        "path": "/secret/home",
    }
    stub = SimpleNamespace(
        preview=Mock(side_effect=lambda *_: {**result, "approval": secrets.token_hex(32)}),
        launch=Mock(side_effect=lambda name, source, workers, approval: {"run_id": approval[:20]}),
        status=Mock(
            side_effect=lambda run: {"run_id": run, "state": "complete", "stdout": "PRIVATE"}
        ),
        values=result,
    )
    monkeypatch.setattr(chemrefine, "pool", stub, raising=False)
    return stub


@pytest.fixture
def state(tmp_path, pool):
    base = tmp_path / "private"
    share.initialize(base)
    folder = base / "catalog" / "water"
    folder.mkdir(mode=0o700)
    (folder / "templates").mkdir(mode=0o700)
    (folder / "templates" / "step1.inp").write_text("staff-owned")
    (folder / "templates" / "step1.inp").chmod(0o600)
    for uid in [None, _UID, _OTHER]:
        share.set_grant(base, "lab", uid, _POLICY, hours=1)
    return base


def _plan(base, uid=_UID):
    return share.respond(base, uid, _PLAN)["approval"]


def _action(base, ref, action="launch", uid=_UID):
    return share.respond(base, uid, {"action": action, "id": ref})


def test_identity_admission_and_conservative_charging(state, pool):
    assert (state / "sharing.sqlite3").stat().st_mode & 0o777 == 0o600
    result = share.respond(state, _UID, _PLAN)
    ref = result["approval"]
    assert len(ref) == 32 and result["workers"] == 2 and result["budget_cents"] == 101
    assert result["cpu_minutes"] == 160 and "/secret" not in str(result)
    with pytest.raises(ConfigError, match="No such"):
        _action(state, ref, uid=_OTHER)
    with pytest.raises(ConfigError, match="No such"):
        _action(state, ref, "status")
    assert _action(state, ref) == {"id": ref, "state": "held"}
    assert pool.launch.call_args.args[:3] == ("lab", str(state / "catalog" / "water"), 3)
    with pytest.raises(ConfigError, match="already used"):
        _action(state, ref)
    with pytest.raises(ConfigError, match="No such"):
        _action(state, ref, "status", _OTHER)
    with pytest.raises(ConfigError, match="allocation"):
        _plan(state, _OTHER)
    result = _action(state, ref, "status")
    assert result == {"id": ref, "state": "complete", "pool": "lab", "workflow": "water"}
    assert _action(state, ref, "status") == result
    pool.status.assert_called_once()
    _action(state, _plan(state))
    assert share.sweep(state)[0]["uid"] == _UID
    assert share.sweep(state) == []
    with pytest.raises(ConfigError, match="allocation"):
        _plan(state)


@pytest.mark.parametrize(
    ("field", "cap"),
    [
        ("workers", 1),
        ("cpus", 7),
        ("gpus", 1),
        ("minutes", 19),
        ("worker_minutes", 39),
        ("cpu_minutes", 159),
        ("gpu_minutes", 39),
        ("budget_cents", 100),
    ],
)
def test_both_policy_layers_limit_every_dimension(state, pool, field, cap):
    for uid in (_UID, None):
        share.set_grant(state, "lab", uid, _POLICY.model_copy(update={field: cap}), hours=1)
        with pytest.raises(ConfigError, match="allocation"):
            _plan(state)
        share.set_grant(state, "lab", uid, _POLICY, hours=1)
    pool.launch.assert_not_called()


def test_revoke_preserves_holds_and_renewal_requires_new_plan(state, pool):
    held, old = _plan(state), _plan(state)
    _action(state, held)
    share.set_grant(state, "lab", _UID, None)
    with pytest.raises(ConfigError, match="No active"):
        _action(state, old)
    assert _action(state, held, "status")["state"] == "complete"
    share.set_grant(state, "lab", _UID, _POLICY, hours=1)
    with pytest.raises(ConfigError, match="Grant changed"):
        _action(state, old)
    share.set_grant(state, "lab", None, None)
    with pytest.raises(ConfigError, match="No active"):
        _plan(state)
    pool.launch.assert_called_once()


def test_invalid_requests_grants_and_limits(state, pool):
    for key, value in [
        ("workflow", "../outside"),
        ("workers", True),
        ("uid", _OTHER),
        ("command", "execute"),
        ("api_key", "PRIVATE"),
        ("path", "/tmp"),
        ("action", "grant"),
    ]:
        with pytest.raises(ConfigError, match="Expected"):
            share.respond(state, _UID, {**_PLAN, key: value})
    with pytest.raises(ConfigError, match="outside"):
        share.respond(state, _UID, {**_PLAN, "workflow": "unknown"})
    with pytest.raises(ConfigError, match="peer"):
        _plan(state, 65534)
    for uid, name, hours in [(-1, "lab", 1), (_UID, "../private", 1), (_UID, "lab", 0)]:
        with pytest.raises(ConfigError):
            share.set_grant(state, name, uid, _POLICY, hours=hours)
    pool.preview.assert_not_called()


def test_stale_review_does_not_charge_or_submit(state, pool, monkeypatch):
    ref = _plan(state)
    pool.values["digest"] = "e" * 64
    with pytest.raises(ConfigError, match="plan changed"):
        _action(state, ref)
    pool.values["gpus"] = None
    with pytest.raises(ConfigError, match="Cannot recheck"):
        _action(state, ref)
    with pytest.raises(ConfigError, match="Cannot plan"):
        _plan(state)
    pool.values.update(gpus=0, workers=4)
    with pytest.raises(ConfigError, match="Cannot plan"):
        _plan(state)
    then = share.time.time()
    monkeypatch.setattr(share.time, "time", lambda: then + 601)
    with pytest.raises(ConfigError, match="expired"):
        _action(state, ref)
    monkeypatch.setattr(share.time, "time", lambda: then + 3601)
    with pytest.raises(ConfigError, match="No active"):
        _plan(state)
    pool.launch.assert_not_called()


def test_review_expires_during_final_check(state, pool, monkeypatch):
    ref = _plan(state)
    then = share.time.time()

    def slow(*args):
        monkeypatch.setattr(share.time, "time", lambda: then + 601)
        return {**pool.values, "approval": "a" * 64}

    pool.preview.side_effect = slow
    with pytest.raises(ConfigError, match="expired"):
        _action(state, ref)
    pool.launch.assert_not_called()


def test_plan_count_is_bounded(state):
    for _ in range(32):
        _plan(state)
    with pytest.raises(ConfigError, match="Too many"):
        _plan(state)


def test_unknown_status_and_crash_preserve_the_hold(state, pool):
    ref = _plan(state)
    pool.launch.side_effect = SystemExit(143)
    with pytest.raises(SystemExit):
        _action(state, ref)
    pool.status.side_effect = [RuntimeError("PRIVATE"), {"run_id": "wrong", "state": "complete"}]
    for _ in range(2):
        assert _action(state, ref, "status")["state"] == "unknown"
    with pytest.raises(ConfigError, match="already used"):
        _action(state, ref)
    with pytest.raises(ConfigError, match="allocation"):
        _plan(state)
    pool.launch.assert_called_once()


def test_ambiguous_responses_stay_held(state, pool):
    ref = _plan(state)
    pool.launch.side_effect = lambda *_: {"run_id": "unexpected"}
    assert _action(state, ref)["state"] == "unknown"
    pool.status.side_effect = lambda run: {"run_id": run, "state": "running"}
    assert share.sweep(state)[0]["state"] == "running"
    with pytest.raises(ConfigError, match="allocation"):
        _plan(state)


def test_unsafe_catalog_or_ledger_fails_closed(state, pool, tmp_path):
    bad = state / "catalog" / "water" / "escaped"
    bad.symlink_to(tmp_path)
    with pytest.raises(ConfigError, match="Cannot plan"):
        _plan(state)
    pool.preview.assert_not_called()
    linked = tmp_path / "linked"
    linked.symlink_to(state)
    with pytest.raises(ConfigError, match="without symlinks"):
        _plan(linked)
    with pytest.raises(ConfigError, match="trusted directory"):
        share.initialize(linked / "other")
    with pytest.raises(ConfigError):
        share.initialize(state)
    with sqlite3.connect(state / "sharing.sqlite3") as db:
        db.execute("PRAGMA user_version=42")
    db.close()
    with pytest.raises(ConfigError, match="Unsupported"):
        _plan(state)


@pytest.fixture
def endpoint():
    """An intentionally short path, also for CI with long pytest temporary directories."""
    with tempfile.TemporaryDirectory() as base:
        yield Path(base) / "share.sock"


@contextmanager
def _running(state, endpoint):
    with wire.listener(state, endpoint) as server:
        worker = threading.Thread(target=server.serve_forever, kwargs={"poll_interval": 0.01})
        worker.start()
        try:
            yield
        finally:
            server.shutdown()
            worker.join(timeout=3)


def test_concurrent_socket_approvals_are_counted_once(state, endpoint, pool):
    with _running(state, endpoint):
        assert endpoint.stat().st_mode & 0o777 == 0o660
        refs = [wire.request(endpoint, _PLAN)["approval"] for _ in range(2)]

        def submit(ref):
            try:
                return wire.request(endpoint, {"action": "launch", "id": ref})["state"]
            except ConfigError:
                return "denied"

        with ThreadPoolExecutor(max_workers=4) as clients:
            outcomes = list(clients.map(submit, refs + refs))
        assert sorted(outcomes) == ["denied"] * 3 + ["held"]
        pool.launch.assert_called_once()
        with pytest.raises(ConfigError, match="Expected"):
            wire.request(endpoint, {**_PLAN, "uid": _OTHER})
        with pytest.raises(ConfigError, match="Request refused"):
            wire.request(endpoint, {"too_long": "x" * 5000})
    assert not endpoint.exists()


def test_transport_refuses_untrusted_paths_and_peers(state, endpoint, monkeypatch):
    with pytest.raises(ConfigError, match="unavailable"):
        wire.request(endpoint, _PLAN)
    with pytest.raises(ConfigError, match="Expected"):
        wire.request(state, _PLAN)
    endpoint.parent.chmod(0o777)
    with pytest.raises(ConfigError, match="protected"), wire.listener(state, endpoint):
        pytest.fail("public directory admitted")
    endpoint.parent.chmod(0o700)
    with _running(state, endpoint):
        with pytest.raises(ConfigError, match="Cannot serve"), wire.listener(state, endpoint):
            pytest.fail("existing socket replaced")
        monkeypatch.setattr(wire, "_peer", lambda conn: _OTHER)
        with pytest.raises(ConfigError, match="mismatch"):
            wire.request(endpoint, _PLAN)


def test_commands_use_the_socket_and_only_local_operators_can_change_grants(
    tmp_path, endpoint, pool
):
    state = tmp_path / "admin"
    runner = CliRunner()

    def invoke(*args):
        result = runner.invoke(app, list(map(str, args)))
        assert result.exit_code == 0, result.output
        return json.loads(result.stdout)

    invoke("init", state)
    (state / "catalog" / "water").mkdir(mode=0o700)
    limits = [
        state,
        "lab",
        "--hours",
        1,
        "--workflow",
        "water",
        "--workers",
        2,
        "--cpus",
        8,
        "--minutes",
        20,
        "--cpu-minutes",
        200,
        "--worker-minutes",
        60,
        "--gpus",
        2,
        "--gpu-minutes",
        40,
        "--budget-cents",
        250,
    ]
    invoke("grant", *limits)
    invoke("grant", *limits, "--uid", _UID)
    invalid = runner.invoke(app, ["grant", *map(str, limits), "--uid", "1", "--workflow", "../a"])
    assert invalid.exit_code == 2
    with _running(state, endpoint):
        options = ["--socket", endpoint]
        preview = invoke("plan", "lab", "water", "--workers", 3, *options)
        launched = invoke("launch", preview["approval"], *options)
        assert invoke("status", launched["id"], *options)["state"] == "complete"
    invoke("revoke", state, "lab", "--uid", _UID)
    assert invoke("sweep", state) == []


def test_serve_is_a_foreground_command(state, endpoint, monkeypatch):
    service = Mock()
    monkeypatch.setattr(wire._Server, "serve_forever", service)
    result = CliRunner().invoke(app, ["serve", str(state), "--socket", str(endpoint)])
    assert result.exit_code == 0
    service.assert_called_once()


def test_real_pool_preview_and_staging_keep_the_private_binding(tmp_path, monkeypatch):
    """Stage a real local bundle through the broker with the controller launch replaced."""
    from chemrefine import pool, pool_store, workflows
    from chemrefine.pool_policy import ComputePolicy, ComputePool, PoolMember

    monkeypatch.setenv("XDG_CONFIG_HOME", str(tmp_path / "config"))
    monkeypatch.setenv("XDG_STATE_HOME", str(tmp_path / "state"))
    spawn = Mock()
    monkeypatch.setattr(pool, "_spawn", spawn)
    state = tmp_path / "broker"
    share.initialize(state)
    for uid in [None, _UID]:
        share.set_grant(state, "lab", uid, _POLICY, hours=1)
    folder = state / "catalog" / "water"
    workflows.copy_workflow("pyscf-water", folder)
    for file in folder.rglob("*"):
        file.chmod(0o700 if file.is_dir() else 0o600)
    pool_store.save(
        ComputePool(
            name="lab",
            members=(PoolMember(profile="here", minutes=10),),
            policy=ComputePolicy(max_cpus=4, max_workers=3, deadline_minutes=20),
        )
    )
    result = share.respond(state, _UID, _PLAN)
    assert result["workers"] == 1 and result["workflows"] == 1
    ref = result["approval"]
    launch = _action(state, ref)
    spawn.assert_called_once()
    run_id = spawn.call_args.args[0]
    status = _action(state, ref, "status")
    assert status["state"] == "pending"
    assert share.sweep(state)[0]["pool_run_id"] == run_id
    for response in [result, launch, status]:
        assert str(tmp_path) not in str(response)
        assert run_id not in str(response)


def test_slow_frames_have_an_absolute_deadline(monkeypatch):
    """A peer trickling bytes cannot keep one of the bounded handlers indefinitely."""
    connection = Mock()
    connection.gettimeout.return_value = 5.0
    connection.recv.return_value = b"{"
    monkeypatch.setattr(wire, "time", SimpleNamespace(monotonic=Mock(side_effect=[0.0, 1.0, 7.0])))
    with pytest.raises(TimeoutError):
        wire._read(connection)
    connection.recv.assert_called_once()
