"""Offline job overview. A refresh never launches, polls, cancels or retries a job."""

from __future__ import annotations

import hashlib
import re
from collections.abc import Callable
from datetime import datetime
from pathlib import Path
from typing import Any, Literal

from pydantic import Field

from chemrefine import (
    cloud_run,
    cluster,
    execution_history,
    io,
    paths,
    pool,
    pool_store,
    portable_files,
    remote,
)
from chemrefine import remote_wire as wire
from chemrefine.config import load_config
from chemrefine.engines.api import ENGINES, get_engine
from chemrefine.errors import ChemRefineError, ConfigError

Row = dict[str, Any]
Problem = (ChemRefineError, OSError, TypeError, ValueError, KeyError, OverflowError)
Kind = Literal["workflow", "provider"]
_ATTENTION = {
    "unknown",
    "failed",
    "interrupted",
    "transfer_failed",
    "recovery_required",
    "cleanup_required",
    "result_unavailable",
    "submission_unknown",
    "intent",
    "refused",
    "unresolved",
    "unreadable",
}


class Watch(wire.Record):
    """Pin the selected output directory even when the source is moved or edited."""

    kind: Kind
    root: str = Field(min_length=1, max_length=8192)
    source: str = Field(max_length=8192)

    @property
    def identifier(self) -> str:
        """A stable local reference, never an execution key."""
        return hashlib.sha256((self.kind + "\n" + self.root).encode()).hexdigest()


def _requests(root: Path) -> tuple[Any, ...]:
    """Delegate decoding of hardware receipts to the installed provider plugin."""
    records = []
    for name in sorted(ENGINES):
        reader = getattr(get_engine(name), "provider_journal", None)
        if reader:
            records.extend(reader(root))
    return tuple(records)


def track(value: str, kind: Kind) -> None:
    """Add a saved study or provider journal to this desktop's local index."""
    path = io.expand_user_path(value).resolve()
    if kind == "workflow":
        root = load_config(path).output_dir.resolve()
    else:
        if not io.dir_there(path) or not _requests(path):
            raise ConfigError("Choose a provider_jobs directory with saved requests.")
        root = path
    entry = Watch(kind=kind, root=str(root), source=str(path))
    folder = paths.state_home() / "job-sources"
    with io.user_write(folder):
        portable_files.mkdir_private(folder, parents=True, exist_ok=True)
        if folder.resolve() != folder or not portable_files.is_private(folder, directory=True):
            raise ConfigError("Choose a private job index without links.")
        wire.save(folder / (entry.identifier + ".json"), entry)


def _cloud(item: Row) -> str:
    """Preserve cleanup and transfer warnings even if other workers have finished."""
    states = {worker["state"] for worker in item["workers"]}
    for state in ("cleanup_required", "transfer_failed", "recovery_required"):
        if state in states:
            return state
    if len(states) == 1:
        return str(states.pop())
    if states <= {"complete", "failed", "refused", "cancelled"}:
        return "failed" if states & {"failed", "refused"} else "cancelled"
    return "running"


def _remote(kind: str, item: Row) -> Row:
    """Whitelist the fields that belong in the single-job view."""
    profile = item["name"] if kind == "pool" else item["profile"]
    state = item["state"] if kind != "cloud" else _cloud(item)
    count = len(item["sources"])
    if kind == "cloud":
        profile = profile["name"]
    active = state not in ("complete", "cancelled", "refused") and (
        state != "failed" or (kind == "slurm" and not item.get("result_sha256"))
    )
    return {
        "kind": kind,
        "run_id": item["run_id"],
        "title": profile,
        "state": state,
        "created": int(item["created"]),
        "job_id": item.get("job_id"),
        "results": item["results"],
        "worker": item.get("worker_version"),
        "partition": item.get("partition"),
        "estimate": item.get("estimated_usd"),
        "digest": item.get("result_sha256"),
        "count": count,
        "active": active,
        "resources": item.get("count"),
        "stopping": item.get("stopping", False),
    }


def _tracked(entry: Watch) -> list[Row]:
    """Read the registered path without scanning home or issuing hardware requests."""
    root = Path(entry.root)
    if not root.is_absolute() or root.resolve() != root:
        raise ConfigError("Job source moved. Reconnect the original folder.")
    if entry.kind == "provider":
        if not io.dir_there(root):
            raise ConfigError("Provider journal is unavailable.")
        return [
            {
                "kind": "quantum",
                "run_id": r.request_id,
                "job_id": r.job_id,
                "title": r.summary.backend,
                "state": r.state,
                "results": str(root),
                "active": False,
                "created": int(datetime.fromisoformat(r.created_at).timestamp()),
                "source": entry.identifier,
                "count": r.summary.pub_count,
            }
            for r in _requests(root)
        ]
    journal = execution_history.history_at(root, limit=100)
    pending = {a["run_id"] for a in journal["pending"]}
    result = []
    for run in journal["runs"]:
        state = run["status"]
        if state != "running" and run["run_id"] in pending:
            state = "unresolved"
        result.append(
            {
                "kind": "local",
                "run_id": run["run_id"],
                "title": root.parent.name or str(root),
                "state": state,
                "created": int(run["started_at"]),
                "results": str(root),
                "source": entry.identifier,
                "path": entry.source,
                "count": len(run["steps"]),
                "active": state == "running",
                "dispatch": run["dispatch"],
                "action": run["action"],
            }
        )
        pending.discard(run["run_id"])
    for key in sorted(pending):
        result.append(
            {
                "kind": "local",
                "run_id": key,
                "title": root.name,
                "state": "unresolved",
                "created": 0,
                "results": str(root),
                "source": entry.identifier,
                "path": entry.source,
                "active": False,
            }
        )
    return result


def _receipts(
    kind: str, root: Path, read: Callable[[str], Row], rows: list[Row], warnings: list[str]
) -> None:
    """One damaged receipt must not hide a different, still-running job."""
    for directory, is_dir in io.tree_entries(root):
        if not is_dir or not re.fullmatch("[0-9a-f]{20}", directory.name):
            continue
        try:
            if io.file_there(directory / "run.json"):
                rows.append(_remote(kind, read(directory.name)))
            else:
                warnings.append(
                    f"Incomplete {kind} record {directory.name}. Check before retrying."
                )
        except Problem:
            warnings.append(
                f"Cannot read {kind} receipt {directory.name}. Keep the original files."
            )


def overview() -> Row:
    """Combine per-backend truth on demand, without a second mutable database of statuses."""
    rows: list[Row] = []
    warnings: list[str] = []
    sources = []
    for kind, root, read in (
        ("slurm", wire.home("cluster-client"), cluster.status),
        ("ssh", wire.home("client"), remote.status),
        ("cloud", cloud_run.receipt_root(), cloud_run.status),
        ("pool", pool_store.state_root(), pool.status),
    ):
        try:
            _receipts(kind, root, read, rows, warnings)
        except Problem:
            warnings.append(f"Cannot open the {kind} receipt directory.")
    for file, folder in io.tree_entries(paths.state_home() / "job-sources"):
        if folder or not re.fullmatch(r"[0-9a-f]{64}\.json", file.name):
            continue
        try:
            entry = wire.load(file, Watch)
            if entry.identifier != file.stem:
                raise ConfigError("Mismatched source.")
            sources.append({"source": entry.identifier, "path": entry.source, "kind": entry.kind})
            rows.extend(_tracked(entry))
        except Problem:
            warnings.append(
                f"Job source {file.stem[:8]} is unavailable. Review the original folder."
            )
    for row in rows:
        row["key"] = row["kind"] + ":" + row.get("source", "") + ":" + row["run_id"]
        row["attention"] = row["state"] in _ATTENTION
    rows.sort(key=lambda r: (r["created"], r["key"]), reverse=True)
    return {"rows": rows, "sources": sources, "warnings": warnings}


def handle(data: Row) -> Row:
    """Keep this route separate from every launch, recovery and destructive provider operation."""
    action = data.get("action")
    if (
        action == "slurm"
        and data.keys() == {"action", "id"}
        and isinstance(data["id"], str)
        and re.fullmatch("[a-f0-9]{20}", data["id"])
    ):
        return {"job": cluster.status(data["id"])}
    if data == {"action": "list"}:
        return overview()
    if (
        action in ("workflow", "provider")
        and data.keys() == {"action", "path"}
        and isinstance(data["path"], str)
        and data["path"].strip()
    ):
        track(data["path"], action)
    elif (
        action == "forget"
        and data.keys() == {"action", "id", "confirm"}
        and data["confirm"] is True
        and isinstance(data["id"], str)
        and re.fullmatch(r"[a-f0-9]{64}", data["id"])
    ):
        file = paths.state_home() / "job-sources" / (data["id"] + ".json")
        if file.resolve() != file:
            raise ConfigError("Refusing a linked job source.")
        io.remove_user_file(file)
    else:
        raise ConfigError("Choose a local job view or a saved source.")
    return overview()
