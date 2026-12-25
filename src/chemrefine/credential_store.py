"""Private connection credentials using only the appropriate OS vault backend."""

from __future__ import annotations

import sys
from contextlib import suppress
from importlib import import_module
from typing import Literal

from chemrefine.errors import ConfigError

_BACKENDS = {
    "win32": ("Windows", "WinVaultKeyring", "Windows Credential Manager"),
    "darwin": ("macOS", "Keyring", "Keychain"),
    "linux": ("SecretService", "Keyring", "your desktop Secret Service keyring"),
}


def _access(
    operation: Literal["get", "save", "delete"], service: str, name: str, secret: str = ""
) -> str | None:
    """Resolve an explicit OS backend and drop native errors before reporting a failure."""
    module, kind, label = _BACKENDS.get(sys.platform, _BACKENDS["linux"])
    target = f"ChemRefine/{service}/{name}"
    with suppress(Exception):
        vault = getattr(import_module("keyring.backends." + module), kind)()
        if operation == "save":
            vault.set_password(target, name, secret)
        else:
            value: str | None = vault.get_password(target, name)
            if operation == "get":
                return value
            if value is not None:
                vault.delete_password(target, name)
        return None
    raise ConfigError(
        f"Cannot access {label}. Unlock it and allow ChemRefine access, then try again. "
        "Use a desktop installation with credential storage available."
    )


def save(service: str, name: str, secret: str) -> None:
    """Keep the provider and account in the target name, including on Windows."""
    _access("save", service, name, secret)


def get(service: str, name: str) -> str | None:
    """Look up one local credential without creating a replacement."""
    return _access("get", service, name)


def delete(service: str, name: str) -> None:
    """Forget only a ChemRefine-managed entry. Missing values are already unlinked."""
    _access("delete", service, name)
