"""Stage an ABI3 rollout rehearsal outside dist/. No upload or changes to the checkout."""

from __future__ import annotations

import argparse
import hashlib
import json
import os
import subprocess
import sys
import tarfile
import tomllib
from pathlib import Path
from tempfile import TemporaryDirectory

from packaging.utils import parse_wheel_filename
from packaging.version import Version
from wheel.wheelfile import WheelFile

ROOT = Path(__file__).resolve().parents[2]
BINARY = "_chemrefine_planner_test.abi3.so"
ADAPTER = "chemrefine/_rust.py"


def run(*args: str, cwd: Path = ROOT, **env: str) -> None:
    """Run a build tool in the selected builder environment."""
    subprocess.run(  # noqa: S603 -- no shell, interpreter and build arguments supplied here
        [sys.executable, "-m", *args], cwd=cwd, env={**os.environ, **env}, check=True
    )


def bundle(pure: Path, out: Path, work: Path) -> Path:
    """Preserve Hatchling's package and metadata, adding the binding and its inventory."""
    name, version, _, _ = parse_wheel_filename(pure.name)
    run(
        "maturin",
        "build",
        "--release",
        "--strip",
        "--locked",
        "--features",
        "bundled",
        "--manifest-path",
        "rust/chemrefine-python/Cargo.toml",
        "--interpreter",
        sys.executable,
        "--out",
        str(work),
        CHEMREFINE_WHEEL_VERSION=str(version),
        CARGO_ENCODED_RUSTFLAGS="\x1f".join(
            f"--remap-path-prefix={path}=." for path in (Path.home(), ROOT)
        ),
    )
    (binding,) = work.glob("*.whl")
    _, _, _, tags = parse_wheel_filename(binding.name)
    (tag,) = tags
    if (
        tag.interpreter != "cp311"
        or tag.abi != "abi3"
        or not tag.platform.startswith("manylinux")
        or not tag.platform.endswith("_x86_64")
    ):
        raise ValueError(f"unexpected native build target: {tag}")
    dest = out / f"{name}-{version}-{tag}.whl"
    info = f"{name}-{version}.dist-info"
    with WheelFile(pure) as package, WheelFile(binding) as compiled:
        (header,) = [p for p in compiled.namelist() if p.endswith(".dist-info/WHEEL")]
        (sbom,) = [p for p in compiled.namelist() if p.endswith(".cyclonedx.json")]
        binary = compiled.read(f"_chemrefine_planner_test/{BINARY}")
        inventory = compiled.read(sbom).replace(ROOT.as_uri().encode(), b"file://.")
        if b"Root-Is-Purelib: false" not in compiled.read(header):
            raise ValueError("missing native wheel tag")
        if any(str(p).encode() in binary + inventory for p in (ROOT, Path.home())):
            raise ValueError("build-machine path in planner payload")
        crates = {(c["name"], c["version"]) for c in json.loads(inventory)["components"]}
        locked = tomllib.loads((ROOT / "rust/Cargo.lock").read_text())["package"]
        expected = {
            (c["name"], c["version"]) for c in locked if c["name"] != "chemrefine-planner-test"
        }
        if not expected <= crates:
            raise ValueError(f"Rust inventory missing {sorted(expected - crates)}")
        # WheelFile verifies input records and regenerates RECORD for the new archive.
        with WheelFile(dest, "w") as result:
            for entry in package.namelist():
                if entry == f"{info}/WHEEL":
                    data = compiled.read(header)
                elif entry == f"{info}/RECORD":
                    continue
                else:
                    data = package.read(entry)
                result.writestr(entry, data)
            result.writestr(ADAPTER, (ROOT / "rust/parity/_native.py").read_bytes())
            result.writestr(f"chemrefine/{BINARY}", binary)
            result.writestr(f"{info}/sboms/chemrefine-core.cyclonedx.json", inventory)
    return dest


def build(out: Path) -> None:
    """Make the release pair, a same-version candidate and two local version probes."""
    release = ROOT / "dist"
    if out in (release, ROOT) or release in out.parents:
        raise ValueError("use an empty scratch directory outside the release artifacts")
    out.mkdir(parents=True, exist_ok=True)
    if any(out.iterdir()):
        raise ValueError(f"staging directory must be empty: {out}")
    pure, candidate, upgrade, rollback = [
        out / name for name in ("pure", "candidate", "upgrade", "rollback")
    ]
    for directory in (pure, candidate, upgrade, rollback):
        directory.mkdir()
    run("build", "--no-isolation", "--outdir", str(pure))
    (wheel,) = pure.glob("*.whl")
    version = Version(tomllib.loads((ROOT / "pyproject.toml").read_text())["project"]["version"])
    if wheel.name != f"chemrefine-{version}-py3-none-any.whl":
        raise ValueError(f"unexpected base wheel: {wheel}")
    with TemporaryDirectory() as temp:
        scratch = Path(temp)
        bundle(wheel, candidate, scratch / "native")
        # Version changes are confined to a temporary source tree. Exercise pip's
        # actual upgrade path even when this checkout is a development release.
        # Build both probes from the same published inputs as the base wheel.
        # This includes the workflow asset hook and every catalog file it needs.
        (sdist,) = pure.glob("*.tar.gz")
        with tarfile.open(sdist) as archive:
            archive.extractall(scratch / "source", filter="data")
        (stage,) = (scratch / "source").iterdir()
        project = (stage / "pyproject.toml").read_text(encoding="utf-8")
        for i, target in enumerate((upgrade, rollback), start=1):
            probe = Version(f"{version.base_version}.post{(version.post or 0) + i}")
            if probe <= version:
                raise ValueError("expected an increasing rehearsal version")
            (stage / "pyproject.toml").write_text(
                project.replace(f'version = "{version}"', f'version = "{probe}"', 1),
                encoding="utf-8",
            )
            destination = scratch / "newer" if i == 1 else target
            run("build", "--wheel", "--no-isolation", "--outdir", str(destination), cwd=stage)
            if i == 1:
                bundle(
                    destination / f"chemrefine-{probe}-py3-none-any.whl", target, scratch / "next"
                )
    files = sorted(p for p in out.rglob("*") if p.is_file())
    (out / "SHA256SUMS").write_text(
        "".join(
            f"{hashlib.sha256(p.read_bytes()).hexdigest()}  {p.relative_to(out)}\n" for p in files
        ),
        encoding="utf-8",
    )


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("out", type=Path)
    build(parser.parse_args().out.resolve())
