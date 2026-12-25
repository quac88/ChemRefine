"""Plan, launch, monitor and release independent, single-node SkyPilot workers.

The supervisor survives the CLI or GUI. Each worker has a separate durable record.
Only a fresh approved launch may create resources. Recovery can only release them.
"""

from __future__ import annotations

import fcntl
import hashlib
import json
import os
import re
import secrets
import shutil
import stat
import subprocess
import sys
import threading
import time
from concurrent.futures import ThreadPoolExecutor
from dataclasses import dataclass
from pathlib import Path
from typing import Any

from chemrefine import cloud_plan, cloud_provider, cloud_worker, io
from chemrefine.compute import CloudProfile, get_cloud
from chemrefine.errors import ChemRefineError, ConfigError

_RUN = re.compile("[0-9a-f]{20}")
# Running jobs do not hold a slot. Bound simultaneous local CLI invocations separately.
_LAUNCHES = threading.Semaphore(6)
_QUERIES = threading.Semaphore(8)
_TERMINAL = {"complete", "failed", "cancelled", "transfer_failed", "refused"}


def _home() -> Path:
    """Keep deployment state and downloaded results outside all workflow uploads."""
    base = Path(os.environ.get("XDG_STATE_HOME", ""))
    if not base.is_absolute():
        base = Path.home() / ".local/state"
    return base / "chemrefine/cloud"


def _private(path: Path) -> None:
    """Only accept user-owned private directories, including during recovery."""
    info = path.lstat()
    if not stat.S_ISDIR(info.st_mode) or info.st_uid != os.geteuid() or info.st_mode & 0o077:
        raise ConfigError("Cloud run directories must be private and owned by this user.")


def _record(path: Path) -> dict[str, Any]:
    """Reject malformed run state without echoing provider data."""
    try:
        data = json.loads(path.read_bytes())
        if not isinstance(data, dict):
            raise ValueError
        return data
    except (OSError, ValueError):
        raise ConfigError(
            "Unreadable cloud run record. Inspect SkyPilot before retrying."
        ) from None


def _ticket(nonce: str, profile: CloudProfile, directory: Path, digest: str) -> str:
    """Bind the preview to one request, source location and CLI configuration selectors."""
    settings = cloud_provider.sky_environment(profile.provider)
    data = json.dumps([nonce, str(directory), digest, settings], sort_keys=True)
    return nonce + hashlib.sha256(data.encode()).hexdigest()[:44]


def preview(name: str, directory: str, workers: int) -> dict[str, Any]:
    """Estimate offline and return a single-use review code. No credentials are tested."""
    profile = get_cloud(name)
    source = io.expand_user_path(directory)
    summary = cloud_plan.plan(profile, source, workers)
    return {
        **summary,
        "profile": profile.model_dump(),
        "directory": str(source),
        "software": profile.image_id or cloud_worker.DEFAULT_SOFTWARE,
        "approval": _ticket(secrets.token_hex(10), profile, source, summary["digest"]),
        "notice": "Estimate only. Startup, storage, network and cleanup may cost more. "
        "Workers are deleted after result collection, including if transfer fails. "
        "Use a dedicated SkyPilot environment. Its credentials can be copied to workers.",
    }


def _run_path(run_id: str) -> Path:
    """Never interpret a provider cluster name or user-supplied path as a run ID."""
    if not _RUN.fullmatch(run_id):
        raise ConfigError("Invalid cloud run ID.")
    path = _home() / run_id
    try:
        _private(path.parent)
        _private(path)
    except OSError:
        raise ConfigError("Unknown or inaccessible cloud run.") from None
    return path


def _state(path: Path, index: int) -> Path:
    """A single writer per worker can publish transitions without a shared JSON lock."""
    return path / f"worker-{index:03d}.json"


def status(run_id: str) -> dict[str, Any]:
    """Inspect a local snapshot without a cloud or credential request."""
    path = _run_path(run_id)
    info = _record(path / "run.json")
    count = info.get("count")
    if type(count) is not int or not 1 <= count <= 256:
        raise ConfigError("Invalid cloud worker count in run record.")
    return {
        **info,
        "run_id": run_id,
        "results": str(path / "results"),
        "stopping": io.file_there(path / "stop"),
        "workers": [_record(_state(path, index)) for index in range(count)],
    }


def recent() -> list[dict[str, Any]]:
    """Return recent deployments, newest first, excluding incomplete local staging."""
    runs = [
        path
        for path, is_dir in io.tree_entries(_home())
        if is_dir and _RUN.fullmatch(path.name) and io.file_there(path / "run.json")
    ]
    return [
        status(path.name)
        for path in sorted(runs, key=lambda p: p.stat().st_mtime, reverse=True)[:20]
    ]


def _spawn(run_id: str, *, cleanup: bool) -> None:
    """Start a detached supervisor with only a verified run ID on its command line."""
    program = (
        "import sys; from chemrefine.cloud_run import supervise; "
        "supervise(sys.argv[1], cleanup=sys.argv[2]=='down')"
    )
    try:
        subprocess.Popen(  # noqa: S603 - fixed module and arguments, never a shell
            [sys.executable, "-P", "-c", program, run_id, "down" if cleanup else "launch"],
            start_new_session=True,
            stdin=subprocess.DEVNULL,
            stdout=subprocess.DEVNULL,
            stderr=subprocess.DEVNULL,
        )
    except OSError:
        raise ConfigError("Cannot start the cloud supervisor. Check the run status.") from None


def launch(name: str, directory: str, workers: int, approve: str) -> dict[str, Any]:
    """Stage the reviewed data once and enqueue a detached, bounded deployment."""
    profile = get_cloud(name)
    source = io.expand_user_path(directory)
    summary = cloud_plan.plan(profile, source, workers)
    run_id = approve[:20]
    if not re.fullmatch("[0-9a-f]{64}", approve) or not secrets.compare_digest(
        approve, _ticket(run_id, profile, source, summary["digest"])
    ):
        raise ConfigError("Review a fresh cloud plan. The approval does not match.")
    if summary["image_required"]:
        raise ConfigError("Select a prepared worker image for the requested engines and devices.")
    if not shutil.which("ssh") or not shutil.which("rsync"):
        raise ConfigError("Install SSH and rsync before launching cloud workers.")
    cloud_provider.check_cloud(profile)
    root = _home()
    path = root / run_id
    with io.user_write(path):
        root.mkdir(mode=0o700, parents=True, exist_ok=True)
        _private(root)
        try:
            path.mkdir(mode=0o700)
        except FileExistsError:
            raise ConfigError(f"Approval already used. Check cloud run {run_id}.") from None
        staged = path / "staged"
        staged.mkdir(mode=0o700)
        cloud_plan.stage(profile, source, workers, staged, summary["digest"])
        for i in range(workers):
            workdir = path / f"inputs-{i:03d}"
            workdir.mkdir(mode=0o700)
            for n in range(i, summary["workflows"], workers):
                (staged / f"{n:06d}").rename(workdir / f"{n:06d}")
            cloud_worker.write_task(profile, workdir, path / f"task-{i:03d}.yaml")
            io.write_user_file(
                _state(path, i),
                json.dumps(
                    {"cluster": f"cr-{run_id}-{i:03d}", "state": "pending", "identity": None}
                ),
            )
        info = {
            "profile": profile.model_dump(),
            "count": workers,
            "created": int(time.time()),
            "estimated_usd": summary["estimated_usd"],
            "sources": summary["sources"],
            "digest": summary["digest"],
        }
        io.write_user_file(path / "run.json", json.dumps(info))
    _spawn(run_id, cleanup=False)
    return status(run_id)


def down(run_id: str) -> dict[str, Any]:
    """Stop new admission and request cleanup, even if the first supervisor died."""
    path = _run_path(run_id)
    io.write_user_file(path / "stop", "stop")
    _spawn(run_id, cleanup=True)
    return status(run_id)


@dataclass
class _Worker:
    """One temporary VM, its explicit identity and an independent result directory."""

    path: Path
    index: int
    profile: CloudProfile
    sky: str
    identity: str | None = None

    @property
    def name(self) -> str:
        """Construct the only permissible target from the private journal path."""
        return f"cr-{self.path.name}-{self.index:03d}"

    def save(self, state: str) -> None:
        """Persist intent before launch and retain identity until teardown is verified."""
        io.write_user_file(
            _state(self.path, self.index),
            json.dumps(
                {
                    "cluster": self.name,
                    "state": state,
                    "identity": self.identity,
                }
            ),
        )

    def command(
        self, *argv: str, timeout: int = 90, capture: bool = False
    ) -> subprocess.CompletedProcess[bytes]:
        """Run fixed noninteractive commands without forwarding provider diagnostics."""
        return subprocess.run(  # noqa: S603 - fixed arguments built below
            argv,
            cwd=self.path,
            env=cloud_provider.sky_environment(self.profile.provider),
            stdin=subprocess.DEVNULL,
            stdout=subprocess.PIPE if capture else subprocess.DEVNULL,
            stderr=subprocess.DEVNULL,
            timeout=timeout,
            check=False,
        )

    def lookup(self) -> str | None:
        """Verify exact name, default workspace, and stable cloud identity before deletion."""
        with _QUERIES:
            result = self.command(
                self.sky,
                "status",
                self.name,
                "--refresh",
                "-o",
                "json",
                "--no-show-managed-jobs",
                "--no-show-services",
                "--no-show-pools",
                capture=True,
            )
        if result.returncode:
            raise ConfigError("Cannot confirm cloud worker identity.")
        rows = json.loads(result.stdout)
        if rows == []:
            return None
        if not isinstance(rows, list) or len(rows) != 1 or not isinstance(rows[0], dict):
            raise ConfigError("Ambiguous cloud worker.")
        row = rows[0]
        identity = row.get("cluster_hash")
        if (
            row.get("name") != self.name
            or row.get("workspace") != "default"
            or not isinstance(identity, str)
            or not identity
            or (self.identity is not None and self.identity != identity)
        ):
            raise ConfigError("Cloud worker identity changed.")
        return identity

    def release(self) -> bool:
        """Never use globs or purge. Confirm disappearance even if down returned zero."""
        if not self.identity:
            return False
        if self.lookup() is None:
            return True
        with _QUERIES:
            self.command(self.sky, "down", "--yes", self.name, timeout=600)
        return self.lookup() is None

    def collect(self) -> bool:
        """Retrieve only ordinary files under assigned job directories, never symlinks."""
        dest = self.path / "results" / f"{self.index:03d}"
        with io.user_write(dest):
            dest.mkdir(parents=True, exist_ok=True)
        with _QUERIES:
            result = self.command(
                "rsync",
                "-rt",
                "--partial",
                "--timeout=120",
                "-e",
                "ssh -o BatchMode=yes -o ConnectTimeout=20",
                "--include=/[0-9][0-9][0-9][0-9][0-9][0-9]/***",
                "--exclude=*",
                f"{self.name}:sky_workdir/",
                f"{dest}/",
                timeout=480,
            )
        return result.returncode == 0

    def monitor(self) -> str:
        """Poll a single submitted job. Never resubmit on a lost response."""
        deadline = time.monotonic() + self.profile.max_minutes * 60 + 120
        while not io.file_there(self.path / "stop"):
            with _QUERIES:
                code = self.command(self.sky, "logs", self.name, "1", "--status").returncode
            if code in (0, 100, 103) or time.monotonic() >= deadline:
                self.save("collecting")
                if not self.collect():
                    return "transfer_failed"
                # Reconstruct the original round-robin assignment from the journal.
                # Missing local inputs must never reduce the required success markers.
                info = _record(self.path / "run.json")
                count, sources = info.get("count"), info.get("sources")
                if type(count) is not int or not 1 <= count <= 256 or not isinstance(sources, list):
                    return "failed"
                expected = range(self.index, len(sources), count)
                dest = self.path / "results" / f"{self.index:03d}"
                ok = bool(expected) and all(
                    io.file_there(dest / f"{n:06d}" / "success") for n in expected
                )
                return "complete" if code == 0 and ok else "failed"
            time.sleep(10)
        return "cancelled"

    def execute(self, cleanup: bool) -> None:
        """Admit once, then always try to release, including failed provisioning."""
        previous = _record(_state(self.path, self.index))
        if previous["state"] in _TERMINAL:
            return
        self.identity = previous["identity"]
        outcome = "cancelled"
        attempted = previous["state"] != "pending"
        try:
            if not attempted and not cleanup:
                with _LAUNCHES:
                    if io.file_there(self.path / "stop"):
                        return
                    if self.lookup() is not None:
                        outcome = "refused"
                        return
                    self.save("launching")
                    attempted = True
                    try:
                        result = self.command(
                            self.sky,
                            "launch",
                            "--workspace",
                            "default",
                            "--yes",
                            "--detach-run",
                            "--down",
                            "-i",
                            "10",
                            "-c",
                            self.name,
                            f"task-{self.index:03d}.yaml",
                            timeout=1800,
                        )
                    finally:
                        # Even a timed-out provider response may have created the worker.
                        self.identity = self.lookup()
                        self.save("submitted")
                    if result.returncode or not self.identity:
                        outcome = "failed"
                        return
                    self.save("running")
                outcome = self.monitor()
        except (OSError, ValueError, subprocess.TimeoutExpired, ChemRefineError):
            outcome = "failed"
        finally:
            if attempted:
                try:
                    if not self.release():
                        outcome = "cleanup_required"
                except (OSError, ValueError, subprocess.TimeoutExpired, ChemRefineError):
                    outcome = "cleanup_required"
            self.save(outcome)


def supervise(run_id: str, *, cleanup: bool) -> None:
    """Only one controller may act on a run. A second invocation never relaunches jobs."""
    path = _run_path(run_id)
    with io.user_write(path), (path / "controller.lock").open("a") as handle:
        try:
            fcntl.flock(handle, fcntl.LOCK_EX | fcntl.LOCK_NB)
        except BlockingIOError:
            return
        data = status(run_id)
        profile = CloudProfile.model_validate(data["profile"])
        if not cleanup:
            with (path / "started").open("x"):
                pass
        try:
            sky = cloud_provider.sky_executable()
        except ConfigError:
            for index, worker in enumerate(data["workers"]):
                if worker["state"] not in _TERMINAL:
                    worker["state"] = (
                        "failed" if worker["state"] == "pending" else "cleanup_required"
                    )
                    io.write_user_file(_state(path, index), json.dumps(worker))
            return
        with ThreadPoolExecutor(max_workers=data["count"]) as pool:
            futures = [
                pool.submit(_Worker(path, i, profile, sky).execute, cleanup)
                for i in range(data["count"])
            ]
            for future in futures:
                future.result()
