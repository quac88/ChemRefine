"""A fake OpenTofu process exercises real snapshots, approvals and recovery on disk."""

from __future__ import annotations

import json
import stat
import subprocess
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import Mock

import pytest
from typer.testing import CliRunner

from chemrefine import cli, tofu
from chemrefine.errors import ConfigError


def _outputs(count):
    return (
        {"ssh_aliases": {"sensitive": False, "value": [f"lab-{i:03d}" for i in range(count)]}}
        if count
        else {}
    )


def _proposal(count):
    return {
        "timestamp": "different on each refresh",
        "configuration": {
            "root_module": {
                "variables": {"worker_count": {}},
                "outputs": {"ssh_aliases": {}},
                "resources": [{"mode": "managed"}],
            }
        },
        "planned_values": {
            "root_module": {"resources": [{"index": i} for i in range(count)]},
            "outputs": _outputs(count),
        },
        "resource_changes": [
            {
                "address": f"terraform_data.worker[{i}]",
                "change": {"actions": ["create" if count else "delete"], "before": "PRIVATE"},
            }
            for i in range(count or 1)
        ],
    }


@pytest.fixture
def site(tmp_path, monkeypatch):
    root = tmp_path / "state" / "chemrefine" / "opentofu" / "lab"
    source = tmp_path / "module with spaces"
    source.mkdir(mode=0o700)
    for name in ("main.tf", "site.auto.tfvars.json", "README.md", "terraform.tfstate"):
        path = source / name
        path.write_text("PRIVATE")
        path.chmod(0o600)
    binary = tmp_path / "tofu"
    binary.write_text("CLI")
    monkeypatch.setenv("HOME", str(tmp_path))
    monkeypatch.setenv("XDG_STATE_HOME", str(tmp_path / "state"))
    for key in (
        "TF_WORKSPACE",
        "TF_CLI_ARGS",
        "TF_VAR_worker_count",
        "TF_DATA_DIR",
        "TF_LOG",
        "AWS_SECRET_ACCESS_KEY",
        "CHEMREFINE_LLM_API_KEY",
        "PYTHONPATH",
    ):
        monkeypatch.setenv(key, "PRIVATE")
    monkeypatch.setattr(tofu.shutil, "which", lambda _: str(binary))
    fake = SimpleNamespace(
        source=source,
        binary=binary,
        root=root,
        work=root / "module",
        fail=None,
        version=b"OpenTofu v1.13.13\n",
        calls=[],
        review={},
        change=None,
        output=None,
    )

    def run(argv, **kwargs):
        work = kwargs["cwd"]
        assert source not in work.parents and work != source and root in work.parents
        assert kwargs["stdin"] == kwargs["stderr"] == subprocess.DEVNULL
        assert kwargs["timeout"] > 0 and kwargs["umask"] == 0o077 and kwargs["pass_fds"]
        assert argv[0] == str(binary) and "-auto-approve" not in argv
        assert "PRIVATE" not in str(argv) + str(kwargs["env"])
        assert kwargs["env"]["TF_WORKSPACE"] == "default"
        assert 'backend "local"' in (work / "chemrefine_backend.tf").read_text()
        cmd = argv[1]
        fake.calls.append(argv[1:])
        state = work / "terraform.tfstate"
        output = b""
        if cmd == fake.fail:
            return subprocess.CompletedProcess(argv, 1, b"PRIVATE", b"PRIVATE")
        if cmd == "version":
            output = fake.version
        elif cmd == "init":
            assert not state.exists() and not (work / "README.md").exists()
            plugins = work / ".terraform"
            plugins.mkdir(mode=0o700)
            (plugins / "plugin").write_bytes(b"pinned")
            (plugins / "plugin").chmod(0o600)
        elif cmd == "plan":
            n = int(next(x for x in argv if x.startswith("-var=")).split("=")[-1])
            assert ("-destroy" in argv) == (n == 0)
            plan_name = argv[-1].split("=")[-1]
            plan = work / plan_name
            plan.write_bytes(f"PRIVATE-{n}-{plan_name}".encode())
            plan.chmod(0o600)
            fake.review[plan_name] = n
        elif cmd == "show":
            raw = _proposal(fake.review[argv[-1]])
            raw["timestamp"] = str(len(fake.calls))
            if fake.change:
                fake.change(raw)
            output = json.dumps(raw).encode()
        elif cmd == "apply":
            assert argv[-1] == "reviewed.tfplan"
            assert json.loads((root / "deployment.json").read_text())["phase"] == "applying"
            count = fake.review[argv[-1]]
            state.write_text(
                json.dumps(
                    {
                        "version": 4,
                        "lineage": "original",
                        "outputs": _outputs(count),
                        "resources": [{"instances": [{"index_key": i} for i in range(count)]}],
                    }
                )
            )
            state.chmod(0o600)
        elif cmd == "output":
            output = fake.output or json.dumps(json.loads(state.read_bytes())["outputs"]).encode()
        else:
            raise AssertionError(argv)
        return subprocess.CompletedProcess(argv, 0, output, b"PRIVATE")

    fake.run = Mock(side_effect=run)
    monkeypatch.setattr(subprocess, "run", fake.run)
    return fake


def _cli(*args):
    result = CliRunner().invoke(cli.app, ["tofu", *args])
    assert result.exit_code == 0, result.output
    assert "PRIVATE" not in result.output
    return json.loads(result.stdout)


def _start(site, workers=2):
    proposal = tofu.plan("lab", site.source, workers)
    return tofu.apply("lab", proposal["approval"])


def test_real_command_contract_keeps_state_and_untracked_files_separate(site):
    before = {p.name: p.read_bytes() for p in site.source.iterdir()}
    proposal = _cli("plan", "lab", str(site.source), "--workers", "2")
    assert proposal["action"] == "apply" and len(proposal["changes"]) == 2
    assert _cli("status", "lab")["phase"] == "planned"
    with pytest.raises(ConfigError, match="successfully applied"):
        tofu.outputs("lab")
    with pytest.raises(ConfigError, match="fresh plan"):
        tofu.destroy("lab", proposal["approval"])
    result = _cli("apply", "lab", "--approve", proposal["approval"])
    assert result["phase"] == "ready" and result["ssh_aliases"] == ["lab-000", "lab-001"]
    assert _cli("outputs", "lab") == {"ssh_aliases": result["ssh_aliases"]}
    with pytest.raises(ConfigError, match="fresh plan"):
        tofu.apply("lab", proposal["approval"])
    assert stat.S_IMODE(site.root.stat().st_mode) == 0o700
    assert stat.S_IMODE((site.root / "deployment.json").stat().st_mode) == 0o600
    assert Path(proposal["plan_file"]) == site.work / "reviewed.tfplan"
    # Cleanup keeps working from its pinned copy after the source is moved.
    site.source = site.source.rename(site.source.with_name("relocated"))
    deletion = _cli("destroy", "lab")
    assert deletion["action"] == "destroy" and deletion["workers"] == 0
    assert sum(cmd[0] == "apply" for cmd in site.calls) == 1
    with pytest.raises(ConfigError, match="fresh plan"):
        tofu.apply("lab", deletion["approval"])
    assert _cli("destroy", "lab", "--approve", deletion["approval"])["phase"] == "destroyed"
    assert tofu.outputs("lab") == []
    assert {p.name: p.read_bytes() for p in site.source.iterdir()} == before
    assert sum(cmd[0] == "apply" for cmd in site.calls) == 2


def test_scale_down_zero_always_needs_a_new_explicit_destroy_approval(site):
    _start(site)
    first = tofu.plan("lab", site.source, 1)
    deletion = tofu.plan("lab", site.source, 0)
    assert deletion["action"] == "destroy"
    for wrong in (first["approval"], "bad"):
        with pytest.raises(ConfigError, match="fresh plan"):
            tofu.destroy("lab", wrong)
    assert tofu.destroy("lab", deletion["approval"])["workers"] == 0


@pytest.mark.parametrize("count", [-1, 257, False, 1.5, "2"])
def test_worker_count_rejected_before_initialization(site, count):
    with pytest.raises(ConfigError, match="worker count"):
        tofu.plan("lab", site.source, count)
    site.run.assert_not_called()


@pytest.mark.parametrize("name", ["", "../other", "--flag", "bad id", "a" * 64, None])
def test_bad_name_never_reaches_tools(site, name):
    with pytest.raises(ConfigError, match="deployment name"):
        tofu.plan(name, site.source, 1)
    site.run.assert_not_called()


@pytest.mark.parametrize(
    "change", ["source", "binary", "plugin", "review", "environment", "state", "remote", "swap"]
)
def test_drift_cannot_reach_apply(site, change, monkeypatch):
    proposal = tofu.plan("lab", site.source, 1)
    if change == "source":
        (site.source / "main.tf").write_text("changed")
    elif change == "binary":
        site.binary.write_text("replaced")
    elif change == "plugin":
        (site.work / ".terraform/plugin").write_text("changed")
    elif change == "review":
        Path(proposal["plan_file"]).write_text("changed")
    elif change == "environment":
        monkeypatch.setenv("AWS_PROFILE", "different-profile")
    elif change == "state":
        (site.work / "terraform.tfstate").write_text("{}")
        (site.work / "terraform.tfstate").chmod(0o600)
    elif change == "remote":
        site.change = lambda raw: raw.update(resource_drift=[{"change": "PRIVATE"}])
    else:
        site.change = lambda raw: Path(proposal["plan_file"]).write_text("changed under lock")
    with pytest.raises(ConfigError):
        tofu.apply("lab", proposal["approval"])
    assert "apply" not in [c[0] for c in site.calls]


def test_failed_apply_cannot_be_replayed_or_reconciled_blindly(site):
    proposal = tofu.plan("lab", site.source, 1)
    site.fail = "apply"
    with pytest.raises(ConfigError, match="apply failed") as refusal:
        tofu.apply("lab", proposal["approval"])
    assert "PRIVATE" not in str(refusal.value)
    interrupted = tofu.status("lab")
    assert interrupted["phase"] == "interrupted"
    with pytest.raises(ConfigError, match="fresh plan"):
        tofu.apply("lab", proposal["approval"])
    with pytest.raises(ConfigError, match="reconciliation"):
        tofu.destroy("lab")
    with pytest.raises(ConfigError, match="confirmation"):
        tofu.reconcile("lab", "wrong")
    assert (
        _cli("reconcile", "lab", "--confirm-state", interrupted["confirm_state"])["phase"]
        == "reconciled"
    )
    with pytest.raises(ConfigError, match="confirmation"):
        tofu.reconcile("lab", interrupted["confirm_state"])
    site.fail = None
    assert _start(site)["phase"] == "ready"


def test_killed_apply_and_missing_state_remain_fenced(site):
    _start(site)
    state = site.work / "terraform.tfstate"
    approval = tofu.destroy("lab")["approval"]
    original = site.run.side_effect

    def interrupted(argv, **kwargs):
        if argv[1] == "apply":
            raise KeyboardInterrupt
        return original(argv, **kwargs)

    site.run.side_effect = interrupted
    with pytest.raises(KeyboardInterrupt):
        tofu.destroy("lab", approval)
    stale = tofu.status("lab")["confirm_state"]
    state.unlink()
    with pytest.raises(ConfigError, match="confirmation"):
        tofu.reconcile("lab", stale)
    with pytest.raises(ConfigError, match="Restore missing"):
        tofu.reconcile("lab", tofu.status("lab")["confirm_state"])


@pytest.mark.parametrize(
    "names",
    [
        None,
        [],
        ["only-one"],
        ["lab", "LAB"],
        ["a", "-flag"],
        ["name", "host:22"],
        ["a", "me@host"],
        ["a", "bad command"],
        [3, 4],
    ],
)
def test_unsafe_incomplete_or_ambiguous_aliases_do_not_reach_a_plan(site, names):
    site.change = lambda p: p["planned_values"]["outputs"]["ssh_aliases"].update(value=names)
    with pytest.raises(ConfigError, match="alias"):
        tofu.plan("lab", site.source, 2)


@pytest.mark.parametrize(
    "failure",
    [
        "sensitive",
        "extra",
        "module",
        "resource",
        "provisioner",
        "index",
        "action",
        "address",
        "malformed",
    ],
)
def test_restrict_provider_module_and_never_disclose_raw_plan(site, failure):
    def alter(raw):
        root = raw["configuration"]["root_module"]
        if failure == "sensitive":
            raw["planned_values"]["outputs"]["ssh_aliases"]["sensitive"] = True
        elif failure == "extra":
            root["outputs"]["another"] = {}
        elif failure == "module":
            root["module_calls"] = {"child": {}}
        elif failure == "resource":
            root["resources"] = []
        elif failure == "provisioner":
            root["resources"][0]["provisioners"] = [{"type": "local-exec"}]
        elif failure == "index":
            raw["planned_values"]["root_module"]["resources"][0]["index"] = 30
        elif failure == "action":
            raw["resource_changes"][0]["change"]["actions"] = ["create", "delete"]
        elif failure == "address":
            raw["resource_changes"][0]["address"] = "PRIVATE;command"
        else:
            raw.pop("configuration")

    site.change = alter
    with pytest.raises(ConfigError) as failure_info:
        tofu.plan("lab", site.source, 1)
    assert "PRIVATE" not in str(failure_info.value)


def test_output_changed_during_apply_blocks_inventory(site):
    site.output = json.dumps({"ssh_aliases": {"value": ["other"], "sensitive": False}}).encode()
    with pytest.raises(ConfigError, match="inventory differs"):
        _start(site, 1)
    assert tofu.status("lab")["phase"] == "interrupted"
    with pytest.raises(ConfigError, match="successfully applied"):
        tofu.outputs("lab")


@pytest.mark.parametrize(
    "unsafe",
    ["symlink", "shared", "hardlink", "oversize", "override", "reserved", "empty", "overlap"],
)
def test_untrusted_module_inputs_cannot_start_provider_code(site, unsafe):
    root = site.source
    path = root / "main.tf"
    if unsafe == "symlink":
        (root / "copy.tf").symlink_to(path)
    elif unsafe == "hardlink":
        (root / "copy.tf").hardlink_to(path)
    elif unsafe == "shared":
        root.chmod(0o777)
    elif unsafe == "oversize":
        path.write_bytes(b"x" * (4 * 1024 * 1024 + 1))
    elif unsafe == "override":
        (root / "anything_override.tf").touch()
    elif unsafe == "reserved":
        (root / "chemrefine_backend.tf").touch()
    elif unsafe == "empty":
        path.unlink()
    else:
        root = root.parent
    with pytest.raises(ConfigError):
        tofu.plan("lab", root, 1)
    site.run.assert_not_called()


def test_relative_state_root_uses_the_operators_home(site, monkeypatch, tmp_path):
    monkeypatch.setenv("XDG_STATE_HOME", "relative")
    with tofu._locked("lab", create=True) as root:
        assert root.root == tmp_path / ".local/state/chemrefine/opentofu/lab"
    site.run.assert_not_called()


def test_failed_init_can_be_retried_and_lock_prevents_concurrent_actions(site):
    (site.source / ".terraform.lock.hcl").touch(mode=0o600)
    site.version = b"Terraform v1.13.13"
    with pytest.raises(ConfigError, match="Use OpenTofu"):
        tofu.plan("lab", site.source, 1)
    site.version = b"OpenTofu v1.13.1"
    tofu.plan("lab", site.source, 1)
    assert any("-lockfile=readonly" in cmd for cmd in site.calls)
    with tofu._locked("lab"), pytest.raises(ConfigError, match="Another operation"):
        tofu.plan("lab", site.source, 1)
    with pytest.raises(ConfigError, match="pinned"):
        tofu.plan("lab", site.source.parent, 1)


def test_missing_manifest_and_wrong_identity_never_adopt_an_untracked_workspace(site):
    _start(site)
    journal = site.root / "deployment.json"
    journal.write_text('{"name":"another","version":1}')
    with pytest.raises(ConfigError, match="journal"):
        tofu.status("lab")
    journal.unlink()
    with pytest.raises(ConfigError, match="no journal"):
        tofu.plan("lab", site.source, 1)


@pytest.mark.parametrize("fault", [OSError("PRIVATE"), subprocess.TimeoutExpired("PRIVATE", 1)])
def test_cli_failures_include_no_provider_text_or_traceback(site, fault):
    site.run.side_effect = fault
    result = CliRunner().invoke(
        cli.app, ["tofu", "plan", "lab", str(site.source), "--workers", "1"]
    )
    assert result.exit_code == ConfigError.exit_code
    assert "OpenTofu did not finish" in result.stderr
    assert "PRIVATE" not in result.output and not result.stdout


def test_missing_cli_is_actionable(site, monkeypatch):
    monkeypatch.setattr(tofu.shutil, "which", lambda _: None)
    with pytest.raises(ConfigError, match="Install OpenTofu"):
        tofu.plan("lab", site.source, 1)


def test_external_state_drift_requires_review_and_cannot_switch_lineages(site):
    _start(site)
    state = site.work / "terraform.tfstate"
    row = json.loads(state.read_bytes())
    state.write_text(json.dumps({**row, "lineage": "unrelated"}))
    with pytest.raises(ConfigError, match="unrelated"):
        tofu.reconcile("lab", tofu.status("lab")["confirm_state"])
    with pytest.raises(ConfigError, match="reconciliation"):
        tofu.outputs("lab")
    state.write_text(json.dumps({**row, "serial": 2}))
    assert tofu.reconcile("lab", tofu.status("lab")["confirm_state"])["phase"] == "reconciled"
    assert tofu.destroy("lab")["action"] == "destroy"


def test_aliases_and_worker_count_are_independently_checked(site):
    _start(site)
    replacement = _outputs(2)
    replacement["ssh_aliases"]["value"][0] = "another-worker"
    site.output = json.dumps(replacement).encode()
    with pytest.raises(ConfigError, match="inventory changed"):
        tofu.outputs("lab")
    site.output = None
    original = site.run.side_effect

    def inconsistent(argv, **kwargs):
        reply = original(argv, **kwargs)
        if argv[1] == "apply":
            state = site.work / "terraform.tfstate"
            data = json.loads(state.read_bytes())
            data["resources"] = []
            state.write_text(json.dumps(data))
        return reply

    site.run.side_effect = inconsistent
    with pytest.raises(ConfigError, match="unexpected worker count"):
        _start(site, 1)
    assert tofu.status("lab")["phase"] == "interrupted"
