"""Cloud account verification with simulated provider, launcher and credential store."""

from __future__ import annotations

import http.client
import json
import ssl
from types import SimpleNamespace
from unittest.mock import Mock

import pytest
from test_gui_assets import _run_component_in_node

from chemrefine import cloud_connect, cloud_provider, credential_store, runtime
from chemrefine.errors import ConfigError
from chemrefine.gui.app import create_app

_DO = "dop_v1_example-token-not-real"
_RP = "rpa_example-token-not-real"
_REQUEST = {"provider": "do", "action": "catalog", "remember": False, "key": _DO}
_REGIONS = {
    "regions": [
        {"slug": "nyc3", "available": True},
        {"slug": "ams1", "available": False},
        {"slug": "fra1", "available": True},
    ]
}


@pytest.fixture
def provider(monkeypatch):
    client = Mock()
    socket = Mock(return_value=client)
    monkeypatch.setattr(cloud_connect.http.client, "HTTPSConnection", socket)
    # GUI-only CI environments do not require the desktop's optional root bundle.
    monkeypatch.setattr(cloud_connect, "import_module", lambda name: Mock(where=lambda: "ca.pem"))
    monkeypatch.setattr(ssl.SSLContext, "load_verify_locations", Mock())
    reply = client.getresponse.return_value
    reply.read.return_value = json.dumps(_REGIONS).encode()
    reply.status = 200
    access = Mock()
    for method in ("get", "save", "delete"):
        monkeypatch.setattr(credential_store, method, getattr(access, method))
    return SimpleNamespace(client=client, socket=socket, reply=reply, store=access)


def test_check_only_sends_approved_bearer_and_projects_regions(provider):
    result = cloud_connect.handle(_REQUEST)
    assert result == {"ok": True, "regions": ["fra1", "nyc3"], "saved": False}
    call = provider.socket.call_args
    assert call.args == ("api.digitalocean.com",)
    assert call.kwargs["timeout"] == 15
    assert call.kwargs["context"].check_hostname
    assert call.kwargs["context"].verify_mode == ssl.CERT_REQUIRED
    provider.client.set_debuglevel.assert_called_once_with(0)
    provider.client.request.assert_called_once_with(
        "GET",
        "/v2/regions?per_page=200",
        headers={"Accept": "application/json", "Authorization": f"Bearer {_DO}"},
    )
    provider.reply.read.assert_called_once_with(cloud_connect._MAX_BYTES + 1)
    provider.reply.close.assert_called_once()
    provider.client.close.assert_called_once()
    assert provider.store.mock_calls == []


def test_runpod_discovery_uses_countries_without_forwarding_returned_names(provider):
    data = {
        "dataCenters": [
            {"id": x, "name": _RP}
            for x in (
                "US-GA-1",
                "US-KS-2",
                "EU-FR-1",
                "EU-XXY-2",
                "CA-MTL-2",
                "EUR-NO-1",
                "OC-AU-1",
                "invalid",
            )
        ]
    }
    provider.reply.read.return_value = json.dumps(data).encode()
    result = cloud_connect.handle({**_REQUEST, "provider": "runpod", "key": _RP, "remember": True})
    assert result == {"ok": True, "regions": ["AU", "CA", "FR", "NO", "US"], "saved": True}
    assert provider.socket.call_args.args == ("api.runpod.io",)
    assert provider.client.request.call_args.args == ("GET", "/v2/catalog/datacenters")
    provider.store.save.assert_called_once_with("runpod", "catalog", _RP)


def test_no_persistence_without_successful_consent(provider):
    provider.store.save.side_effect = ConfigError("private-backend-error")
    assert cloud_connect.handle({**_REQUEST, "remember": True}) == {
        "ok": True,
        "regions": ["fra1", "nyc3"],
        "saved": False,
    }
    provider.store.get.return_value = _DO
    result = cloud_connect.handle({"provider": "do", "action": "saved"})
    provider.store.get.assert_called_once_with("do", "catalog")
    assert result["saved"] and result["regions"] == ["fra1", "nyc3"]
    assert cloud_connect.handle({"provider": "do", "action": "forget"}) == {"ok": True}
    provider.store.delete.assert_called_once_with("do", "catalog")
    provider.store.get.return_value = None
    with pytest.raises(ConfigError, match="No saved"):
        cloud_connect.handle({"provider": "do", "action": "saved"})
    assert provider.client.request.call_count == 2
    assert provider.store.save.call_count == 1


@pytest.mark.parametrize(
    "body",
    [
        {},
        {"provider": [], "action": "forget"},
        {**_REQUEST, "remember": 1},
        {**_REQUEST, "provider": "aws"},
        {**_REQUEST, "provider": "runpod"},
        {**_REQUEST, "key": 42},
        {**_REQUEST, "key": _DO + "\r\nInjected: bad"},
        {**_REQUEST, "action": "saved"},
        {**_REQUEST, "url": "https://example.org"},
        {"provider": "do", "action": "unknown"},
        {"provider": "rouge", "action": "host"},
        {"provider": "do", "action": "host", "key": _DO},
    ],
)
def test_reject_malformed_requests_and_wrong_provider_before_network(provider, body):
    with pytest.raises(ConfigError) as error:
        cloud_connect.handle(body)
    assert _DO not in str(error.value)
    provider.socket.assert_not_called()
    assert provider.store.mock_calls == []


@pytest.mark.parametrize(
    "data",
    [
        b"invalid",
        b" " * (cloud_connect._MAX_BYTES + 1),
        b'{"regions":[],"regions":[]}',
        b'{"regions":{}}',
        b'{"regions":[null]}',
        b'{"regions":[{"slug":"url?bad"}]}',
        b'{"regions":[{"slug":"nyc1","available":"true"}]}',
    ],
)
def test_malformed_provider_data_is_never_saved(data, provider):
    provider.reply.read.return_value = data
    with pytest.raises(ConfigError, match=r"unexpected|compatible locations"):
        cloud_connect.handle({**_REQUEST, "remember": True})
    provider.store.save.assert_not_called()


@pytest.mark.parametrize("data", [b'{"dataCenters": [{"id": 123}]}', b'{"dataCenters":[]}'])
def test_bad_data_center(provider, data):
    provider.reply.read.return_value = data
    with pytest.raises(ConfigError, match=r"unexpected|compatible locations"):
        cloud_connect.handle({**_REQUEST, "provider": "runpod", "key": _RP})


@pytest.mark.parametrize(
    ("status", "message"),
    [(302, "provider status"), (401, "regions:read"), (403, "regions:read"), (429, "limit")],
)
def test_reject_redirects_and_redact_diagnostics(provider, status, message):
    provider.reply.status = status
    provider.reply.read.return_value = _DO.encode()
    with pytest.raises(ConfigError, match=message) as error:
        cloud_connect.handle({**_REQUEST, "remember": True})
    assert _DO not in str(error.value)
    provider.reply.read.assert_not_called()
    provider.socket.assert_called_once()
    provider.store.save.assert_not_called()


@pytest.mark.parametrize("kind", [http.client.HTTPException, TimeoutError, ImportError])
def test_report_no_raw_exception(provider, kind, capsys, caplog):
    provider.client.request.side_effect = kind(_DO)
    with pytest.raises(ConfigError, match="verified HTTPS") as error:
        cloud_connect.handle(_REQUEST)
    assert error.value.__context__ is None
    assert _DO not in str(error.value) + caplog.text
    assert capsys.readouterr() == ("", "")
    provider.client.close.assert_called_once()


@pytest.mark.parametrize("name", ["aws", "gcp", "azure", "oci", "do", "runpod"])
def test_launch_host_precheck_reuses_supported_credential_path(provider, monkeypatch, name):
    monkeypatch.setattr(runtime, "windows", lambda: False)
    check = Mock()
    monkeypatch.setattr(cloud_provider, "check_provider", check)
    assert cloud_connect.handle({"action": "host", "provider": name}) == {"ok": True}
    check.assert_called_once_with(name)
    assert provider.store.mock_calls == []
    provider.socket.assert_not_called()


def test_local_desktop_access_checked_before_cloud_lookup(provider):
    app = create_app(token="session", desktop=True)
    browser = app.test_client()
    origin = "http://127.0.0.1:31319"
    route = "/api/compute/cloud-connect"
    headers = {"Origin": origin, "X-ChemRefine-Token": "session"}
    assert browser.post(route, base_url=origin, json=_REQUEST).status_code == 401
    assert (
        browser.post(
            route,
            base_url=origin,
            json=_REQUEST,
            headers={**headers, "Origin": "http://example.org"},
        ).status_code
        == 400
    )
    provider.client.request.assert_not_called()
    result = browser.post(route, base_url=origin, json=_REQUEST, headers=headers)
    assert result.status_code == 200 and result.cache_control.no_store
    assert result.get_json()["regions"] == ["fra1", "nyc3"]
    assert _DO not in result.text


def test_credentials_leave_the_input_without_becoming_workflow_state():
    output = _run_component_in_node("""
    (async()=>{
      const b=builder(), calls=[], field={value:"PRIVATE"};
      b.$refs={cloudKey:field};
      b.page="cloud";
      b.elastic.provider="do";
      b.privateRequest=async (route,body)=>{
        calls.push([route,body.provider,body.action,!!body.key,body.remember]);
        return {ok:true,regions:["nyc1","nyc2"],saved:false};
      };
      await b.checkCloudAccount("catalog");
      b.desktopMode=true;
      b.cloudSetup.remember=true;
      b.cloudLimits();
      const blocked=b.cloudSetup.limits;
      await b.checkCloudAccount("catalog");
      const first={...b.cloudSetup};
      const cleared=field.value;
      const visible=JSON.stringify([b,sessionStorage,localStorage]).includes("PRIVATE");
      b.elastic.region="nyc1"; b.cloudLimits();
      const chosen=b.cloudSetup.limits;
      b.cloudSetup.limits=false;
      await b.checkCloudAccount("host");
      field.value="PRIVATE"; b.elastic.provider="runpod"; b.switchProvider();
      await b.checkCloudAccount("catalog");
      window.confirm=()=>false;
      await b.checkCloudAccount("forget");
      window.confirm=()=>true;
      await b.checkCloudAccount("forget");
      console.log(JSON.stringify({calls,blocked,first,cleared,visible,chosen,state:b.cloudSetup,value:field.value}));
    })()
    """)
    result = json.loads(output)
    assert not result["visible"] and not result["blocked"] and result["chosen"]
    assert not result["cleared"] and not result["value"]
    assert (
        result["first"]["regions"] == ["nyc1", "nyc2"]
        and "Could not save" in result["first"]["message"]
    )
    assert not result["state"]["regions"] and not result["state"]["remember"]
    assert result["calls"] == [
        ["cloud-connect", "do", "catalog", True, True],
        ["cloud-connect", "do", "host", False, None],
        ["cloud-connect", "runpod", "forget", False, None],
    ]


def test_new_provider_discards_an_old_reply_and_uses_only_the_saved_reference():
    output = _run_component_in_node("""
    (async()=>{
      const b=builder(), calls=[];
      b.page="cloud";b.desktopMode=true;b.elastic.provider="do";
      b.privateRequest=async (_,body)=>{
         calls.push(body);
         b.elastic.provider="aws"; b.switchProvider();
         return {ok:true, regions:["nyc1"], saved:true};
      };
      await b.checkCloudAccount("saved");
      await b.checkCloudAccount("catalog");
      b.capabilities={cloud:false}; await b.checkCloudAccount("host");
      console.log(JSON.stringify([b.cloudSetup,calls]));
    })()
    """)
    setup, calls = json.loads(output)
    assert not setup["regions"] and not setup["busy"]
    assert calls == [{"provider": "do", "action": "saved"}]


def test_host_access_uses_only_installed_skypilot_and_never_starts_work(provider, monkeypatch):
    """An unconfigured host can still discover regions and create local profiles."""
    monkeypatch.setattr(runtime, "windows", lambda: True)
    with pytest.raises(ConfigError, match="WSL"):
        cloud_connect.handle({"provider": "aws", "action": "host"})
    assert cloud_connect.handle(_REQUEST)["regions"] == ["fra1", "nyc3"]
    monkeypatch.setattr(runtime, "windows", lambda: False)
    monkeypatch.setattr(cloud_provider.shutil, "which", lambda _: None)
    with pytest.raises(ConfigError, match=r"Install SkyPilot 0\.15\.x"):
        cloud_connect.handle({"provider": "aws", "action": "host"})
    assert cloud_connect.handle(_REQUEST)["regions"] == ["fra1", "nyc3"]


def test_missing_launch_tool_allows_manual_profile_and_unchanged_budget_checks():
    output = _run_component_in_node("""
      (async()=>{
        const b=builder(), calls=[];
        b.page="cloud"; b.desktopMode=true;
        b.privateRequest=async(route,body)=>{
          calls.push([route,body]); b.flash="Install SkyPilot"; return null;
        };
        await b.checkCloudAccount("host");
        const msg=b.cloudSetup.hostMessage;
        Object.assign(b.elastic,{name:"lab",region:"us-east-1",hourly_usd:"3",budget_usd:"12"});
        b.cloudLimits();
        b.updateInventory=async(method,route,body)=>{calls.push([method,route,body]);return true;};
        await b.saveCloud();
        console.log(JSON.stringify([msg,calls,b.cloudSetup,b.cloud]));
      })()
    """)
    msg, calls, setup, cloud = json.loads(output)
    assert msg == "Install SkyPilot" and not setup["hostOK"]
    check, save = calls
    assert check == ["cloud-connect", {"provider": "aws", "action": "host"}]
    assert save[:2] == ["POST", "/api/compute"]
    assert save[2]["budget_usd"] == 12 and save[2]["hourly_usd"] == 3 and "key" not in save[2]
    assert cloud["name"] == "lab" and cloud["plan"] is None and not cloud["confirmed"]
