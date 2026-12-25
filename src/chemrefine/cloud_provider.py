"""Bounded SkyPilot CLI checks for saved elastic compute profiles.

These commands run only on explicit request. SkyPilot resolves its own provider
credentials and may start its API server and cache the check. Neither command
provisions a cluster. Provider logs and errors stay outside ChemRefine reports.
"""

from __future__ import annotations

import os
import re
import shutil
import subprocess
from pathlib import Path

from chemrefine.compute import CloudProfile, decode_object
from chemrefine.errors import ConfigError

_PROVIDER_NAMES = {
    "aws": "AWS",
    "gcp": "GCP",
    "azure": "Azure",
    "do": "DO",
    "runpod": "RunPod",
    "oci": "OCI",
}
# Preserve the configured API endpoint and selectors for the selected provider.
# Raw API keys, unrelated provider variables and workflow settings are excluded.
_COMMON_ENV = (
    "HOME",
    "PATH",
    "USER",
    "LOGNAME",
    "LANG",
    "LC_ALL",
    "TMPDIR",
    "XDG_CONFIG_HOME",
    "SSL_CERT_FILE",
    "REQUESTS_CA_BUNDLE",
    "SKYPILOT_CONFIG",
    "SKYPILOT_API_SERVER_ENDPOINT",
    "SKYPILOT_API_SERVER_LOCAL_PORT",
    "SKYPILOT_DISABLE_LOCAL_API_SERVER",
)
_PROVIDER_ENV = {
    "aws": ("AWS_PROFILE", "AWS_DEFAULT_PROFILE", "AWS_CONFIG_FILE", "AWS_SHARED_CREDENTIALS_FILE"),
    "gcp": ("CLOUDSDK_CONFIG", "CLOUDSDK_CORE_PROJECT", "GOOGLE_APPLICATION_CREDENTIALS"),
    "azure": ("AZURE_CONFIG_DIR",),
    "oci": ("OCI_CLI_CONFIG_FILE", "OCI_CLI_PROFILE"),
}


def sky_environment(provider: str) -> dict[str, str]:
    """Allow only ordinary process settings and provider-specific configuration references."""
    allowed = (*_COMMON_ENV, *_PROVIDER_ENV.get(provider, ()))
    settings = {k: os.environ[k] for k in allowed if k in os.environ}
    return {**settings, "NO_COLOR": "1", "SKYPILOT_DISABLE_USAGE_COLLECTION": "1"}


def _probe(command: list[str], *, provider: str, timeout: int, failure: str) -> bytes:
    """Run a non-interactive CLI probe without relaying command output or provider errors."""
    try:
        result = subprocess.run(  # noqa: S603 - fixed arguments and an allowlisted cloud
            command,
            env=sky_environment(provider),
            stdin=subprocess.DEVNULL,
            stdout=subprocess.PIPE,
            stderr=subprocess.DEVNULL,
            timeout=timeout,
            check=False,
        )
    except subprocess.TimeoutExpired:
        raise ConfigError(f"SkyPilot check timed out after {timeout} seconds.") from None
    except OSError:
        raise ConfigError(failure) from None
    if result.returncode != 0:
        raise ConfigError(failure)
    return result.stdout


def sky_executable() -> str:
    """Resolve an installed SkyPilot 0.15 CLI without importing its optional dependencies."""
    failure = "Install SkyPilot 0.15.x with the selected cloud extra and put sky on PATH."
    path = shutil.which("sky")
    if not path or not Path(path).is_absolute():
        raise ConfigError(failure)
    output = _probe([path, "--version"], provider="", timeout=20, failure=failure)
    if not re.fullmatch(rb"skypilot, version 0\.15\.[0-9]+", output.strip()):
        raise ConfigError(failure)
    return path


def check_cloud(profile: CloudProfile) -> None:
    """Require the named provider's compute capability in the default SkyPilot workspace."""
    check_provider(profile.provider)


def check_provider(provider: str) -> None:
    """Test an existing launch-host identity before or after saving a resource profile."""
    if provider not in _PROVIDER_NAMES:
        raise ConfigError("Select a supported cloud provider.")
    failure = (
        f"Could not verify {provider} compute access. Check your provider credentials and "
        f"run sky check {provider} --workspace default in a private terminal."
    )
    output = _probe(
        [sky_executable(), "check", provider, "--workspace", "default", "-o", "json"],
        provider=provider,
        timeout=60,
        failure=failure,
    )
    # A successful exit also covers unavailable clouds and storage-only credentials.
    try:
        results = decode_object(output)
    except ConfigError:
        raise ConfigError(failure) from None
    workspace = results.get("default")
    if not isinstance(workspace, dict):
        raise ConfigError(failure)
    capabilities = workspace.get(_PROVIDER_NAMES[provider])
    if not isinstance(capabilities, list) or "compute" not in capabilities:
        raise ConfigError(failure)
