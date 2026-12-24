"""Exercise the release guard with isolated synthetic artifacts and no external services."""

# ruff: noqa: S101 -- pytest assertions
import io
import subprocess
import sys
import tarfile
from pathlib import Path
from zipfile import ZipFile

import pytest

CHECK = Path(__file__).resolve().parents[2] / "scripts" / "check_release_artifacts.py"
STEM = "chemrefine-1.2.3"
INFO = f"{STEM}.dist-info"
WHEEL = f"{STEM}-py3-none-any.whl"
SDIST = f"{STEM}.tar.gz"
METADATA = b"Metadata-Version: 2.4\nName: ChemRefine\nVersion: 1.2.3\n"


def _build(root: Path, fault: str = "") -> Path:
    (root / "pyproject.toml").write_text('[project]\nversion = "1.2.3"\n', encoding="utf-8")
    dist = root / "dist"
    dist.mkdir()
    with ZipFile(dist / WHEEL, "w") as wheel:
        tag = "cp312-cp312-linux_x86_64" if fault == "retagged" else "py3-none-any"
        wheel.writestr(f"{INFO}/WHEEL", f"Root-Is-Purelib: true\nTag: {tag}\n")
        wheel.writestr(f"{INFO}/METADATA", METADATA)
        wheel.writestr("chemrefine/__init__.py", b"altered" if fault == "content" else b"")
        if fault == "native":
            wheel.writestr("chemrefine/_planner.so", b"")
    with tarfile.open(dist / SDIST, "w:gz") as source:
        metadata = METADATA.replace(b"1.2.3", b"1.2.2") if fault == "metadata" else METADATA
        for path, data in [("PKG-INFO", metadata), ("src/chemrefine/__init__.py", b"")]:
            member = tarfile.TarInfo(f"{STEM}/{path}")
            member.size = len(data)
            source.addfile(member, io.BytesIO(data))
    return dist


def _check(root: Path) -> subprocess.CompletedProcess[str]:
    return subprocess.run(  # noqa: S603 -- fixed script, no command shell
        [sys.executable, "-I", str(CHECK), "dist"],
        cwd=root,
        text=True,
        capture_output=True,
        check=False,
    )


def test_ordinary_release_pair(tmp_path):
    _build(tmp_path)
    result = _check(tmp_path)
    assert result.returncode == 0, result.stderr


@pytest.mark.parametrize(
    "fault",
    [
        "extra-wheel",
        "hidden",
        "missing",
        "version",
        "symlink",
        "retagged",
        "native",
        "content",
        "metadata",
    ],
)
def test_invalid_release_pair(tmp_path, fault):
    dist = _build(tmp_path, fault)
    if fault == "extra-wheel":
        (dist / f"{STEM}-cp312-cp312-linux_x86_64.whl").touch()
    elif fault == "hidden":
        (dist / ".extra").touch()
    elif fault == "missing":
        (dist / SDIST).unlink()
    elif fault == "version":
        (tmp_path / "pyproject.toml").write_text('[project]\nversion = "1.2.4"\n', encoding="utf-8")
    elif fault == "symlink":
        moved = (dist / WHEEL).rename(tmp_path / WHEEL)
        (dist / WHEEL).symlink_to(moved)
    assert _check(tmp_path).returncode != 0
