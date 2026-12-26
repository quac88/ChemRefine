"""Inventory locked Python archives and check every exact version against the PyPI advisory feed."""

from __future__ import annotations

import argparse
import json
import os
import re
import subprocess
import sys
import tempfile
from collections import defaultdict
from pathlib import Path
from typing import Any
from urllib.parse import urlsplit

from packaging.utils import canonicalize_name, parse_sdist_filename, parse_wheel_filename

HERE = Path(__file__).resolve().parent
PACKAGE = HERE.parents[1] / "src" / "chemrefine"
ADVISORY = "GHSA-rr9w-vmjp-9cg9"
Row = dict[str, Any]


def inventory() -> list[Row]:
    """Record the shipped archive digests and all supported platforms, including offline workers."""
    result: list[Row] = []

    def add(scope: str, file: str, digest: str) -> None:
        """Keep the exact archive name alongside the normalized identity used by pip-audit."""
        if file.endswith(".whl"):
            name, version, _, _ = parse_wheel_filename(file)
        else:
            name, version = parse_sdist_filename(file)
        if not re.fullmatch("[0-9a-f]{64}", digest):
            raise ValueError(f"Missing archive checksum for {file}")
        result.append(
            {"scope": scope, "name": name, "version": str(version), "file": file, "sha256": digest}
        )

    locations = json.loads((HERE / "python.json").read_bytes())
    for target in [*sorted(locations), "builder"]:
        lines = (HERE / "locks" / (target + ".txt")).read_text(encoding="utf-8").splitlines()
        if not lines:
            raise ValueError("Missing desktop lock")
        for line in lines:
            url = urlsplit(line)
            if (
                url.scheme != "https"
                or url.netloc != "files.pythonhosted.org"
                or not url.fragment.startswith("sha256=")
            ):
                raise ValueError("Invalid desktop archive source")
            add(target, Path(url.path).name, url.fragment.removeprefix("sha256="))
    for catalog in [
        PACKAGE / "data" / "worker_wheels.json",
        *sorted((PACKAGE / "engines").glob("*/worker-wheels/*.json")),
    ]:
        for name, entry in json.loads(catalog.read_bytes())["files"].items():
            add("worker/" + catalog.stem, name, entry["sha256"])
    return result


def batches(wheels: list[Row]) -> list[list[str]]:
    """Distribute conflicting pins between independent audits without dropping any version."""
    versions: dict[str, set[str]] = defaultdict(set)
    for w in wheels:
        versions[w["name"]].add(w["version"])
    groups: list[list[str]] = []
    for name, values in sorted(versions.items()):
        for i, version in enumerate(sorted(values)):
            if i == len(groups):
                groups.append([])
            groups[i].append(f"{name}=={version}")
    return groups


def inspect(pins: list[str], directory: Path) -> list[Row]:
    """Refuse incomplete, skipped or failed vulnerability lookups."""
    requirements = directory / "pins.txt"
    requirements.write_text("\n".join(pins) + "\n", encoding="utf-8")
    result = subprocess.run(  # noqa: S603 - local Python, fixed module and controlled pin list
        [
            sys.executable,
            "-I",
            "-m",
            "pip_audit",
            "--disable-pip",
            "--no-deps",
            "--progress-spinner",
            "off",
            "-f",
            "json",
            "-r",
            str(requirements),
        ],
        capture_output=True,
        check=False,
        timeout=240,
    )
    if result.returncode not in (0, 1):
        raise RuntimeError("pip-audit did not finish")
    entries = json.loads(result.stdout)["dependencies"]
    scanned = [
        canonicalize_name(e["name"]) + "==" + e["version"]
        for e in entries
        if "skip_reason" not in e
    ]
    if sorted(scanned) != sorted(pins) or len(entries) != len(pins):
        raise RuntimeError("Advisory coverage does not match the lockfiles")
    findings = []
    for entry in entries:
        for vuln in entry["vulns"]:
            findings.append(
                {
                    "name": canonicalize_name(entry["name"]),
                    "version": entry["version"],
                    "id": vuln["id"],
                    "aliases": sorted(vuln.get("aliases", [])),
                    "fixed_in": vuln["fix_versions"],
                }
            )
    if bool(result.returncode) != bool(findings):
        raise RuntimeError("Inconsistent advisory check")
    return findings


def preview_only(row: Row) -> bool:
    """Disclose the one unfixed availability advisory in previews. Any available fix blocks."""
    return (
        row["name"] == "pillow"
        and row["version"] == "13.0.0"
        and not row["fixed_in"]
        and ADVISORY in {row["id"], *row["aliases"]}
    )


def audit(output: Path, preview: bool) -> None:
    """Publish machine-readable evidence even for known findings. Fail closed by default."""
    wheels = inventory()
    groups = batches(wheels)
    findings = []
    with tempfile.TemporaryDirectory() as tmp:
        for pins in groups:
            findings.extend(inspect(pins, Path(tmp)))
    document = {
        "format": "chemrefine.wheel-audit/1",
        "revision": os.environ.get("GITHUB_SHA", "local"),
        "scope": "Desktop, builder and offline worker distribution pins",
        "unique_versions": sum(map(len, groups)),
        "runtimes": json.loads((HERE / "python.json").read_bytes()),
        "worker": json.loads((HERE / "worker-releases.json").read_bytes()),
        "wheels": wheels,
        "findings": findings,
    }
    output.write_text(json.dumps(document, indent=2, sort_keys=True) + "\n", encoding="utf-8")
    print(f"Audited {document['unique_versions']} pins. Advisory count = {len(findings)}.")
    if any(not preview or not preview_only(row) for row in findings):
        raise SystemExit("Release blocked. Review the dependency audit.")
    if findings:
        print("::warning::Unfixed Pillow advisory GHSA-rr9w-vmjp-9cg9. Preview only.")


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--preview", action="store_true")
    parser.add_argument("--output", type=Path, default=Path("desktop-dependencies.json"))
    args = parser.parse_args()
    audit(args.output, args.preview)
