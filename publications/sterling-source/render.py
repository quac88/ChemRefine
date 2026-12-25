"""Render the data-only, self-contained workflow browser from a checked release."""

from __future__ import annotations

import base64
import gzip
import json
import sys
from pathlib import Path


def browser(folder: Path):
    data = json.loads((folder / "index.json").read_bytes())
    assets = {}
    digests = {}
    for key, w in data["workflows"].items():
        raw = json.loads((folder / "project" / "records" / w["revision"]).read_bytes())
        assets[key] = {f["path"]: f["text"] for f in raw["files"]}
        digests[key] = {f["path"]: f["sha256"] for f in raw["files"]}
    extras = {
        p.relative_to(folder).as_posix(): p.read_bytes().decode("utf-8")
        for p in sorted((folder / "external").rglob("*"))
        if p.is_file()
    }
    docs = {
        f: (folder / f).read_bytes().decode("utf-8")
        for f in (
            "NOTICE.md",
            "METHODS.md",
            "VALIDATION.md",
            "LICENSE",
            "study.py",
            "analysis_tools.py",
            "index.json",
        )
        if (folder / f).exists()
    }
    obj = json.dumps(
        {"digests": digests, "assets": assets, "extras": extras, "docs": docs},
        ensure_ascii=False,
        separators=(",", ":"),
    )
    packed = base64.b64encode(gzip.compress(obj.encode("utf-8"), mtime=0)).decode("ascii")
    template = Path(__file__).with_name("browser.html").read_text(encoding="utf-8")
    (folder / "Browse.html").write_text(
        template.replace("__DATA__", packed), encoding="utf-8", newline="\n"
    )


if __name__ == "__main__":
    browser(Path(sys.argv[1]))
