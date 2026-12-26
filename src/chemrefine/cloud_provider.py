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
from typing import Any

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


def list_workers(provider: str) -> dict[str, str]:
    """Filter the launcher's inventory to exact ChemRefine names in the default workspace."""
    import json

    if provider not in _PROVIDER_NAMES:
        raise ConfigError("Unknown cloud provider.")
    failure = "Unable to verify the SkyPilot workspace. Check the selected cloud environment."
    data = _probe(
        [
            sky_executable(),
            "status",
            "--refresh",
            "-o",
            "json",
            "--no-show-managed-jobs",
            "--no-show-services",
            "--no-show-pools",
        ],
        provider=provider,
        timeout=150,
        failure=failure,
    )
    try:
        rows = json.loads(data)
        if not isinstance(rows, list) or len(rows) > 50000:
            raise ValueError
        workers = {}
        for row in rows:
            name = row["name"]
            if row["workspace"] != "default" or not re.fullmatch("cr-[a-f0-9]{20}-[0-9]{3}", name):
                continue
            identity = row["cluster_hash"]
            if name in workers or not isinstance(identity, str) or not identity.strip():
                raise ValueError
            workers[name] = identity
        return workers
    except (KeyError, TypeError, ValueError, RecursionError):
        raise ConfigError(failure) from None


def aws_notifications() -> dict[str, int]:
    """Count cost alerts for the active AWS CLI profile without disclosing account data."""
    path = shutil.which("aws")
    if not path or not Path(path).is_absolute():
        raise ConfigError("Install the AWS CLI and configure a read-only billing identity.")
    failure = (
        "Cannot inspect AWS budget notifications. Check the active profile and billing permissions."
    )

    def request(*args: str) -> dict[str, Any]:
        """No write or broad resource operations are part of this check."""
        output = _probe(
            [path, *args, "--no-cli-pager", "--output", "json"],
            provider="aws",
            timeout=25,
            failure=failure,
        )
        if len(output) > 4 * 1024**2:
            raise ConfigError(failure)
        return decode_object(output)

    try:
        account = request("sts", "get-caller-identity")["Account"]
        if not re.fullmatch("[0-9]{12}", account):
            raise ValueError
        entries = request("budgets", "describe-budgets", "--account-id", account)["Budgets"]
        if not isinstance(entries, list):
            raise ValueError
        budgets = alerts = 0
        for item in entries:
            if item["BudgetType"] != "COST":
                continue
            name = item["BudgetName"]
            if not isinstance(name, str) or not name.isprintable() or not 1 <= len(name) <= 100:
                raise ValueError
            if budgets >= 10:
                raise ConfigError(
                    "This account has over ten cost budgets. Review them in AWS Billing."
                )
            info = request(
                "budgets",
                "describe-notifications-for-budget",
                "--account-id",
                account,
                "--budget-name=" + name,
            )
            notes = info["Notifications"]
            if not isinstance(notes, list):
                raise ValueError
            budgets += 1
            alerts += len(notes)
        return {"cost_budgets": budgets, "notifications": alerts}
    except (KeyError, ValueError, TypeError):
        raise ConfigError(failure) from None
