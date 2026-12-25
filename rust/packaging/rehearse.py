"""Offline install, upgrade and rollback checks in disposable consumer environments."""

# ruff: noqa: S101 -- executable regression checks
import argparse
import hashlib
import json
import os
import shutil
import subprocess
import sys
import tarfile
import tempfile
import venv
from pathlib import Path

HERE = Path(__file__).resolve().parent


class Consumer:
    """An isolated pip consumer with no compiler, network index or checkout on sys.path."""

    def __init__(self, prefix: Path, deps: Path):
        self.prefix = prefix
        self.bin = prefix / "bin"
        self.python = self.bin / "python"
        venv.EnvBuilder(with_pip=True, symlinks=True).create(prefix)
        for executable in ("bash", "cat", "date", "hostname"):
            (self.bin / executable).symlink_to(shutil.which(executable))
        self.env = {
            "PATH": str(self.bin),
            "HOME": str(prefix),
            "PIP_NO_INDEX": "1",
            "PIP_CONFIG_FILE": os.devnull,
            "PIP_DISABLE_PIP_VERSION_CHECK": "1",
            "PIP_NO_CACHE_DIR": "1",
            "PIP_FIND_LINKS": deps.as_uri(),
            "OMP_NUM_THREADS": "1",
            "OPENBLAS_NUM_THREADS": "1",
            "LANG": "C.UTF-8",
        }
        for tool in ("cargo", "rustc", "maturin"):
            assert shutil.which(tool, path=self.env["PATH"]) is None

    def run(self, *args, capture=False):
        proc = subprocess.run(  # noqa: S603 -- explicit paths, no shell
            [self.python, "-I", "-B", *args],
            cwd=self.prefix,
            env=self.env,
            check=True,
            text=True,
            stdout=subprocess.PIPE if capture else None,
        )
        return proc.stdout

    def pip(self, *args):
        self.run("-m", "pip", *args)

    def install(self, *dirs: Path, expect: str, reinstall=False):
        """Ask pip to resolve from wheelhouses, including a mixed native/pure choice."""
        find = [opt for directory in dirs for opt in ("--find-links", directory.as_uri())]
        opts = ["--force-reinstall", "--no-deps"] if reinstall else ["--upgrade"]
        print(f"Installing {', '.join(d.name for d in dirs)}, expecting {expect}", flush=True)
        self.pip("install", "-q", "--only-binary=:all:", "--pre", *opts, *find, "chemrefine")
        versions = {
            wheel.name.split("-")[1] for directory in dirs for wheel in directory.glob("*.whl")
        }
        (version,) = versions
        self.verify(expect, version)

    def verify(self, expect, version, *, editable=False):
        self.pip("check")
        check = """
import importlib.metadata as md, sys, pathlib, shutil
import chemrefine
assert md.version('chemrefine') == chemrefine.__version__ == sys.argv[3]
assert 'chemrefine._native' not in sys.modules
assert shutil.which('cargo') is None and shutil.which('rustc') is None
root = pathlib.Path(chemrefine.__file__).resolve().parent
assert root.is_relative_to(pathlib.Path(sys.prefix)) == (sys.argv[2] == 'installed'), root
assert not any(d.name == 'chemrefine-planner-test' for d in md.distributions())
from chemrefine import _native
planner = _native.load()
assert (planner is not None) == (sys.argv[1] == 'rust'), (root, sys.argv[1])
if sys.argv[1] == 'python':
    assert not list(root.glob('*.so')), root
print(chemrefine.__version__, sys.argv[1], sys.version.split()[0])
"""
        self.run("-c", check, expect, "editable" if editable else "installed", version)

    def contract(self, worker=None):
        args = ["--worker", worker.prefix] if worker else []
        return json.loads(self.run(HERE / "worker_check.py", *args, capture=True))

    def replay(self, operation, directory, expect):
        self.run(HERE / "replay_install.py", operation, directory, "--expect", expect)

    def missing_library(self, directory):
        """A broken install can still finish an interrupted run using Python."""
        (binary,) = self.prefix.glob("lib/python*/site-packages/chemrefine/*.abi3.so")
        original = binary.read_bytes()
        try:
            binary.unlink()
            self.replay("resume", directory, "python")
            # A file with the same import name cannot stand in for the binary.
            shadow = binary.with_name(binary.name.removesuffix(".abi3.so") + ".py")
            shadow.write_text("raise AssertionError('unverified module loaded')", encoding="utf-8")
            self.replay("resume", directory, "python")
            shadow.unlink()
            # A truncated ELF with a valid header can kill the process inside
            # the dynamic loader, before Python has an exception to handle.
            binary.write_bytes(original[: len(original) // 2])
            self.replay("resume", directory, "python")
            binary.write_bytes(b"damaged shared object")
            self.replay("resume", directory, "python")
        finally:
            binary.write_bytes(original)
        adapter = binary.with_name("_rust.py")
        source = adapter.read_bytes()
        try:
            adapter.write_bytes(source[: len(source) // 2])
            self.replay("resume", directory, "python")
            # A same-size copy must also match the installed wheel's digest.
            adapter.write_bytes(source[:-1] + b" ")
            self.replay("resume", directory, "python")
        finally:
            adapter.write_bytes(source)
        self.replay("resume", directory, "rust")


def rehearse(packages: Path, deps: Path, root: Path):
    pure, candidate, upgrade, rollback = (
        packages / name for name in ("pure", "candidate", "upgrade", "rollback")
    )
    expected = (packages / "SHA256SUMS").read_text().splitlines()
    assert expected == [
        f"{hashlib.sha256(p.read_bytes()).hexdigest()}  {p.relative_to(packages)}"
        for p in sorted(packages.rglob("*"))
        if p.is_file() and p != packages / "SHA256SUMS"
    ]
    assert not list(deps.glob("chemrefine*.whl")), "dependency cache must exclude ChemRefine"

    reference = Consumer(root / "reference", deps)
    reference.pip("install", "-q", "--only-binary=:all:", "pytest>=8")
    reference.install(pure, expect="python")
    contract = reference.contract()
    reference.replay("record", root / "snapshots", "python")

    trial = Consumer(root / "trial", deps)
    trial.pip("install", "-q", "--only-binary=:all:", "pytest>=8")
    trial.install(pure, candidate, expect="rust")
    assert trial.contract(reference) == reference.contract(trial) == contract
    trial.replay("compare", root / "snapshots", "rust")
    trial.run(HERE / "fault_check.py")
    # The platform adapter is present only in this artifact. The ordinary source
    # suite cannot catch a boundary violation introduced by bundling it.
    trial.run(
        "-m",
        "pytest",
        "-q",
        "-p",
        "no:cacheprovider",
        HERE.parents[1] / "tests/test_package_boundaries.py",
    )

    # The same version must recover across a package replacement in either direction.
    trial.replay("interrupt", root / "native-run", "rust")
    trial.install(pure, expect="python", reinstall=True)
    trial.replay("resume", root / "native-run", "python")
    trial.replay("interrupt", root / "python-run", "python")
    trial.install(candidate, expect="rust", reinstall=True)
    trial.replay("resume", root / "native-run", "rust")
    trial.replay("resume", root / "python-run", "rust")
    trial.replay("interrupt", root / "fallback", "rust")
    trial.missing_library(root / "fallback")

    # Actual version increases through a native rollout and a Python-only patch.
    reference.replay("interrupt", root / "upgrade-run", "python")
    reference.install(upgrade, expect="rust")
    assert reference.contract() == contract
    reference.replay("resume", root / "upgrade-run", "rust")
    reference.replay("interrupt", root / "rollback-run", "rust")
    reference.install(rollback, expect="python")
    assert reference.contract() == contract
    reference.replay("resume", root / "rollback-run", "python")
    reference.replay("resume", root / "upgrade-run", "python")
    reference.install(candidate, expect="rust", reinstall=True)
    reference.replay("resume", root / "rollback-run", "rust")

    # Install the real sdist and an editable tree without Rust build tools.
    (sdist,) = pure.glob("*.tar.gz")
    version = sdist.name.removesuffix(".tar.gz").split("-")[1]
    trial.pip("install", "-q", "--no-deps", "--force-reinstall", sdist)
    trial.verify("python", version)
    assert trial.contract() == contract
    trial.replay("resume", root / "python-run", "python")
    with tarfile.open(sdist) as archive:
        archive.extractall(root / "source", filter="data")
    (source,) = (root / "source").iterdir()
    trial.pip("install", "-q", "--no-deps", "-e", source)
    trial.verify("python", version, editable=True)
    assert trial.contract() == contract
    trial.replay("compare", root / "snapshots", "python")

    # A platform with no matching binary must still get the universal wheel.
    trial.pip(
        "download",
        "-q",
        "--platform",
        "linux_aarch64",
        "--no-deps",
        "--only-binary=:all:",
        "--find-links",
        candidate,
        "--find-links",
        pure,
        "--dest",
        root / "other",
        "--pre",
        "chemrefine",
    )
    (fallback,) = (root / "other").iterdir()
    assert fallback.name.endswith("-py3-none-any.whl")
    print(f"Offline rollout and rollback passed on {sys.version.split()[0]}")


if __name__ == "__main__":
    if not __debug__:
        raise RuntimeError("packaging checks require assertions")
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("packages", type=Path)
    parser.add_argument("dependencies", type=Path)
    args = parser.parse_args()
    with tempfile.TemporaryDirectory() as scratch:
        rehearse(args.packages.resolve(), args.dependencies.resolve(), Path(scratch))
