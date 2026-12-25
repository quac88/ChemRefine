"""Data-only scientific evaluations with content-bound evidence and deterministic replay."""

from __future__ import annotations

from typing import Any

from chemrefine import role_geometry, role_observations
from chemrefine.catalog_models import canonical
from chemrefine.errors import ConfigError
from chemrefine.role_numbers import portable_digest as digest

Row = dict[str, Any]
_GEOMETRY = {f"T{i}" for i in range(49, 62)}


def examples() -> dict[str, Row]:
    """Provide editable, demonstrative inputs. Examples become evidence only on request."""
    return {**role_geometry.examples(), **role_observations.examples()}


def evaluate(role: str, inputs: Row, settings: Row) -> Row:
    """Create an immutable-by-content result without starting a provider or reading a file."""
    if not isinstance(role, str) or not isinstance(inputs, dict) or not isinstance(settings, dict):
        raise ConfigError("Choose one role and JSON objects for inputs and settings.")
    try:
        if len(canonical([inputs, settings])) > 1048576:
            raise ConfigError("Keep a single local evidence calculation under 1 MiB.")
        if role in _GEOMETRY:
            if not isinstance(inputs.get("D13"), dict) or not inputs["D13"]:
                raise ConfigError("Include D13 with the applicable effective settings.")
            outputs = role_geometry.evaluate(role, inputs, settings)
        else:
            outputs = role_observations.evaluate(role, inputs, settings)
        result = {"role": role, "inputs": inputs, "settings": settings, "outputs": outputs}
        return {**result, "revision": digest(result)}
    except (
        KeyError,
        TypeError,
        ValueError,
        IndexError,
        ArithmeticError,
        AttributeError,
        RecursionError,
    ):
        raise ConfigError(
            "Check required records, units, atom identities and settings for this role."
        ) from None


def validate_evidence(role: str, evidence: Row) -> None:
    """Replay the local calculation, including source order, context, values and units."""
    actual = evaluate(role, evidence.get("inputs", {}), evidence.get("settings", {}))
    if digest(actual) != digest(evidence):
        raise ConfigError("Evidence changed. Re-evaluate the exact inputs and settings.")
