"""Qualify a packaged interpreter in an empty per-user home. Only small CPU references."""

from __future__ import annotations

import argparse
import json
import os
import sys
import tempfile
from pathlib import Path


def main() -> None:
    """Record full-precision measurements. An unavailable requested case fails the build."""
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--output", required=True, type=Path)
    parser.add_argument("--engine", action="append", choices=["pyscf", "qiskit"], default=[])
    args = parser.parse_args()
    with tempfile.TemporaryDirectory(prefix="desktop-quality-") as temp:
        root = Path(temp).resolve()
        for key in ("CONFIG", "DATA", "STATE", "CACHE"):
            os.environ[f"XDG_{key}_HOME"] = str(root / key)
        os.environ.update(
            HOME=str(root),
            USERPROFILE=str(root),
            CHEMREFINE_PYTHON=sys.executable,
            CHEMREFINE_HOME=str(root / "engines"),
            MPLCONFIGDIR=str(root / "plots"),
        )
        from chemrefine import environments, qualification
        from chemrefine.desktop_updates import identity

        if not Path(qualification.__file__).is_relative_to(sys.prefix):
            raise RuntimeError("Run with the installed private desktop interpreter.")
        identity()
        args.output.mkdir(parents=True, exist_ok=True)
        for name in ["core", *args.engine]:
            if name != "core":
                environments.manage("install", name, "", print)
            result = qualification.run(name, print)
            result.pop("path")
            (args.output / f"{name}.json").write_text(
                json.dumps(result, indent=2, allow_nan=False) + "\n", encoding="utf-8"
            )
            if not result["passed"]:
                raise RuntimeError(f"{name} is outside the recorded numerical tolerance.")
            print(f"{name} · {len(result['cases'])} scientific checks passed")


if __name__ == "__main__":
    main()
