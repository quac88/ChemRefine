"""Include only catalog inputs in wheels, even after running examples in the checkout."""

import json
import re
import tempfile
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
        # Map identical seeds or templates to the first declared copy. Use
        # bytes as keys so only truly identical files can share a wheel member.
        first: dict[bytes, str] = {}
        aliases: dict[str, str] = {}
        for row in tomllib.loads(catalog.read_text(encoding="utf-8"))["workflow"]:
            for filename in row["files"]:
                parts = [*row["folder"].split("/"), *filename.split("/")]
                if not all(re.fullmatch(r"[A-Za-z0-9][A-Za-z0-9_.-]*", part) for part in parts):
                    raise ValueError("Invalid catalog asset path")
                asset = Path(*parts)
                source = root / "examples" / asset
                if not source.is_file() or source.resolve() != root.resolve() / "examples" / asset:
                    raise ValueError("Catalog asset outside examples")
                key = asset.as_posix()
                original = first.setdefault(source.read_bytes(), key)
                if original != key:
                    aliases[key] = original
                else:
                    build_data["force_include"][str(source)] = f"chemrefine/data/examples/{key}.txt"
        self._scratch = tempfile.TemporaryDirectory()
        index = Path(self._scratch.name) / "aliases.txt"
        index.write_bytes(json.dumps(aliases, sort_keys=True).encode())
        build_data["force_include"][str(index)] = "chemrefine/data/examples/aliases.txt"

    def finalize(self, version: str, build_data: dict[str, Any], artifact_path: str) -> None:
        """Remove the private index after Hatchling has consumed it."""
        self._scratch.cleanup()
