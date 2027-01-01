"""Pin Sterling input and assemble verified release files in clean, fork-controlled jobs."""

from __future__ import annotations

import hashlib
import json
import os
import re
import shutil
import subprocess
import sys
import tempfile
import tomllib
from pathlib import Path
from typing import Any

SOURCE = "sterling-group/ChemRefine"
BRANCH = "feat/quac-desktop"
FORK = "quac88/ChemRefine"
TARGETS = {
    "windows-x86_64": ("exe",),
    "macos-arm64": ("dmg",),
    "macos-x86_64": ("dmg",),
    "linux-x86_64": ("deb", "tar.gz"),
}


def checked(value: str, pattern: str, label: str) -> str:
    """Keep untrusted paths and multiline values out of workflow outputs."""
    if not isinstance(value, str) or not re.fullmatch(pattern, value):
        raise ValueError(f"Invalid {label}")
    return value


def revision(value: str) -> str:
    """Require an exact Git commit ID, never accept an arbitrary ref or revision syntax."""
    return checked(value, "[0-9a-f]{40}", "commit ID")


def git(root: Path, *args: str) -> str:
    """Use fixed arguments, with no shell or credential helper, for a public project."""
    executable = shutil.which("git")
    if not executable or not Path(executable).is_absolute():
        raise RuntimeError("Git is required")
    return subprocess.check_output(  # noqa: S603 - fixed Git operations and checked revisions
        [executable, "-c", "credential.helper=", *args],
        cwd=root,
        env={**os.environ, "GIT_TERMINAL_PROMPT": "0"},
        text=True,
    ).strip()


def select(root: Path, requested: str, number: str) -> dict[str, str]:
    """Read Git objects as data. Do not import or execute the chosen source revision."""
    tip = revision(git(root, "rev-parse", "refs/heads/" + BRANCH))
    sha = revision(requested) if requested else tip
    if sha not in git(root, "rev-list", "--first-parent", tip).splitlines():
        raise ValueError("Choose the branch tip or a full commit on its first-parent history")
    project = tomllib.loads(git(root, "show", sha + ":pyproject.toml"))["project"]
    version = checked(
        project["version"], r"[0-9]+\.[0-9]+\.[0-9]+(?:(?:\.dev|a|b|rc|\.post)[0-9]+)?", "version"
    )
    pins = json.loads(git(root, "show", sha + ":packaging/desktop/worker-releases.json"))
    worker = pins[version]["main"]
    worker_sha = revision(worker["revision"])
    git(root, "merge-base", "--is-ancestor", worker_sha, sha)
    helper = git(root, "show", sha + ":packaging/desktop/portable_worker.py")
    if "QUAC_DESKTOP_BUILD_NUMBER" not in helper:
        raise ValueError("This commit predates the QUAC fork build format")
    n = checked(number, r"[1-9][0-9]{0,8}", "workflow run number")
    return {
        "revision": sha,
        "branch_tip": tip,
        "worker_revision": worker_sha,
        "worker_sha256": checked(worker["sha256"], "[0-9a-f]{64}", "worker checksum"),
        "version": version,
        "build": f"{version}-r{1000 + int(n)}",
        "tag": f"desktop-main-{sha[:12]}",
    }


def resolve() -> None:
    """Resolve the fixed branch once, using a bare repository without a worktree."""
    requested = os.environ["REQUESTED_REVISION"]
    if requested:
        revision(requested)
    with tempfile.TemporaryDirectory() as directory:
        root = Path(directory)
        git(root, "init", "--bare", "--quiet")
        git(root, "remote", "add", "sterling", f"https://github.com/{SOURCE}.git")
        ref = "refs/heads/" + BRANCH
        git(root, "fetch", "--no-tags", "--filter=blob:none", "sterling", f"{ref}:{ref}")
        values = select(root, requested, os.environ["GITHUB_RUN_NUMBER"])
    if os.environ["PUBLISH"] == "true" and git(
        Path.cwd(), "ls-remote", "--refs", "origin", "refs/tags/" + values["tag"]
    ):
        raise ValueError("That revision already has a tag. Nothing will be overwritten.")
    with Path(os.environ["GITHUB_OUTPUT"]).open("a", encoding="utf-8") as output:
        for key, value in values.items():
            print(f"{key}={value}", file=output)
    with Path(os.environ["GITHUB_STEP_SUMMARY"]).open("a", encoding="utf-8") as summary:
        print(f"### QUAC Desktop {values['build']}\n", file=summary)
        print(
            f"[{SOURCE} • {BRANCH}](https://github.com/{SOURCE}/tree/{values['revision']})",
            file=summary,
        )
        print(f"\nPinned revision `{values['revision']}`", file=summary)
        if os.environ["PUBLISH"] == "true":
            print(f"\nRequested preview tag `{values['tag']}`", file=summary)
        else:
            print(
                "\nBuild only. Download the verified bundle from the run artifacts.",
                file=summary,
            )


def digest(path: Path) -> str:
    """Calculate the digest from the bytes actually being distributed."""
    with path.open("rb") as stream:
        return hashlib.file_digest(stream, "sha256").hexdigest()


def artifact(folder: Path, name: str, limit: int) -> Path:
    """Do not follow symbolic links or accept unexpectedly large or empty assets."""
    source = folder / name
    if (
        folder.is_symlink()
        or source.is_symlink()
        or not source.is_file()
        or not 0 < source.stat().st_size <= limit
    ):
        raise ValueError(f"Invalid artifact {name}")
    return source


def prepare(root: Path, output: Path, env: dict[str, str]) -> None:
    """Rebuild the allowlist from trusted outputs and hash the exact payload."""
    sha = revision(env["SOURCE_SHA"])
    version = checked(
        env["BUILD"], r"[0-9]+\.[0-9]+\.[0-9]+(?:(?:\.dev|a|b|rc|\.post)[0-9]+)?-r[0-9]+", "build"
    )
    controller = revision(env["GITHUB_SHA"])
    run = checked(env["GITHUB_RUN_ID"], "[1-9][0-9]*", "run ID")
    attempt = checked(env["GITHUB_RUN_ATTEMPT"], "[1-9][0-9]*", "attempt")
    files = []
    for target, extensions in TARGETS.items():
        folder = root / f"quac-installer-{target}"
        expected = [f"ChemRefine-{version}-main-{target}.{ext}" for ext in extensions]
        if folder.is_symlink() or sorted(p.name for p in folder.iterdir()) != sorted(expected):
            raise ValueError(f"Unexpected installer set for {target}")
        files.extend(artifact(folder, name, 1536 * 1024**2) for name in expected)
    audit = artifact(root / "quac-audit", "desktop-dependencies.json", 32 * 1024**2)
    data = json.loads(audit.read_bytes())
    if data.get("format") != "chemrefine.wheel-audit/1" or data.get("revision") != sha:
        raise ValueError("The dependency audit belongs to another build")
    files.append(audit)
    provenance: dict[str, Any] = {
        "schema": "chemrefine.quac-preview/1",
        "source": SOURCE,
        "branch": BRANCH,
        "revision": sha,
        "branch_tip": revision(env["BRANCH_TIP"]),
        "controller": FORK,
        "controller_revision": controller,
        "workflow_run": f"https://github.com/{FORK}/actions/runs/{run}/attempts/{attempt}",
        "worker_revision": revision(env["WORKER_REVISION"]),
        "worker_sha256": checked(env["WORKER_SHA256"], "[0-9a-f]{64}", "worker checksum"),
        "build": version,
        "edition": "main",
        "channel": "preview",
        "files": {
            path.name: {"size": path.stat().st_size, "sha256": digest(path)} for path in files
        },
    }
    output.mkdir()
    for path in files:
        shutil.copyfile(path, output / path.name)
    marker = output / f"sterling-source-{sha}.json"
    marker.write_text(json.dumps(provenance, sort_keys=True, indent=2) + "\n", encoding="utf-8")
    (output / "SHA256SUMS").write_text(
        "".join(f"{digest(path)}  {path.name}\n" for path in sorted(output.iterdir())),
        encoding="utf-8",
    )


if __name__ == "__main__":
    if sys.argv[1:] == ["resolve"]:
        resolve()
    elif sys.argv[1:] == ["prepare"]:
        prepare(Path("received"), Path("preview"), dict(os.environ))
    else:
        raise SystemExit("Expected resolve or prepare")
