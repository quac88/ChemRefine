"""Create the Linux CPU wheel catalog from reviewed pip --dry-run --report files.

Provide core-311.json, pyscf-311.json, core-312.json and pyscf-312.json.
Run only during a dependency update. No resolver or index lookup is needed on G2.
"""

from __future__ import annotations

import argparse
import json
import re
import urllib.request
from pathlib import Path
from urllib.parse import urlsplit

from packaging.utils import canonicalize_name, parse_wheel_filename

OUTPUT = Path(__file__).resolve().parents[2] / "src/chemrefine/data/worker_wheels.json"


def generate(folder: Path) -> dict:
    """Check every third-party binary against the public release's file metadata."""
    files: dict[str, dict] = {}
    targets = {}
    for minor in ("3.11", "3.12"):
        tag = minor.replace(".", "")
        groups: dict[str, list[str]] = {}
        for extra in ("core", "pyscf"):
            report = json.loads((folder / f"{extra}-{tag}.json").read_bytes())
            selected = set()
            for row in report["install"]:
                meta = row["metadata"]
                name = canonicalize_name(meta["name"])
                info = row["download_info"]
                if name == "chemrefine":
                    if not row["requested"] or not info["url"].startswith("file:"):
                        raise ValueError("Expected the local ChemRefine wheel.")
                    continue
                url = info["url"]
                filename = urlsplit(url).path.split("/")[-1]
                project, version, _, tags = parse_wheel_filename(filename)
                if (
                    project != name
                    or str(version) != meta["version"]
                    or not re.fullmatch(
                        r"https://files\.pythonhosted\.org/packages/[\da-f/]+/[\w.+-]+\.whl", url
                    )
                    or not any(
                        t.interpreter in ("py3", "cp" + tag)
                        and (t.platform == "any" or t.platform.endswith("_x86_64"))
                        for t in tags
                    )
                ):
                    raise ValueError(filename)
                if filename not in files:
                    source = f"https://pypi.org/pypi/{name}/{version}/json"
                    with urllib.request.urlopen(source, timeout=30) as reply:
                        release = json.load(reply)
                    (entry,) = [f for f in release["urls"] if f["url"] == url and not f["yanked"]]
                    files[filename] = {
                        "path": urlsplit(url).path,
                        "sha256": entry["digests"]["sha256"],
                        "size": entry["size"],
                    }
                if files[filename]["sha256"] != info["archive_info"]["hashes"]["sha256"]:
                    raise ValueError("Hash mismatch for " + filename)
                selected.add(filename)
            if not set(groups.get("core", ())).issubset(selected):
                raise ValueError("The extra changed a base dependency")
            groups[extra] = sorted(selected.difference(groups.get("core", ())))
        targets[minor] = groups
    return {"targets": targets, "files": files}


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("reports", type=Path)
    options = parser.parse_args()
    catalog = generate(options.reports)
    for profile, target in (
        ("core", OUTPUT),
        ("pyscf", OUTPUT.parents[1] / "engines/pyscf/worker-wheels/pyscf.json"),
    ):
        selected = {v: profiles[profile] for v, profiles in catalog["targets"].items()}
        used = {name for group in selected.values() for name in group}
        section = {"targets": selected, "files": {name: catalog["files"][name] for name in used}}
        if profile != "core":
            section["import_name"] = "pyscf"
        target.parent.mkdir(parents=True, exist_ok=True)
        target.write_text(json.dumps(section, indent=2, sort_keys=True) + "\n", encoding="utf-8")
