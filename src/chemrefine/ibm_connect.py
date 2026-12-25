"""Read-only IBM Quantum discovery for the desktop, independent of the calculation SDK.

The API key is sent only to IBM Cloud IAM. Each operation obtains a fresh
bearer token and discards it at the end of the call. Neither search results
nor user input can choose a host, URL, or authentication scheme.
"""

from __future__ import annotations

import http.client
import json
import re
import ssl
import time
from contextlib import closing
from importlib import import_module
from typing import Any
from urllib.parse import urlencode

from chemrefine.compute import decode_object
from chemrefine.errors import ConfigError

_IAM = "iam.cloud.ibm.com"
_SEARCH = "api.global-search-tagging.cloud.ibm.com"
_REGIONS = {"us-east": "quantum.cloud.ibm.com", "eu-de": "eu-de.quantum.cloud.ibm.com"}
_INSTANCE = re.compile(
    r"crn:v1:bluemix:public:quantum-computing:([a-z0-9-]+):a/[A-Za-z0-9_.-]+:[A-Za-z0-9_.-]+::"
)
_MAX_BYTES = 2 * 1024**2
_MAX_PAGES = 20
_INVALID = "IBM returned an unexpected response. Retry or check IBM Quantum service status."


def _tls() -> ssl.SSLContext:
    """Use the bundled trust roots or the system trust store in an unpackaged install."""
    context = ssl.SSLContext(ssl.PROTOCOL_TLS_CLIENT)
    try:
        certifi = import_module("certifi")
    except ImportError:
        context.load_default_certs()
    else:
        context.load_verify_locations(cafile=certifi.where())
    return context


def _request(
    host: str,
    path: str,
    deadline: float,
    *,
    headers: dict[str, str],
    body: bytes | None = None,
) -> dict[str, Any]:
    """Refuse redirects, oversized responses and HTTP diagnostics containing credentials."""
    try:
        timeout = min(15.0, deadline - time.monotonic())
        if timeout <= 0:
            raise TimeoutError
        with closing(http.client.HTTPSConnection(host, timeout=timeout, context=_tls())) as client:
            client.set_debuglevel(0)
            client.request(
                "GET" if body is None else "POST",
                path,
                body=body,
                headers={"Accept": "application/json", **headers},
            )
            with closing(client.getresponse()) as response:
                status = response.status
                if status == 200:
                    data = response.read(_MAX_BYTES + 1)
                    if len(data) <= _MAX_BYTES:
                        return decode_object(data)
                    raise ValueError
    except TimeoutError:
        error = "IBM connection timed out. Check your network and try again."
    except (OSError, http.client.HTTPException):
        error = "Could not establish a verified HTTPS connection to IBM. Check your network."
    except (ValueError, ConfigError):
        error = _INVALID
    else:
        if status == 429:
            error = "IBM rate limit reached. Wait a moment and retry."
        elif host == _IAM and status in {400, 401, 403}:
            error = "IBM rejected this key. Check your IBM Cloud API key and try again."
        elif status in {401, 403}:
            error = (
                "IBM denied access. Check the API key's permissions for this account or instance."
            )
        else:
            error = "IBM could not complete the request. Check IBM service status and retry."
    # Keep exceptions carrying the raw HTTP response out of the error chain.
    raise ConfigError(error)


def _authorize(key: str, deadline: float) -> str:
    """Exchange a single IBM Cloud API key for a short-lived IAM access token."""
    if not isinstance(key, str) or not re.fullmatch(r"[!-~]{1,4096}", key):
        raise ConfigError("Enter an IBM Cloud API key without spaces.")
    response = _request(
        _IAM,
        "/identity/token",
        deadline,
        headers={"Content-Type": "application/x-www-form-urlencoded"},
        body=urlencode(
            {"grant_type": "urn:ibm:params:oauth:grant-type:apikey", "apikey": key}
        ).encode("ascii"),
    )
    token = response.get("access_token")
    if (
        not isinstance(token, str)
        or token == key
        or not re.fullmatch(r"[A-Za-z0-9.~+/_=-]{1,65536}", token)
    ):
        raise ConfigError(_INVALID)
    return token


def _text(value: object, key: str, token: str) -> str:
    """Only explicitly selected fields may leave the connector. Refuse reflected secrets."""
    if (
        not isinstance(value, str)
        or not value.strip()
        or not value.isprintable()
        or len(value) > 512
        or key in value
        or token in value
    ):
        raise ConfigError(_INVALID)
    return value


def instance_region(instance: object) -> str | None:
    """Return a supported region only for a complete public service-instance CRN."""
    if not isinstance(instance, str) or len(instance) > 512:
        return None
    match = _INSTANCE.fullmatch(instance)
    return match[1] if match and match[1] in _REGIONS else None


def _instances(key: str, token: str, deadline: float) -> dict[str, dict[str, str]]:
    """Search IBM Cloud by service, retaining distinct CRNs even if names collide."""
    query: dict[str, Any] = {
        "query": "service_name:quantum-computing",
        "fields": ["crn", "name", "doc"],
    }
    by_crn: dict[str, dict[str, str]] = {}
    cursors: set[str] = set()
    for _ in range(_MAX_PAGES):
        result = _request(
            _SEARCH,
            "/v3/resources/search?limit=100",
            deadline,
            headers={"Content-Type": "application/json", "Authorization": "Bearer " + token},
            body=json.dumps(query).encode("utf-8"),
        )
        items = result.get("items")
        if not isinstance(items, list) or len(items) > 100:
            raise ConfigError(_INVALID)
        for item in items:
            if not isinstance(item, dict):
                raise ConfigError(_INVALID)
            crn = _text(item.get("crn"), key, token)
            region = instance_region(crn)
            # Runtime 0.50 also excludes unallocated instances. Do not use the
            # cached backend list in extensions to authorize or list devices.
            doc = item.get("doc")
            if region and isinstance(doc, dict) and doc.get("extensions"):
                by_crn[crn] = {
                    "crn": crn,
                    "region": region,
                    "name": _text(item.get("name"), key, token),
                }
        cursor = result.get("search_cursor")
        if cursor is None or cursor == "" or not items:
            return by_crn
        if not isinstance(cursor, str) or len(cursor) > 65536 or cursor in cursors:
            raise ConfigError(_INVALID)
        cursors.add(cursor)
        query = {"search_cursor": cursor}
    raise ConfigError("IBM returned too many instances. Use a key scoped to a smaller account.")


def discover(key: str) -> list[dict[str, str]]:
    """List accessible US and European IBM Quantum instances without recording the key."""
    deadline = time.monotonic() + 45
    instances = _instances(key, _authorize(key, deadline), deadline)
    return sorted(instances.values(), key=lambda row: (row["name"].casefold(), row["crn"]))


def verify(key: str, instance: str) -> list[str]:
    """Revalidate the selected CRN before listing hardware. Never create a session or job."""
    if instance_region(instance) is None:
        raise ConfigError("Select an IBM Quantum instance from the list.")
    deadline = time.monotonic() + 45
    token = _authorize(key, deadline)
    selected = _instances(key, token, deadline).get(instance)
    if selected is None:
        raise ConfigError("This instance is no longer available to this key. Refresh the list.")
    result = _request(
        _REGIONS[selected["region"]],
        "/api/v1/backends",
        deadline,
        headers={
            "Authorization": "Bearer " + token,
            "Service-CRN": instance,
            "IBM-API-Version": "2026-04-15",
        },
    )
    devices = result.get("devices")
    if not isinstance(devices, list):
        raise ConfigError(_INVALID)
    names = set()
    for device in devices:
        if not isinstance(device, dict):
            raise ConfigError(_INVALID)
        if device.get("is_simulator") or device.get("class") == "mock":
            continue
        name = _text(device.get("name"), key, token)
        if not re.fullmatch(r"[A-Za-z0-9_.-]{1,128}", name):
            raise ConfigError(_INVALID)
        names.add(name)
    return sorted(names)
