"""Lightweight Slurm login endpoint. Only an allocated batch process executes workflows."""

from __future__ import annotations

import os
import re
import shlex
import subprocess
import sys
from pathlib import Path
from typing import BinaryIO

from chemrefine import __version__, io, remote_worker, runtime
from chemrefine import remote_wire as wire
from chemrefine.cluster import JobID, Reply, Request
from chemrefine.errors import ConfigError


class _Identity(wire.Record):
    """The scheduler ID must remain associated with this run's unique name."""

    job_id: JobID


def _name(request: Request) -> str:
    """Bind scheduler operations to a unique job, even if Slurm reuses numeric IDs."""
    return "cr-" + request.ticket.run_id + "-" + request.ticket.nonce[:8]


def _scheduler(args: list[str], *, script: bytes | None = None, cwd: Path | None = None) -> str:
    """Send fixed Slurm options, excluding inherited sbatch defaults and script hooks."""
    result = subprocess.run(  # noqa: S603 - fixed scheduler commands with validated arguments
        args,
        input=script or b"",
        cwd=cwd,
        stdout=subprocess.PIPE,
        stderr=subprocess.DEVNULL,
        env={
            key: value
            for key, value in os.environ.items()
            if not key.startswith(("SBATCH_", "SQUEUE_", "SCANCEL_", "SACCT_", "SINFO_"))
            and key not in {"SLURM_CLUSTERS", "SLURM_EXPORT_ENV", "SLURM_HINT"}
        },
        timeout=60,
        check=False,
    )
    if result.returncode:
        raise ConfigError("Slurm command did not complete.")
    return result.stdout.decode("ascii").strip()


def _submit(root: Path, request: Request, source: BinaryIO) -> Reply:
    """Save an immutable claim before submission. Only sbatch can start the supervisor."""
    wire.unpack(source, root / "work", request.ticket.payload)
    wire.save(root / "ticket.json", request.ticket)
    wire.save(root / "submission.json", request)
    job = request.allocation
    args = [
        "sbatch",
        "--parsable",
        "--no-requeue",
        "--nodes=1",
        "--ntasks=1",
        "--output=scheduler-%j.log",
        f"--job-name={_name(request)}",
        f"--partition={job.partition}",
        f"--time={job.minutes}",
        f"--cpus-per-task={job.cpus}",
        f"--mem={job.memory_gb}G",
    ]
    if job.account:
        args.append(f"--account={job.account}")
    if job.gpus:
        args.append(f"--gres=gpu:{job.gpus}")
    python = shlex.quote(sys.executable)
    script = (
        "#!/bin/bash\nset -eu\numask 077\n"
        f"exec {python} -I -B -m chemrefine.cluster_worker allocated\n"
    )
    try:
        output = _scheduler(args, script=script.encode(), cwd=root)
    except ConfigError:
        reply = Reply(ticket=request.ticket, state="failed", reason="rejected")
        wire.save(root / "rejection.json", reply)
        return reply
    # sbatch --parsable may suffix the ID with the cluster name.
    job_id = _Identity(job_id=output.partition(";")[0])
    wire.save(root / "job.json", job_id)
    return Reply(ticket=request.ticket, state="queued", job_id=job_id.job_id)


def allocated() -> None:
    """Accept only the intended Slurm job before running the existing one-shot supervisor."""
    root = Path.cwd()
    submission = wire.load(root / "submission.json", Request)
    job = _Identity(job_id=os.environ.get("SLURM_JOB_ID", ""))
    if (
        submission.version != __version__
        or submission.ticket.run_id != root.name
        or submission.ticket != wire.load(root / "ticket.json", wire.Ticket)
        or os.environ.get("SLURM_JOB_NAME") != _name(submission)
        or os.environ.get("SLURM_CPUS_PER_TASK") != str(submission.allocation.cpus)
        or os.environ.get("SLURM_JOB_PARTITION") != submission.allocation.partition
        or not os.environ.get("SLURM_JOB_NODELIST")
        or os.environ.get("SLURM_JOB_NUM_NODES", "1") != "1"
        or (
            submission.allocation.account
            and os.environ.get("SLURM_JOB_ACCOUNT", submission.allocation.account)
            != submission.allocation.account
        )
        or int(os.environ.get("SLURM_GPUS_ON_NODE") or submission.allocation.gpus)
        < submission.allocation.gpus
        or (not io.absent(root / "job.json") and wire.load(root / "job.json", _Identity) != job)
    ):
        raise ConfigError("The Slurm allocation does not match the reviewed job.")
    # A fast start can race the SSH process saving sbatch's acknowledgement.
    wire.save(root / "allocated.json", job)
    remote_worker.supervise()


def _accounting(request: Request, job_id: str | None) -> Reply:
    """A job disappearing from squeue is not evidence that it succeeded."""
    unknown = Reply(ticket=request.ticket, state="unknown", job_id=job_id, reason="unconfirmed")
    if not job_id:
        return unknown
    try:
        rows = _scheduler(
            [
                "sacct",
                "-X",
                "-n",
                "-P",
                f"--jobs={job_id}",
                "--format=JobIDRaw,JobName%48,State",
            ]
        )
    except (ConfigError, OSError, subprocess.TimeoutExpired):
        return unknown
    for row in rows.splitlines():
        match = row.split("|")
        if len(match) != 3 or match[:2] != [job_id, _name(request)]:
            continue
        state = match[2].split(" ", 1)[0].rstrip("+")
        if state == "CANCELLED":
            return Reply(ticket=request.ticket, state="cancelled", job_id=job_id)
        if state in {
            "FAILED",
            "NODE_FAIL",
            "OUT_OF_MEMORY",
            "PREEMPTED",
            "TIMEOUT",
            "DEADLINE",
            "BOOT_FAIL",
        }:
            return Reply(ticket=request.ticket, state="failed", job_id=job_id, reason="interrupted")
    return unknown


def _inspect(root: Path, request: Request) -> Reply:
    """Use authenticated receipts and the current user's *live* job name before cancelling."""
    saved = wire.load(root / "submission.json", Request)
    if saved != request.model_copy(update={"action": "launch"}):
        raise ConfigError("The remote Slurm receipt did not match this run.")
    if not io.absent(root / "rejection.json"):
        return wire.load(root / "rejection.json", Reply)
    job_id = None
    for name in ("job.json", "allocated.json"):
        if not io.absent(root / name):
            found = wire.load(root / name, _Identity).job_id
            if job_id and job_id != found:
                raise ConfigError("Conflicting worker and scheduler job IDs.")
            job_id = found
    if not io.absent(root / "finished.json"):
        finished = wire.load(root / "finished.json", wire.Receipt)
        if finished.ticket != request.ticket or not finished.checksum or not job_id:
            raise ConfigError("Invalid Slurm completion receipt.")
        return Reply(
            ticket=request.ticket, state=finished.state, job_id=job_id, checksum=finished.checksum
        )
    name_filter = f"--name={_name(request)}"
    rows = _scheduler(["squeue", "--me", "--noheader", name_filter, "--format=%i|%j|%T"])
    if not rows:
        return _accounting(request, job_id)
    # If a disconnect lost the initial job ID, the private ticket and scheduler
    # name can recover it. Multiple matches or conflicting IDs are not safe.
    match = re.fullmatch(r"([1-9][0-9]{0,18})\|" + re.escape(_name(request)) + r"\|([A-Z_]+)", rows)
    if not match or (job_id and job_id != match[1]):
        raise ConfigError("Cannot identify a unique active Slurm job.")
    if not job_id:
        job_id = match[1]
        wire.save(root / "job.json", _Identity(job_id=job_id))
    state = match[2]
    if request.action == "cancel":
        _scheduler(["scancel", "--me", name_filter, job_id])
        return Reply(ticket=request.ticket, state="cancelling", job_id=job_id)
    return Reply(
        ticket=request.ticket,
        state="queued" if state in {"PENDING", "CONFIGURING"} else "running",
        job_id=job_id,
    )


def serve() -> None:
    """Accept one request from a trusted SSH connection; never run a calculation on login."""
    source, destination = sys.stdin.buffer, sys.stdout.buffer
    request = wire.read(source, Request)
    if request.version != __version__:
        raise ConfigError("Install the matching ChemRefine worker on the cluster.")
    start = request.action == "launch"
    root = wire.directory("cluster-worker", request.ticket.run_id, create=start)
    with io.user_write(root):
        result = _submit(root, request, source) if start else _inspect(root, request)
    destination.write(wire.line(result))
    if result.checksum:
        wire.pack(root / "work", destination)


def main() -> None:
    """Use the exact worker interpreter launched through SSH and a private creation mode."""
    os.umask(0o077)
    os.environ.pop("CHEMREFINE_PYTHON", None)
    runtime.require_execution()
    if sys.argv[1:] == ["allocated"]:
        allocated()
    else:
        serve()


if __name__ == "__main__":
    main()
