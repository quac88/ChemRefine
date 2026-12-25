"""Plan, approve and monitor private batches across existing and elastic workers.

A pool never provisions from a bare name. Every launch must re-create the approved
plan. Child receipts are committed before submission and recovery cannot issue
another launch. Each assignment has an independent result tree.
"""

from __future__ import annotations

import hashlib
import json
import re
import secrets
import shutil
import subprocess
import time
from concurrent.futures import ThreadPoolExecutor
from dataclasses import dataclass
from pathlib import Path
from typing import Any

from chemrefine import (
    cloud_plan,
    cloud_provider,
    cloud_run,
    compute,
    io,
    platforms,
    pool_store,
    portable_files,
    remote,
    remote_wire,
    runtime,
    slurm,
)
from chemrefine.config import load_config
from chemrefine.errors import ChemRefineError, ConfigError
from chemrefine.execution_history import history
from chemrefine.pool_policy import ComputePolicy, Offer, PoolMember, compare
from chemrefine.pool_store import read, write
from chemrefine.resources import ComputeResource

_ID = re.compile("[0-9a-f]{20}")
_END = {"complete", "failed", "cancelled"}
_STATES = _END | {"pending", "submitting", "running", "recovery_required"}


def _hash(value: object) -> str:
    """Fingerprint the actual plan, including non-exportable selectors through digests."""
    return hashlib.sha256(json.dumps(value, sort_keys=True, allow_nan=False).encode()).hexdigest()


def _binding(name: str) -> str:
    """Detect changes to a worker, SSH alias, rate, image or cloud CLI selectors."""
    resource = compute.get_resource(name)
    if resource.kind == "elastic":
        profile = compute.get_cloud(name)
        return _hash([profile.model_dump(), cloud_provider.sky_environment(profile.provider)])
    return _hash([compute.get_target(name).model_dump(), resource.model_dump()])


@dataclass(frozen=True)
class _Candidate:
    """A validated batch for one destination. Hosts with identical limits can share staging."""

    offer: Offer
    source: ComputeResource | compute.CloudProfile
    review: dict[str, Any]
    binding: str


def _candidate(
    member: PoolMember,
    policy: ComputePolicy,
    directory: Path,
    cache: dict[ComputeResource, dict[str, Any]],
) -> _Candidate:
    """Require every workflow to fit before putting a resource in the candidate set."""
    name = member.profile
    binding = _binding(name)
    resource = compute.get_resource(name)
    if resource.kind == "elastic":
        if not policy.allow_cloud or member.hourly_usd:
            raise ConfigError("Cloud deployment is disabled or the rate is ambiguous.")
        profile = compute.get_cloud(name)
        plan = cloud_plan.plan(profile, directory, 1)
        if plan["image_required"]:
            raise ConfigError("A prepared image is required for this batch.")
        offer = Offer(
            member,
            profile.cpus,
            profile.gpus,
            profile.max_workers,
            profile.max_minutes,
            profile.hourly_usd,
            profile.budget_usd,
            plan["grace_minutes"],
        )
        return _Candidate(offer, profile, plan, binding)
    if resource.kind == "cluster" or (
        resource.route == "remote" and remote.scheduler_host(compute.get_target(name).host or "")
    ):
        raise ConfigError("Remote Slurm targets require an explicit scheduler review.")
    if resource.kind == "slurm" and not (slurm.sbatch_available() and slurm.scheduler_reachable()):
        raise ConfigError("Slurm requires both sbatch and squeue on PATH.")
    # A pool cannot reserve unknown GPU slots. A named profile can declare them.
    cpus = min(policy.max_cpus, resource.cpus)
    gpus = min(policy.max_gpus, resource.gpus or 0)
    shape = ComputeResource(name="worker", kind=resource.kind, cpus=cpus, gpus=gpus)
    if shape not in cache:
        cache[shape] = cloud_plan.transport_plan(shape, directory)
    return _Candidate(Offer(member, cpus, gpus), shape, cache[shape], binding)


def _plan(
    name: str, source: Path, workers: int | None
) -> tuple[dict[str, Any], dict[str, _Candidate]]:
    """Rank eligible schedules. Only selected profiles may receive workflow data."""
    pool = pool_store.load(name)
    candidates = {}
    skipped = []
    cache: dict[ComputeResource, dict[str, Any]] = {}
    addresses = set()
    for member in pool.members:
        try:
            item = _candidate(member, pool.policy, source, cache)
        except ChemRefineError as exc:
            skipped.append({"profile": member.profile, "reason": str(exc)})
            continue
        if isinstance(item.source, ComputeResource):
            alias = compute.get_target(member.profile).host
            address = alias.casefold() if alias else item.source.kind
            if address in addresses:
                raise ConfigError("A destination appears twice. Check the saved profiles.")
            addresses.add(address)
        candidates[member.profile] = item
    if not candidates:
        raise ConfigError("No eligible resource. " + skipped[0]["reason"])
    review = next(iter(candidates.values())).review
    n = review["workflows"]
    offers = [c.offer for c in candidates.values()]
    choices = compare(offers, pool.policy, n, workers)
    selected = choices[pool.policy.strategy]
    alternative = "time" if pool.policy.strategy == "cost" else "cost"
    other = choices[alternative]
    groups = []
    start = 0
    notes = set()
    for group in selected:
        profile = group.offer.member.profile
        item = candidates[profile]
        if item.review["sources"] != review["sources"]:
            raise ConfigError("Batch changed during review. Check the source folders.")
        notes.update(item.review["normalizations"])
        groups.append(
            {
                "profile": profile,
                "kind": item.source.kind,
                "provider": item.source.provider,
                "region": item.source.region,
                "accelerator": item.source.accelerator,
                "sources": review["sources"][start : start + group.jobs],
                "workers": group.workers,
                "jobs": group.jobs,
                "first": start,
                "forecast_minutes": group.finish,
                "estimated_usd": group.cents / 100,
                "cpus": group.offer.cpus,
                "gpus": group.offer.gpus,
                "binding": item.binding,
                "source_digest": item.review["digest"],
            }
        )
        start += group.jobs
    horizon = max(
        max(
            g.finish, g.offer.member.startup_minutes + g.offer.runtime_limit + g.offer.grace_minutes
        )
        for g in selected
    )
    if horizon > 10080:
        raise ConfigError("Batch reservation exceeds one week.")
    plan = {
        "name": name,
        "comparison": {
            "strategy": alternative,
            "workers": sum(item.workers for item in other),
            "forecast_minutes": max(item.finish for item in other),
            "estimated_usd": sum(item.cents for item in other) / 100,
        },
        "directory": str(source),
        "strategy": pool.policy.strategy,
        "workflows": n,
        "workers": sum(g.workers for g in selected),
        "cpus": sum(g.offer.cpus * g.workers for g in selected),
        "gpus": sum(g.offer.gpus * g.workers for g in selected),
        "forecast_minutes": max(g.finish for g in selected),
        "max_minutes": horizon,
        "estimated_usd": sum(g.cents for g in selected) / 100,
        "assignments": groups,
        "sources": review["sources"],
        "files": review["files"],
        "normalizations": sorted(notes),
        "skipped": skipped,
    }
    plan["digest"] = _hash([pool.model_dump(), workers, plan])
    return plan, candidates


def _ticket(nonce: str, digest: str) -> str:
    """A unique directory claim consumes this approval exactly once."""
    return nonce + _hash([nonce, digest])[:44]


def preview(name: str, directory: str, workers: int | None = None) -> dict[str, Any]:
    """Plan a full batch offline. An optional worker count tightens the pool ceiling."""
    plan, _ = _plan(name, io.expand_user_path(directory), workers)
    return {**plan, "approval": _ticket(secrets.token_hex(10), plan["digest"])}


def _spawn(run_id: str, recovery: bool) -> None:
    """Keep the local controller independent of the GUI or terminal."""
    program = (
        "import sys; from chemrefine.pool import supervise; "
        "supervise(sys.argv[1],sys.argv[2]=='recover')"
    )
    try:
        subprocess.Popen(  # noqa: S603 - fixed Python entry point, opaque local identifier
            [runtime.python(), "-P", "-c", program, run_id, "recover" if recovery else "launch"],
            start_new_session=True,
            stdin=subprocess.DEVNULL,
            stdout=subprocess.DEVNULL,
            stderr=subprocess.DEVNULL,
        )
    except OSError:
        raise ConfigError(f"Could not start the controller. Inspect pool run {run_id}.") from None


def _stage(path: Path, plan: dict[str, Any], candidates: dict[str, _Candidate]) -> None:
    """Stage once per worker shape, then partition the reviewed inputs without duplication."""
    source = Path(plan["directory"])
    snapshots: dict[str, Path] = {}
    for index, group in enumerate(plan["assignments"]):
        item = candidates[group["profile"]]
        digest = item.review["digest"]
        if digest not in snapshots:
            snapshots[digest] = stage = path / f"snapshot-{index:03d}"
            with io.user_write(stage):
                stage.mkdir(mode=0o700)
            if isinstance(item.source, compute.CloudProfile):
                cloud_plan.stage(item.source, source, 1, stage, digest)
            else:
                cloud_plan.transport_stage(item.source, source, stage, digest)
        folder = path / f"group-{index:03d}"
        with io.user_write(folder):
            folder.mkdir(mode=0o700)
            for job in range(group["first"], group["first"] + group["jobs"]):
                (snapshots[digest] / f"{job:06d}").rename(folder / f"{job:06d}")
        name = group["profile"]
        if group["kind"] == "elastic":
            approval = cloud_run.preview(name, str(folder), group["workers"])["approval"]
        elif group["kind"] in ("ssh", "cloud"):
            approval = remote.preview(name, str(folder))["approval"]
        else:
            approval = None
            group["inputs"] = [
                remote_wire.pack(folder / f"{n:06d}")
                for n in range(group["first"], group["first"] + group["jobs"])
            ]
        if _binding(name) != group["binding"]:
            raise ConfigError("The selected resource changed. Review a fresh plan.")
        group["approval"] = approval
        write(
            path / f"group-{index:03d}.json",
            {
                "profile": name,
                "jobs": group["jobs"],
                "state": "pending",
                "child_id": approval[:20] if approval else None,
                "results": str(folder) if not approval else None,
                "finished": 0,
            },
        )
    for stage in snapshots.values():
        with io.user_write(stage):
            shutil.rmtree(stage)


def launch(name: str, directory: str, workers: int | None, approve: str) -> dict[str, Any]:
    """Consume one reviewed plan and commit the child identities before starting anything."""
    platforms.require_posix("Pool execution")
    plan, candidates = _plan(name, io.expand_user_path(directory), workers)
    run_id = approve[:20]
    if not re.fullmatch("[a-f0-9]{64}", approve) or not secrets.compare_digest(
        approve, _ticket(run_id, plan["digest"])
    ):
        raise ConfigError("Approval does not match the pool, inputs or resources. Review again.")
    root = pool_store.state_root()
    path = root / run_id
    with io.user_write(path):
        root.mkdir(mode=0o700, parents=True, exist_ok=True)
        pool_store.check_directory(root)
        try:
            path.mkdir(mode=0o700)
        except FileExistsError:
            raise ConfigError(f"Approval already used. Inspect run {run_id}.") from None
        _stage(path, plan, candidates)
        record = {**plan, "run_id": run_id, "created": int(time.time())}
        write(path / "run.json", {**record, "receipt": _hash(record)})
    _spawn(run_id, False)
    return status(run_id)


def _record(path: Path) -> dict[str, Any]:
    """Require an intact plan identity before inspecting or recovering work."""
    plan = read(path / "run.json")
    receipt = plan.pop("receipt", None)
    if (
        receipt != _hash(plan)
        or plan.get("run_id") != path.name
        or not isinstance(plan.get("assignments"), list)
        or not 1 <= len(plan["assignments"]) <= 256
    ):
        raise ConfigError("Invalid pool run record.")
    return plan


def _group(path: Path, index: int, assignment: dict[str, Any]) -> dict[str, Any]:
    """Never follow an unrelated child receipt after a controller interruption."""
    group = read(path / f"group-{index:03d}.json")
    approval = assignment["approval"]
    if (
        group.get("profile") != assignment["profile"]
        or group.get("jobs") != assignment["jobs"]
        or not isinstance(group.get("state"), str)
        or group.get("state") not in _STATES
        or group.get("child_id") != (approval[:20] if approval else None)
    ):
        raise ConfigError("Conflicting pool assignment record.")
    return group


def _aggregate(states: list[str]) -> str:
    """An unresolved job holds its reservation until positive terminal evidence."""
    if all(state == "pending" for state in states):
        return "pending"
    if "recovery_required" in states:
        return "recovery_required"
    if any(state not in _END for state in states):
        return "running"
    if "failed" in states:
        return "failed"
    return "cancelled" if "cancelled" in states else "complete"


def status(run_id: str) -> dict[str, Any]:
    """Read only local records, including child controller updates."""
    path = pool_store.run_path(run_id)
    plan = _record(path)
    groups = []
    for i, a in enumerate(plan["assignments"]):
        group = _group(path, i, a)
        group["sources"] = a["sources"]
        if group["child_id"] and group["state"] == "running":
            try:
                if a["kind"] == "elastic":
                    child = cloud_run.status(group["child_id"])
                    states = [w["state"] for w in child["workers"]]
                    # Each temporary worker owns every Nth job. Count only
                    # verified transfers, including jobs that returned an error.
                    group["finished"] = sum(
                        len(range(index, group["jobs"], len(states)))
                        for index, worker in enumerate(child["workers"])
                        if worker["state"] == "complete" or worker.get("collected_state")
                    )
                    group["state"] = _aggregate(
                        [
                            "failed"
                            if state == "refused"
                            else "recovery_required"
                            if state in ("transfer_failed", "cleanup_required")
                            else state
                            for state in states
                        ]
                    )
                else:
                    child = remote.status(group["child_id"])
                    if child["state"] in ("complete", "failed"):
                        group["finished"] = group["jobs"]
                    group["state"] = (
                        child["state"]
                        if child["state"] in _END
                        else ("running" if child["state"] == "running" else "recovery_required")
                    )
                group["results"] = child["results"]
            except ChemRefineError:
                group["state"] = "recovery_required"
        groups.append(group)
    return {
        "run_id": run_id,
        "name": plan["name"],
        "created": plan["created"],
        "state": _aggregate([g["state"] for g in groups]),
        "results": str(path),
        "workflows": plan["workflows"],
        "stopping": io.file_there(path / "stop"),
        "sources": plan["sources"],
        "groups": groups,
    }


def recent() -> list[dict[str, Any]]:
    """List up to twenty recent pool runs without consulting remote systems."""
    rows = [
        p
        for p, is_dir in io.tree_entries(pool_store.state_root())
        if is_dir and _ID.fullmatch(p.name) and io.file_there(p / "run.json")
    ]
    return [
        status(p.name) for p in sorted(rows, key=lambda p: p.stat().st_mtime, reverse=True)[:20]
    ]


def _run_direct(folder: Path, profile: str) -> str:
    """Launch one ordinary local or Slurm driver, preserving its native execution journal."""
    with io.user_write(folder), (folder / "driver.log").open("xb") as out:
        subprocess.run(  # noqa: S603 - closed CLI options and reviewed worker alias
            [
                runtime.python(),
                "-P",
                "-m",
                "chemrefine",
                "run",
                "--compute",
                profile,
                "--",
                "input.yaml",
            ],
            cwd=folder,
            stdout=out,
            stderr=subprocess.STDOUT,
            stdin=subprocess.DEVNULL,
            check=False,
        )
    return _direct_result(folder)


def _direct_result(folder: Path) -> str:
    """Never infer success or release a shared hold from the absence of a driver."""
    data = history(load_config(folder / "input.yaml"))
    if not data["pending"] and data["runs"]:
        state = data["runs"][0]["status"]
        if state in ("completed", "failed"):
            return "complete" if state == "completed" else "failed"
    return "recovery_required"


def _execute(path: Path, index: int, assignment: dict[str, Any], recovering: bool) -> None:
    """Claim an assignment once. Recovery observes existing IDs only."""
    group = _group(path, index, assignment)
    if group["state"] in _END:
        return
    record = path / f"group-{index:03d}.json"
    folder = path / f"group-{index:03d}"
    name = assignment["profile"]
    fresh = group["state"] == "pending"
    if fresh and (recovering or io.file_there(path / "stop")):
        write(record, {**group, "state": "cancelled"})
        return
    try:
        if fresh and _binding(name) != assignment["binding"]:
            write(record, {**group, "state": "failed"})
            return
        child = group["child_id"]
        group["state"] = "submitting" if child and fresh else "running"
        write(record, group)
        if child:
            if assignment["kind"] == "elastic":
                if fresh:
                    cloud_run.launch(
                        name, str(folder), assignment["workers"], assignment["approval"]
                    )
                else:
                    cloud_run.recover(child)
            else:
                if fresh:
                    remote.launch(name, str(folder), assignment["approval"])
            group["state"] = "running"
            write(record, group)
            if assignment["kind"] != "elastic":
                remote.wait(child)
            return
        state = "complete"
        for n in range(assignment["jobs"]):
            job = folder / f"{assignment['first'] + n:06d}"
            if (fresh and io.file_there(path / "stop")) or (
                recovering and not io.file_there(job / "driver.log")
            ):
                if state == "complete":
                    state = "cancelled"
                break
            if fresh and (
                _binding(name) != assignment["binding"]
                or remote_wire.pack(job) != assignment["inputs"][n]
            ):
                state = "failed"
                break
            current = _run_direct(job, name) if fresh else _direct_result(job)
            if current == "recovery_required":
                state = current
                break
            group["finished"] = n + 1
            if current == "failed":
                state = current
            write(record, group)
        group["state"] = state
    except (OSError, ChemRefineError, ValueError):
        group["state"] = "recovery_required"
    write(record, group)


def supervise(run_id: str, recovering: bool) -> None:
    """One detached controller per batch. A second controller cannot duplicate work."""
    platforms.require_posix("Pool execution")
    path = pool_store.run_path(run_id)
    with io.user_write(path), (path / "controller.lock").open("a") as lock:
        try:
            portable_files.lock(lock.fileno(), blocking=False)
        except BlockingIOError:
            return
        plan = _record(path)
        if not recovering:
            with (path / "started").open("x"):
                pass
        groups = plan["assignments"]
        with ThreadPoolExecutor(max_workers=len(groups)) as pool:
            futures = [pool.submit(_execute, path, i, a, recovering) for i, a in enumerate(groups)]
            for future in futures:
                future.result()


def recover(run_id: str) -> dict[str, Any]:
    """Reattach to workers and reconcile local journals without starting new jobs."""
    platforms.require_posix("Pool execution")
    data = status(run_id)
    if data["state"] not in _END:
        _spawn(run_id, True)
    return data


def stop(run_id: str) -> dict[str, Any]:
    """Stop admitting new assignments. Already submitted work drains normally."""
    platforms.require_posix("Pool execution")
    path = pool_store.run_path(run_id)
    if status(run_id)["state"] not in _END:
        io.write_user_file(path / "stop", "drain")
    return status(run_id)
