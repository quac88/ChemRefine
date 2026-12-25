"""End-to-end connection boundaries with isolated providers and credential managers."""

from __future__ import annotations

import json
import subprocess
from types import SimpleNamespace
from unittest.mock import Mock

import pytest

from chemrefine import (
    __version__,
    compute,
    compute_ibm,
    credential_store,
    ibm_connect,
    remote,
)
from chemrefine.errors import ConfigError
from chemrefine.gui.app import create_app

ORIGIN = "http://127.0.0.1:27189"
AUTH = {"X-ChemRefine-Token": "session"}
HEADERS = {**AUTH, "Origin": ORIGIN}
KEY = "temporary-example-key"
CRN = "crn:v1:bluemix:public:quantum-computing:us-east:a/abc:lab::"
DISCOVER = "/api/compute/ibm-instances"
CONNECT = "/api/compute/ibm-connect"
RECORD = {"name": "Quac", "instance": CRN, "key": KEY}


@pytest.fixture
def client(tmp_path, monkeypatch):
    monkeypatch.setenv("XDG_CONFIG_HOME", str(tmp_path))
    return create_app(token="session", desktop=True).test_client()


def post(client, path, body, headers=HEADERS):
    return client.post(path, base_url=ORIGIN, headers=headers, json=body)


@pytest.fixture
def vault(monkeypatch):
    values: dict[tuple[str, str], str] = {}
    backend = Mock()
    backend.get_password.side_effect = lambda service, name: values.get((service, name))
    backend.set_password.side_effect = lambda service, name, key: values.update(
        {(service, name): key}
    )
    backend.delete_password.side_effect = lambda service, name: values.pop((service, name))
    loader = Mock(
        return_value=SimpleNamespace(Keyring=lambda: backend, WinVaultKeyring=lambda: backend)
    )
    monkeypatch.setattr(credential_store, "import_module", loader)
    return SimpleNamespace(values=values, backend=backend, loader=loader)


@pytest.mark.parametrize(
    "osname,backend", [("darwin", "macOS"), ("linux", "SecretService"), ("win32", "Windows")]
)
def test_system_vault_only_and_errors_are_private(monkeypatch, vault, osname, backend):
    monkeypatch.setattr(credential_store, "sys", SimpleNamespace(platform=osname))
    credential_store.save("ibm", "test", KEY)
    vault.loader.assert_called_once_with("keyring.backends." + backend)
    assert credential_store.get("ibm", "test") == KEY
    credential_store.delete("ibm", "test")
    credential_store.delete("ibm", "test")
    assert credential_store.get("ibm", "test") is None
    vault.backend.set_password.side_effect = OSError(KEY)
    with pytest.raises(ConfigError) as error:
        credential_store.save("ibm", "test", KEY)
    assert error.value.__context__ is None and KEY not in str(error.value)
    vault.loader.side_effect = ImportError(KEY)
    with pytest.raises(ConfigError, match="Unlock"):
        credential_store.get("ibm", "test")


def test_key_never_enters_inventory_or_logs(client, monkeypatch, vault, tmp_path, caplog):
    row = {"crn": CRN, "name": "My lab", "region": "us-east"}
    discover = Mock(return_value=[row])
    verify = Mock(return_value=["ibm_example"])
    monkeypatch.setattr(ibm_connect, "discover", discover)
    monkeypatch.setattr(ibm_connect, "verify", verify)
    initial = post(client, DISCOVER, {"key": KEY})
    assert initial.get_json() == {"instances": [row]} and initial.cache_control.no_store
    assert not vault.values and not list(tmp_path.iterdir())
    response = post(client, CONNECT, RECORD)
    assert response.get_json() == {"backends": ["ibm_example"], "name": "Quac"}
    assert response.cache_control.no_store
    profile = compute.get_service("Quac")
    assert compute.managed_account(profile.account)
    assert list(vault.values.values()) == [KEY]
    assert KEY not in json.dumps(compute.inventory())
    assert all(KEY.encode() not in f.read_bytes() for f in tmp_path.rglob("*") if f.is_file())
    check = post(client, "/api/compute/check", {"name": "Quac"})
    assert check.get_json() == {"backends": ["ibm_example"]}
    verify.assert_called_with(KEY, CRN)
    assert verify.call_count == 2
    assert post(client, CONNECT, RECORD).status_code == 400
    assert (
        post(client, "/api/compute", {**profile.model_dump(), "name": "alias"}).status_code == 400
    )
    assert vault.backend.set_password.call_count == 1
    vault.backend.delete_password.side_effect = PermissionError(KEY)
    reply = client.delete("/api/compute/Quac", headers=AUTH)
    assert reply.status_code == 400 and KEY not in reply.text
    assert compute.get_service("Quac") == profile
    vault.backend.delete_password.side_effect = lambda service, name: vault.values.pop(
        (service, name)
    )
    assert client.delete("/api/compute/Quac", headers=AUTH).status_code == 200
    assert not vault.values
    with pytest.raises(ConfigError, match="Missing saved key"):
        compute_ibm.check_ibm(profile.account, CRN)
    assert KEY not in caplog.text


def test_desktop_only_same_origin_gate(client, monkeypatch):
    discover = Mock(return_value=[])
    monkeypatch.setattr(ibm_connect, "discover", discover)
    browser = create_app(token="session").test_client()
    for c, h, code in [
        (client, {}, 401),
        (browser, HEADERS, 400),
        (client, AUTH, 400),
        (client, {**AUTH, "Origin": "https://invalid.example"}, 400),
    ]:
        assert post(c, DISCOVER, {"key": KEY}, h).status_code == code
    assert client.post(DISCOVER, headers=HEADERS, json={"key": KEY}).status_code == 400
    assert (
        client.post(
            DISCOVER,
            base_url=ORIGIN,
            headers=HEADERS,
            json={"key": KEY},
            environ_overrides={"REMOTE_ADDR": "192.0.2.1"},
        ).status_code
        == 400
    )
    for data, kind in [
        (b"{}", "text/plain"),
        (b"", "application/json"),
        (b"a" * 16385, "application/json"),
        (b'{"key":"a","key":"b"}', "application/json"),
    ]:
        assert (
            client.post(
                DISCOVER, base_url=ORIGIN, headers=HEADERS, data=data, content_type=kind
            ).status_code
            == 400
        )
    for body in (
        {},
        {"key": KEY, "other": KEY},
        {"key": None},
        {"key": KEY, "instance": CRN, "name": 1},
        {**RECORD, "instance": None},
        {**RECORD, "name": KEY},
    ):
        result = post(client, CONNECT, body)
        assert result.status_code == 400 and KEY not in result.text
    discover.assert_not_called()
    discover.side_effect = RuntimeError(KEY)
    reply = post(client, DISCOVER, {"key": KEY})
    assert reply.status_code == 400 and KEY not in reply.text


def test_verification_and_storage_failures_do_not_link_profiles(client, vault, monkeypatch):
    verify = Mock(side_effect=ConfigError("Pick an instance"))
    monkeypatch.setattr(ibm_connect, "verify", verify)
    assert post(client, CONNECT, RECORD).status_code == 400
    assert not vault.values and not compute.inventory()["services"]
    verify.side_effect = None
    verify.return_value = []
    monkeypatch.setattr(compute, "_update", Mock(side_effect=ConfigError("Cannot write")))
    assert post(client, CONNECT, RECORD).status_code == 400
    assert not vault.values and not compute.inventory()["services"]


def test_ssh_suggestions_never_evaluate_includes_or_commands(client, tmp_path, monkeypatch):
    monkeypatch.setenv("HOME", str(tmp_path))
    monkeypatch.setenv("USERPROFILE", str(tmp_path))
    assert remote.aliases() == []
    folder = tmp_path / ".ssh"
    folder.mkdir()
    (folder / "config").write_text(
        "# Host not-read\nHost *=foo !ignored bad/name\nHost lab-box lab2 lab-box # comment\n"
        "  User student\nMatch exec bad\nInclude elsewhere\nHost=other\n",
        encoding="utf-8",
    )
    path = "/api/compute/ssh-aliases"
    assert client.get(path, headers=AUTH).get_json() == {"aliases": ["lab-box", "lab2", "other"]}
    web = create_app(token="session").test_client()
    assert web.get(path, headers=AUTH).get_json() == {"aliases": []}


def test_explicit_ssh_probe_only_uses_a_saved_alias(client, monkeypatch, tmp_path):
    run = Mock(
        return_value=subprocess.CompletedProcess([], 0, stdout=f"posix {__version__}\n".encode())
    )
    monkeypatch.setattr(remote.shutil, "which", lambda _: str(tmp_path / "ssh"))
    monkeypatch.setattr(subprocess, "run", run)
    monkeypatch.setenv("PRIVATE_API_KEY", KEY)
    path = "/api/compute/ssh-check"
    assert post(client, path, {"host": "other"}).status_code == 400
    assert post(client, path, {"name": "missing"}).status_code == 400
    compute.add({"name": "desk", "host": "lab", "kind": "ssh", "max_cores": 2})
    assert not run.called
    reply = post(client, path, {"name": "desk"})
    assert reply.get_json() == {"name": "desk", "version": __version__}
    command = run.call_args.args[0]
    assert command[-2] == "lab" and "remote_worker" in command[-1]
    assert "-oStrictHostKeyChecking=yes" in command and "-oBatchMode=yes" in command
    assert KEY not in str(run.call_args)
    for code in (0, 1, 255):
        run.return_value = subprocess.CompletedProcess([], code, stdout=KEY.encode())
        response = post(client, path, {"name": "desk"})
        assert response.status_code == 400 and KEY not in response.text
    run.side_effect = subprocess.TimeoutExpired(KEY, 1)
    assert "timed out" in post(client, path, {"name": "desk"}).text


def test_key_is_not_reactive_and_replies_cannot_reuse_a_stale_selection():
    from test_gui_assets import _run_component_in_node

    result = json.loads(
        _run_component_in_node("""
      (async () => {
        const b=builder(), input={value:"TEST-PRIVATE-TEXT"}, requests=[];
        Object.assign(b,{page:"compute",desktopMode:true,$refs:{ibmKey:input}});
        b.connection.name="Quac";
        const crn="crn:example";
        global.fetch=async(url, options)=>{
          const body=JSON.parse(options.body);
          requests.push([url,body.key==="TEST-PRIVATE-TEXT",body.instance,options.redirect,options.cache]);
          return {ok:true,json:async()=>url.endsWith("instances")
             ?{instances:[{crn,name:"lab",region:"eu-de"}]}
             :{name:"Quac",backends:["device"]}};
        };
        b.refreshCompute=async()=>true;
        await Promise.all([b.saveConnection(),b.saveConnection()]);
        const chosen=b.ibm.selected;
        await b.saveConnection();
        const linked=b.ibm.linked, emptied=input.value;
        const serialized=JSON.stringify([b.ibm,b.compute,b.connection,
          localStorage._d,sessionStorage._d]);
        b.resetIBM(); input.value="stale";
        let finish;
        b.privateRequest=()=>new Promise(resolve=>finish=resolve);
        const pending=b.saveConnection();
        b.resetIBM();finish({instances:[{crn}]});await pending;
        console.log(JSON.stringify({requests,chosen,linked,emptied,stale:b.ibm.selected,serialized}));
      })()
    """)
    )
    assert result["requests"] == [
        [DISCOVER, True, None, "error", "no-store"],
        [CONNECT, True, "crn:example", "error", "no-store"],
    ]
    assert result["chosen"] == "crn:example" and result["linked"] == "Quac"
    assert result["emptied"] == result["stale"] == ""
    assert "TEST-PRIVATE-TEXT" not in result["serialized"]


def test_ssh_readiness_and_cloud_jump_are_explicit():
    from test_gui_assets import _run_component_in_node

    result = json.loads(
        _run_component_in_node("""
      (async()=>{
        const b=builder(),calls=[];
        b.showPage=async page=>{b.page=page};
        b.desktopMode=true;
        b.api=async(method,url,body)=>{
          calls.push([method,url,body]);
          return url.endsWith('aliases') ? {aliases:['lab-box']} : {name:'desk',version:'2'};
        };
        await b.openSshSetup();
        const aliases=b.sshSetup.aliases;
        await b.testSSH({name:'desk',host:'lab-box'});
        const name=b.ssh.name;
        b.connection.kind='elastic';await b.connectionChanged();
        console.log(JSON.stringify([calls, aliases, name, b.page]));
      })()
    """)
    )
    assert result == [
        [
            ["GET", "/api/compute/ssh-aliases", None],
            ["POST", "/api/compute/ssh-check", {"name": "desk"}],
        ],
        ["lab-box"],
        "desk",
        "cloud",
    ]
