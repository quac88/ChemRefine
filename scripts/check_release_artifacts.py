"""Check the ordinary release pair before installation or recording its upload hashes.

This runs in the signing job as well as the local gate. Use only the standard library
and read the archives without extracting code or importing the package under test.
"""

from __future__ import annotations

import sys
import tarfile
import tomllib
from email.parser import BytesHeaderParser
from pathlib import Path
from zipfile import ZipFile


def check_release(directory: Path, version: str) -> None:
    """Require exactly the expected Python wheel and sdist, including their inner tags."""
    stem = f"chemrefine-{version}"
    wheel = directory / f"{stem}-py3-none-any.whl"
    sdist = directory / f"{stem}.tar.gz"
    if set(directory.iterdir()) != {wheel, sdist} or any(
        path.is_symlink() or not path.is_file() for path in (wheel, sdist)
    ):
        raise ValueError(f"{directory} must contain only {wheel.name} and {sdist.name}")

    parser = BytesHeaderParser()
    with ZipFile(wheel) as package, tarfile.open(sdist, "r:gz") as source:
        info = f"{stem}.dist-info"
        tags = parser.parsebytes(package.read(f"{info}/WHEEL"))
        if tags.get_all("Root-Is-Purelib") != ["true"] or tags.get_all("Tag") != ["py3-none-any"]:
            raise ValueError("the release wheel must be pure Python")

        names = package.namelist()
        members = source.getmembers()
        if len(set(names)) != len(names) or len({m.name for m in members}) != len(members):
            raise ValueError("duplicate distribution member")
        native = (".so", ".pyd", ".dll", ".dylib")
        if any(name.lower().endswith(native) for name in names) or any(
            m.name.lower().endswith(native) or m.name.startswith(f"{stem}/rust/") for m in members
        ):
            raise ValueError("a native planner artifact entered the release")

        metadata = package.read(f"{info}/METADATA")
        headers = parser.parsebytes(metadata)
        if headers.get_all("Name") != ["ChemRefine"] or headers.get_all("Version") != [version]:
            raise ValueError("release metadata does not match the project")
        source_info = source.extractfile(f"{stem}/PKG-INFO")
        if source_info is None or source_info.read() != metadata:
            raise ValueError("wheel and sdist metadata differ")

        # A renamed trial or a mixed pair can have the right filenames but a
        # different implementation. Hatchling installs the source package verbatim.
        prefix = f"{stem}/src/"
        expected = {
            member.name.removeprefix(prefix)
            for member in members
            if member.isfile() and member.name.startswith(f"{prefix}chemrefine/")
        }
        if "chemrefine/__init__.py" not in expected or expected != {
            name for name in names if not name.startswith(f"{info}/")
        }:
            raise ValueError("wheel and sdist package files differ")
        for name in expected:
            item = source.extractfile(prefix + name)
            if item is None or item.read() != package.read(name):
                raise ValueError(f"wheel and sdist differ on {name}")


if __name__ == "__main__":
    with Path("pyproject.toml").open("rb") as project:
        check_release(Path(sys.argv[1]), tomllib.load(project)["project"]["version"])
