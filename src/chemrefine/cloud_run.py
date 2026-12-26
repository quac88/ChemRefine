"""Plan, launch, monitor and release independent, single-node SkyPilot workers.

The supervisor survives the CLI or GUI. Each worker has a separate durable record.
Only fresh approvals can create resources. Recovery can observe, collect and release them.
"""

from __future__ import annotations

import hashlib
import json
import re
import secrets
import shutil
import stat
import subprocess
import tempfile
import threading
import time
from concurrent.futures import ThreadPoolExecutor
from dataclasses import dataclass
from pathlib import Path
from typing import Any

from chemrefine import (
    cloud_controls,
    cloud_plan,
    cloud_provider,
    cloud_worker,
    io,
    paths,
    platforms,
    portable_files,
    remote_wire,
    runtime,
)
from chemrefine.compute import CloudProfile, get_cloud
from chemrefine.errors import ChemRefineError, ConfigError

_RUN = re.compile("[0-9a-f]{20}")
# Running jobs do not hold a slot. Bound simultaneous local CLI invocations separately.
_LAUNCHES = threading.Semaphore(6)
_QUERIES = threading.Semaphore(8)
_TERMINAL = {"complete", "failed", "cancelled", "refused"}
_ACTIVE = {
    "pending",
    "launching",
    "submitted",
    "running",
    "collecting",
    "collected",
    "transfer_failed",
    "recovery_required",
    "cleanup_required",
}
_FAILURES = (OSError, ValueError, subprocess.TimeoutExpired, ChemRefineError)
_IDLE_MINUTES = 10


def _home() -> Path:
    """Keep deployment state and downloaded results outside all workflow uploads."""
    return paths.state_home() / "cloud"


def receipt_root() -> Path:
    """Expose the saved deployment directory for offline discovery."""
    return _home()


def _private(path: Path) -> None:
    """Only accept user-owned private directories, including during recovery."""
    if not portable_files.is_private(path, directory=True):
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
    data = json.dumps(
        [nonce, str(directory), digest, settings, cloud_controls.binding(profile)], sort_keys=True
    )
    return nonce + hashlib.sha256(data.encode()).hexdigest()[:44]


def preview(name: str, directory: str, workers: int) -> dict[str, Any]:
    """Estimate offline and return a single-use review code. No credentials are tested."""
    profile = get_cloud(name)
    source = io.expand_user_path(directory)
    summary = cloud_plan.plan(profile, source, workers)
    return {
        **summary,
        "controls": cloud_controls.assess(profile, workers, summary["estimated_usd"]),
        "reference": cloud_controls.reference(source, summary["files"]),
        "profile": profile.model_dump(),
        "directory": str(source),
        "software": profile.image_id or cloud_worker.DEFAULT_SOFTWARE,
        "approval": _ticket(secrets.token_hex(10), profile, source, summary["digest"]),
        "notice": "Estimate only. Startup, storage, network and cleanup may cost more. "
        "Workers are released after verified collection. If transfer fails, recover immediately. "
        "SkyPilot may delete workers after 10 idle minutes. Availability is not guaranteed. "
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


def _worker_record(path: Path, index: int) -> dict[str, Any]:
    """Reject unknown states and mismatched records before any provider operation."""
    data = _record(_state(path, index))
    state, identity = data.get("state"), data.get("identity")
    if (
        data.get("cluster") != f"cr-{path.name}-{index:03d}"
        or not isinstance(state, str)
        or state not in _ACTIVE | _TERMINAL
        or (
            identity is not None
            and (state == "pending" or not isinstance(identity, str) or not identity.strip())
        )
    ):
        raise ConfigError("Conflicting cloud worker record.")
    return data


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
        "workers": [_worker_record(path, index) for index in range(count)],
    }


def _published(path: Path, *, enforce: bool) -> bool:
    """Incomplete staging never spends. Lost or changed reservations block further admission."""
    manifest = path / "run.json"
    if not enforce:
        return io.file_there(manifest)
    proof = path / "reservation.sha256"
    if not io.file_there(manifest):
        if io.file_there(path / "started") or not io.absent(proof):
            raise ConfigError("A cloud receipt is missing. Review provider usage before launching.")
        return False
    _private(path)
    if (not io.absent(proof) or _record(manifest).get("reserved")) and (
        io.absent(proof)
        or not portable_files.is_private(proof)
        or proof.stat().st_size != 64
        or manifest.is_symlink()
        or proof.read_bytes() != hashlib.sha256(manifest.read_bytes()).hexdigest().encode()
    ):
        raise ConfigError("A cloud reservation changed. Review the original receipt.")
    return True


def recent(*, limit: int | None = 20) -> list[dict[str, Any]]:
    """Return recent deployments, newest first, excluding incomplete local staging."""
    runs = [
        path
        for path, is_dir in io.tree_entries(_home())
        if is_dir and _RUN.fullmatch(path.name) and _published(path, enforce=limit is None)
    ]
    return [
        status(path.name)
        for path in sorted(runs, key=lambda p: p.stat().st_mtime, reverse=True)[:limit]
    ]


def _spawn(run_id: str, *, cleanup: bool, recovery: bool = False) -> None:
    """Start a detached supervisor with only a verified run ID on its command line."""
    program = (
        "import sys; from chemrefine.cloud_run import supervise; "
        "supervise(sys.argv[1], cleanup=sys.argv[2]=='down', recovery=sys.argv[2]=='recover')"
    )
    action = "down" if cleanup else "recover" if recovery else "launch"
    try:
        subprocess.Popen(  # noqa: S603 - fixed module and arguments, never a shell
            [runtime.python(), "-P", "-c", program, run_id, action],
            start_new_session=True,
            stdin=subprocess.DEVNULL,
            stdout=subprocess.DEVNULL,
            stderr=subprocess.DEVNULL,
        )
    except OSError:
        raise ConfigError("Cannot start the cloud supervisor. Check the run status.") from None


def launch(name: str, directory: str, workers: int, approve: str) -> dict[str, Any]:
    """Stage the reviewed data once and enqueue a detached, bounded deployment."""
    platforms.require_posix("Cloud worker management")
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
    cloud_controls.admit(profile, workers, summary["estimated_usd"])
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
            _Worker(path, i, profile, "").save("pending")
        info = {
            "profile": profile.model_dump(),
            "reserved": True,
            "reference": cloud_controls.reference(source, summary["files"]),
            "count": workers,
            "created": int(time.time()),
            "estimated_usd": summary["estimated_usd"],
            "sources": summary["sources"],
            "digest": summary["digest"],
        }
        # Stage privately before contending for capacity. Publish the reservation and
        # only then start a controller. A concurrent policy change invalidates approval.
        with portable_files.directory_lock(root, exclusive=True):
            if not secrets.compare_digest(
                approve, _ticket(run_id, profile, source, summary["digest"])
            ):
                raise ConfigError("Cloud settings changed. Review a new plan.")
            cloud_controls.admit(profile, workers, summary["estimated_usd"])
            data = json.dumps(info).encode()
            io.write_tree_file(
                path / "reservation.sha256", hashlib.sha256(data).hexdigest(), mode=0o600
            )
            io.write_user_file(path / "run.json", data)
    _spawn(run_id, cleanup=False)
    return status(run_id)


def recover(run_id: str) -> dict[str, Any]:
    """Reconnect to known workers without launching or restarting any job or machine."""
    platforms.require_posix("Cloud worker management")
    data = status(run_id)
    if all(worker["state"] in _TERMINAL for worker in data["workers"]):
        return data
    if data["stopping"]:
        raise ConfigError("This run is stopping. Use cloud down to retry explicit cleanup.")
    _spawn(run_id, cleanup=False, recovery=True)
    return data


def down(run_id: str) -> dict[str, Any]:
    """Stop admission and explicitly discard uncollected remote files, even after a crash."""
    platforms.require_posix("Cloud worker management")
    data = status(run_id)
    if all(worker["state"] in _TERMINAL for worker in data["workers"]):
        return data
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
    submitted_at: int | None = None
    result_dir: str | None = None
    collected_state: str | None = None
    evidence: str | None = None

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
                    "updated_at": int(time.time()),
                    "submitted_at": self.submitted_at,
                    "result_dir": self.result_dir,
                    "collected_state": self.collected_state,
                    **({"result_sha256": self.evidence} if self.evidence is not None else {}),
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

    def lookup(self, *, running: bool = False) -> str | None:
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
            or not identity.strip()
            or (self.identity is not None and self.identity != identity)
            or (running and row.get("status") != "UP")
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

    def _assignment(self) -> range:
        """Reconstruct exactly the nonempty job set assigned at initial staging."""
        info = _record(self.path / "run.json")
        count, sources = info.get("count"), info.get("sources")
        if (
            type(count) is not int
            or not 0 <= self.index < count <= 256
            or not isinstance(sources, list)
            or not count <= len(sources) <= 1000
        ):
            raise ConfigError("Invalid recorded cloud workflow assignment.")
        return range(self.index, len(sources), count)

    def _verified(self, root: Path) -> bool:
        """Check each job's exit code and success marker before publishing or deleting."""
        _private(root)
        successful = True
        for n in self._assignment():
            job = root / f"{n:06d}"
            record = job / "status"
            if not stat.S_ISDIR(job.lstat().st_mode):
                raise ConfigError("Invalid collected job directory.")
            info = record.lstat()
            if not stat.S_ISREG(info.st_mode) or info.st_size > 4:
                raise ConfigError("Invalid collected job status file.")
            raw = record.read_bytes()
            if not re.fullmatch(rb"[0-9]{1,3}\n", raw) or int(raw) > 255:
                raise ConfigError("Invalid collected job exit code.")
            if int(raw) == 0:
                marker = (job / "success").lstat()
                if not stat.S_ISREG(marker.st_mode) or marker.st_size:
                    raise ConfigError("Invalid collected success marker.")
            else:
                successful = False
        return successful

    def collect(self, code: int) -> str:
        """Retrieve into a private attempt and publish only a fully verified transfer."""
        self.save("collecting")
        try:
            if not self.identity or self.lookup(running=True) is None:
                return "recovery_required"
            root = self.path / "results"
            with io.user_write(root):
                root.mkdir(mode=0o700, exist_ok=True)
                # Older runs used a 0755 results directory inside a private run tree.
                if not stat.S_ISDIR(root.lstat().st_mode):
                    raise ConfigError("Invalid cloud result directory.")
                stage = Path(tempfile.mkdtemp(prefix=f".transfer-{self.index:03d}-", dir=root))
            with _QUERIES:
                result = self.command(
                    "rsync",
                    "-rt",
                    "--partial",
                    "--timeout=120",
                    "-e",
                    "ssh -o BatchMode=yes -o ConnectTimeout=20",
                    *(f"--include=/{n:06d}/***" for n in self._assignment()),
                    "--exclude=*",
                    f"{self.name}:sky_workdir/",
                    f"{stage}/",
                    timeout=480,
                )
            if result.returncode:
                return "transfer_failed"
            ok = self._verified(stage)
            if ok and _record(self.path / "run.json").get("reference"):
                cloud_controls.measurement(stage)
            evidence = remote_wire.pack(stage)
            outcome = "complete" if ok and code == 0 else "failed"
            dest = root / f"{self.index:03d}"
            if dest.is_symlink() or not io.absent(dest):
                dest = root / f"{self.index:03d}-{secrets.token_hex(8)}"
            with io.user_write(dest):
                stage.rename(dest)
                io.write_tree_file(
                    self.path / ("result-" + dest.name + ".sha256"), evidence, mode=0o600
                )
            self.evidence = evidence
            self.result_dir = dest.name
            self.collected_state = outcome
            # A controller may die between receiving the last byte and teardown.
            self.save("collected")
            return outcome
        except _FAILURES:
            return "transfer_failed"

    def monitor(self) -> str:
        """Poll job 1 within the original deadline. Never infer completion from silence."""
        reference = self.submitted_at or _record(self.path / "run.json").get("created")
        if type(reference) is not int:
            return "recovery_required"
        elapsed = max(0, time.time() - reference)
        remaining = max(0, self.profile.max_minutes * 60 + 120 - elapsed)
        deadline = time.monotonic() + remaining
        while not io.file_there(self.path / "stop"):
            with _QUERIES:
                code = self.command(self.sky, "logs", self.name, "1", "--status").returncode
            if code in (0, 100, 103):
                return self.collect(code)
            if time.monotonic() >= deadline:
                return "recovery_required"
            time.sleep(10)
        return "cancelled"

    def _admit(self) -> str:
        """Submit once, journaling both intent and any identity found after a lost response."""
        with _LAUNCHES:
            if io.file_there(self.path / "stop"):
                return "cancelled"
            if self.lookup() is not None:
                return "refused"
            self.save("launching")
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
                    str(_IDLE_MINUTES),
                    "-c",
                    self.name,
                    f"task-{self.index:03d}.yaml",
                    timeout=1800,
                )
            finally:
                self.identity = self.lookup()
                self.submitted_at = int(time.time())
                self.save("submitted")
            if not self.identity:
                return "cleanup_required"
            # Even a non-zero launch response can follow acceptance. Never
            # discard a worker that might already have produced results.
            return "recovery_required" if result.returncode else "running"

    def _reattach(self) -> str:
        """Resume observation of an already-submitted worker without repeating work."""
        if not self.identity:
            return "cleanup_required"
        if self.collected_state is not None:
            if (
                self.collected_state not in ("complete", "failed")
                or not isinstance(self.result_dir, str)
                or not re.fullmatch(rf"{self.index:03d}(?:-[0-9a-f]{{16}})?", self.result_dir)
            ):
                return "recovery_required"
            root = self.path / "results"
            if root.is_symlink():
                return "recovery_required"
            ok = self._verified(root / self.result_dir)
            digest = self.path / ("result-" + self.result_dir + ".sha256")
            if self.evidence is not None or not io.absent(digest):
                if not io.file_there(digest) or digest.is_symlink() or digest.stat().st_size != 64:
                    return "recovery_required"
                expected = digest.read_text("ascii")
                if (
                    self.evidence is not None and self.evidence != expected
                ) or expected != remote_wire.pack(root / self.result_dir):
                    return "recovery_required"
            if self.collected_state == "complete" and not ok:
                return "recovery_required"
            return self.collected_state
        if self.lookup(running=True) is None:
            return "recovery_required"
        return "running"

    def execute(self, cleanup: bool, recovery: bool = False) -> None:
        """Admit only in launch mode. Retain uncertain or uncollected work for recovery."""
        previous = _worker_record(self.path, self.index)
        if previous["state"] in _TERMINAL:
            return
        self.identity = previous.get("identity")
        self.submitted_at = previous.get("submitted_at")
        self.result_dir = previous.get("result_dir")
        self.collected_state = previous.get("collected_state")
        self.evidence = previous.get("result_sha256")
        pending = previous["state"] == "pending"
        stopping = cleanup or io.file_there(self.path / "stop")
        if pending and (stopping or recovery):
            self.save("cancelled")
            return
        outcome = "cancelled"
        if not stopping:
            try:
                outcome = self._admit() if pending else self._reattach()
            except _FAILURES:
                outcome = (
                    "cleanup_required" if pending and not self.identity else "recovery_required"
                )
            if outcome == "running":
                try:
                    self.save("running")
                    outcome = self.monitor()
                except _FAILURES:
                    outcome = "recovery_required"

        if outcome in ("transfer_failed", "recovery_required") and io.file_there(
            self.path / "stop"
        ):
            outcome = "cancelled"
        if outcome == "cancelled" and pending and self.identity is None:
            self.save("cancelled")
            return
        if outcome in ("complete", "failed", "cancelled"):
            try:
                if not self.release():
                    outcome = "cleanup_required"
            except _FAILURES:
                outcome = "cleanup_required"
        self.save(outcome)


def supervise(run_id: str, *, cleanup: bool, recovery: bool = False) -> None:
    """Only one controller may act on a run. A second invocation never relaunches jobs."""
    platforms.require_posix("Cloud worker management")
    path = _run_path(run_id)
    with io.user_write(path), (path / "controller.lock").open("a") as handle:
        try:
            portable_files.lock(handle.fileno(), blocking=False)
        except BlockingIOError:
            return
        data = status(run_id)
        profile = CloudProfile.model_validate(data["profile"])
        if not cleanup and not recovery:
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
                    worker["updated_at"] = int(time.time())
                    io.write_user_file(_state(path, index), json.dumps(worker))
            return
        with ThreadPoolExecutor(max_workers=data["count"]) as pool:
            futures = [
                pool.submit(_Worker(path, i, profile, sky).execute, cleanup, recovery)
                for i in range(data["count"])
            ]
            for future in futures:
                future.result()
