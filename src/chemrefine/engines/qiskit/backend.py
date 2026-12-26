"""Provider discovery for the Qiskit engine and its molecular calculations."""

from __future__ import annotations

from collections.abc import Mapping
from typing import Any

from chemrefine.engines.api import BackendRequirement
from chemrefine.engines.qiskit.profiles import BACKEND_PROFILES


class QiskitBackend:
    """Expose all installable providers and resolve molecular worker requirements."""

    def backend_requirement(self, options: Mapping[str, Any] | None) -> BackendRequirement:
        """Select one worker environment containing every consumed optional component."""
        from chemrefine.engines.qiskit.options import QiskitOptions
        from chemrefine.engines.qiskit.registry import REGISTRIES, consumed_component_categories
        from chemrefine.engines.qiskit.workflow import validate_options

        resolved = QiskitOptions.from_raw(options)
        validate_options(resolved)
        categories = consumed_component_categories(resolved)
        selections = resolved.component_selections()
        requirements = [
            requirement
            for category in categories
            if (
                requirement := REGISTRIES[category]
                .spec(selections[category].name)
                .backend_requirement
            )
            is not None
        ]
        return BACKEND_PROFILES.resolve(requirements)

    @staticmethod
    def backend_probes() -> dict[str, tuple[str, ...]]:
        """Provide the desktop with provider-owned import checks."""
        return BACKEND_PROFILES.probes()

    def backend_extras(self) -> frozenset[str]:
        """Return core Qiskit plus provider extras declared by all component registries."""
        from chemrefine.engines.qiskit.experiment import EXPERIMENTS
        from chemrefine.engines.qiskit.registry import REGISTRIES

        extras = set(BACKEND_PROFILES.names())
        extras.update(
            requirement.extra
            for registry in (*REGISTRIES.values(), EXPERIMENTS)
            for name in registry.names()
            if (requirement := registry.spec(name).backend_requirement) is not None
        )
        return frozenset(extras)
