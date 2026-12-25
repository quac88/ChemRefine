"""Include only catalog inputs in wheels, even after running examples in the checkout."""

import re
import tomllib
from pathlib import Path
from typing import Any

from hatchling.builders.hooks.plugin.interface import BuildHookInterface


class WorkflowAssets(BuildHookInterface):  # type: ignore[type-arg]
    """Package templates as data so Python will not compile unrendered placeholders."""

    def initialize(self, version: str, build_data: dict[str, Any]) -> None:
        """Map each declared source file to a private data path in the wheel."""
        root = Path(self.root)
        catalog = root / "src/chemrefine/data/workflows.toml"
        for row in tomllib.loads(catalog.read_text(encoding="utf-8"))["workflow"]:
            for filename in row["files"]:
                parts = [*row["folder"].split("/"), *filename.split("/")]
                if not all(re.fullmatch(r"[A-Za-z0-9][A-Za-z0-9_.-]*", part) for part in parts):
                    raise ValueError("Invalid catalog asset path")
                asset = Path(*parts)
                source = root / "examples" / asset
                if not source.is_file() or source.resolve() != root.resolve() / "examples" / asset:
                    raise ValueError("Catalog asset outside examples")
                build_data["force_include"][str(source)] = f"chemrefine/data/examples/{asset}.txt"
