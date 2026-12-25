"""JSON number semantics shared by desktop and Python scientific evidence."""

from __future__ import annotations

import json


def _number(text: str) -> int | float:
    """Account for JSON.stringify serializing 1.0 as 1, including negative zero."""
    value = float(text)
    return int(value) if value.is_integer() else value


def portable_digest(value: object) -> str:
    """Preserve distinctions between booleans and numbers across JSON and YAML round trips."""
    from chemrefine.catalog_models import canonical, digest

    return digest(json.loads(canonical(value), parse_float=_number))
