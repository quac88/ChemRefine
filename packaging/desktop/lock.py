"""Maintainer tool to regenerate one exact, hashed distribution per dependency and CPU."""

from __future__ import annotations

import functools
import json
import os
import subprocess
import sys
import tempfile
import tomllib
import urllib.request
from pathlib import Path

from packaging.tags import Tag, compatible_tags, cpython_tags, mac_platforms
from packaging.utils import parse_wheel_filename

HERE = Path(__file__).resolve().parent
TARGETS = {
    "linux-x86_64": "x86_64-unknown-linux-gnu",
    "macos-arm64": "aarch64-apple-darwin",
    "macos-x86_64": "x86_64-apple-darwin",
    "windows-x86_64": "x86_64-pc-windows-msvc",
}


def supported(target: str) -> dict[Tag, int]:
    """Select release wheels for CPython 3.12 on the supported baseline systems."""
    if target.startswith("macos-"):
        platforms = list(mac_platforms((14, 0), target.removeprefix("macos-")))
    elif target.startswith("linux-"):
        platforms = [f"manylinux_2_{minor}_x86_64" for minor in range(39, 16, -1)]
        platforms += ["manylinux2014_x86_64", "manylinux2010_x86_64", "manylinux1_x86_64"]
    else:
        platforms = ["win_amd64"]
    tags = [
        *cpython_tags((3, 12), abis=["cp312"], platforms=platforms),
        *compatible_tags((3, 12), "cp312", platforms),
    ]
    return {t: n for n, t in enumerate(tags)}


@functools.cache
def files(name: str, version: str) -> list[dict]:
    """Resolve only during an intentional lock refresh, never at application startup."""
    url = f"https://pypi.org/pypi/{name}/{version}/json"
    with urllib.request.urlopen(url, timeout=60) as response:
        return json.load(response)["urls"]


def pin(requirement: str, tags: dict[Tag, int]) -> str:
    name, version = requirement.split("==")
    choices = []
    for file in files(name, version):
        if file["yanked"]:
            continue
        filename = file["filename"]
        if filename == "proxy_tools-0.1.0.tar.gz":
            # The one source-only distribution, built offline with pinned setuptools.
            choices.append((0, filename, file))
        elif filename.endswith(".whl"):
            for tag in parse_wheel_filename(filename)[3].intersection(tags):
                choices.append((tags[tag], filename, file))
    if not choices:
        raise RuntimeError(f"No compatible binary for {requirement}")
    entry = min(choices, key=lambda choice: choice[:2])[2]
    return entry["url"] + "#sha256=" + entry["digests"]["sha256"]


def main() -> None:
    project = tomllib.loads((HERE.parents[1] / "pyproject.toml").read_text("utf-8"))["project"]
    extras = project["optional-dependencies"]
    deps = [*project["dependencies"], *extras["server"], *extras["desktop"]]
    locks = HERE / "locks"
    locks.mkdir(exist_ok=True)
    with tempfile.TemporaryDirectory() as directory:
        source = Path(directory) / "desktop.in"
        source.write_text("\n".join(d for d in deps if not d.startswith("chemrefine[")), "utf-8")
        for target, triple in TARGETS.items():
            result = subprocess.run(  # noqa: S603 - fixed resolver, known platforms
                [
                    sys.executable,
                    "-I",
                    "-m",
                    "uv",
                    "pip",
                    "compile",
                    str(source),
                    "--python-version",
                    "3.12",
                    "--python-platform",
                    triple,
                    "--only-binary",
                    ":all:",
                    "--no-binary",
                    "proxy-tools",
                    "--no-annotate",
                    "--no-header",
                ],
                env={**os.environ, "MACOSX_DEPLOYMENT_TARGET": "14.0"},
                check=True,
                text=True,
                stdout=subprocess.PIPE,
            )
            tags = supported(target)
            pins = [pin(req, tags) for req in result.stdout.splitlines() if req.strip()]
            (locks / f"{target}.txt").write_text("\n".join(pins) + "\n", "utf-8")
    (locks / "builder.txt").write_text(
        pin("setuptools==84.2.1", supported("linux-x86_64")) + "\n", "utf-8"
    )


if __name__ == "__main__":
    main()
