"""Read-only cloud connections for native desktop sessions.

Region lookup is deliberately separate from billing. SkyPilot 0.15 can
copy launch credentials to workers, so the desktop catalog key never
enters its configuration, environment or command line.
"""

from __future__ import annotations

import http.client
import re
import ssl
from contextlib import closing
from importlib import import_module
from typing import Any

from chemrefine import cloud_provider, platforms
from chemrefine.compute import decode_object
from chemrefine.errors import ConfigError

_CATALOGS = {
    "do": ("api.digitalocean.com", "/v2/regions?per_page=200", "dop_v1_", "regions:read"),
    "runpod": ("api.runpod.io", "/v2/catalog/datacenters", "rpa_", "catalog:read"),
}
_MAX_BYTES = 1024**2
_INVALID = "Choose a provider and a supported connection action."
_UNEXPECTED = "The provider returned an unexpected region list. Retry later."


def _catalog(provider: str, key: str) -> dict[str, Any]:
    """Use only fixed HTTPS endpoints, never a redirect or provider-supplied URL."""
    host, path, prefix, scope = _CATALOGS[provider]
    if not isinstance(key, str) or not re.fullmatch(prefix + r"[A-Za-z0-9._~-]{12,1024}", key):
        raise ConfigError(f"Use a current {prefix}… key from this provider, without spaces.")
    try:
        tls = ssl.SSLContext(ssl.PROTOCOL_TLS_CLIENT)
        tls.load_verify_locations(cafile=import_module("certifi").where())
        with closing(http.client.HTTPSConnection(host, timeout=15, context=tls)) as client:
            client.set_debuglevel(0)
            client.request(
                "GET",
                path,
                headers={"Accept": "application/json", "Authorization": f"Bearer {key}"},
            )
            with closing(client.getresponse()) as reply:
                status = reply.status
                if status == 200:
                    content = reply.read(_MAX_BYTES + 1)
                    if len(content) > _MAX_BYTES:
                        raise ValueError
                    return decode_object(content)
    except (OSError, ImportError, http.client.HTTPException):
        message = "Cannot reach the provider over verified HTTPS. Check your connection."
    except (ValueError, ConfigError):
        message = _UNEXPECTED
    else:
        if status in (401, 403):
            message = f"Access denied. Check the API key and its {scope} permission."
        elif status == 429:
            message = "Provider request limit reached. Wait a moment and retry."
        else:
            message = "Could not check cloud access. Check provider status or retry later."
    # Never surface upstream responses, bearer headers or transport exception details.
    raise ConfigError(message)


def _regions(provider: str, data: dict[str, Any]) -> list[str]:
    """Extract launch-region identifiers without returning raw provider data."""
    rows = data.get("regions" if provider == "do" else "dataCenters")
    if not isinstance(rows, list):
        raise ConfigError(_UNEXPECTED)
    regions = set()
    for row in rows:
        if not isinstance(row, dict):
            raise ConfigError(_UNEXPECTED)
        if provider == "do":
            slug = row.get("slug")
            if not isinstance(slug, str) or not re.fullmatch("[a-z]{2,12}[0-9]{1,3}", slug):
                raise ConfigError(_UNEXPECTED)
            if row.get("available") is True:
                regions.add(slug)
        else:
            # SkyPilot's RunPod regions are country codes. Data centers are
            # availability zones such as US-KS-1, CA-MTL-2 and EUR-NO-1.
            zone = row.get("id")
            if not isinstance(zone, str):
                raise ConfigError(_UNEXPECTED)
            match = re.fullmatch(r"(US|CA|EU|EUR|OC|AP|SEA)-([A-Z]{2,3})-[0-9]+", zone)
            if match:
                area, location = match.groups()
                country = area if area in ("US", "CA") else location
                if len(country) == 2:
                    regions.add(country)
    if not regions:
        raise ConfigError(
            "No compatible locations returned. Check provider access and availability."
        )
    return sorted(regions)


def handle(body: dict[str, Any]) -> dict[str, Any]:
    """Check the selected connection without launching, granting or transferring resources."""
    provider, action = body.get("provider"), body.get("action")
    required = {"action", "provider"}
    if action == "catalog":
        required.update(("key", "remember"))
    if body.keys() != required or not isinstance(provider, str):
        raise ConfigError(_INVALID)
    if action == "host":
        platforms.require_posix("Launch host checks")
        cloud_provider.check_provider(provider)
        return {"ok": True}
    if provider not in _CATALOGS:
        raise ConfigError(_INVALID)
    from chemrefine import credential_store

    if action == "forget":
        credential_store.delete(provider, "catalog")
        return {"ok": True}
    if action == "saved":
        key = credential_store.get(provider, "catalog")
        if not key:
            raise ConfigError("No saved catalog key for this provider. Paste a key first.")
    elif action == "catalog" and type(body["remember"]) is bool:
        key = body["key"]
    else:
        raise ConfigError(_INVALID)
    regions = _regions(provider, _catalog(provider, key))
    result = {"ok": True, "regions": regions, "saved": action == "saved"}
    if body.get("remember"):
        try:
            credential_store.save(provider, "catalog", key)
        except ConfigError:
            # Discovery remains useful on a machine without an unlocked keychain.
            result["saved"] = False
        else:
            result["saved"] = True
    return result
