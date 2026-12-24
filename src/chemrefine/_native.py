"""Planner selection for source installs, editable installs and universal wheels.

The isolated candidate builder supplies its own adapter at this private path.
The ordinary distribution never searches for an installed extension or a compiler.
"""

from __future__ import annotations

from typing import TYPE_CHECKING

if TYPE_CHECKING:
    from chemrefine._workflow import Planner


def load() -> Planner | None:
    """Use the Python reference for every ordinary installation."""
    return None
