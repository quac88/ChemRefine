"""Read-only execution history and locked reconciliation of interrupted submissions."""

from __future__ import annotations

import os
import re
import socket
import sqlite3
import time
from pathlib import Path
from typing import TYPE_CHECKING, Any

from chemrefine import execution, runtime, slurm
from chemrefine.errors import CacheError, ConfigError, RunLockError

if TYPE_CHECKING:
    from chemrefine.config import Config
    from chemrefine.pipeline import LockStatus

SCHEMA = "chemrefine.executions/1"
_ATTEMPT_FIELDS = """
    a.attempt_id,a.run_id,a.step,a.engine,a.local,a.batch,a.is_array,a.task_count,
    a.ntasks,a.cpus_per_task,a.gpus,a.memory_mb,a.script_sha256,a.state,
    a.started_at,a.accepted_at,a.ended_at,a.job_id,a.pid
"""
_PENDING = f"""
    SELECT {_ATTEMPT_FIELDS}, r.host, r.pidns
    FROM attempts a LEFT JOIN runs r ON r.run_id=a.run_id
    WHERE a.ended_at IS NULL OR a.state IN ('submitting','accepted')
    ORDER BY a.rowid
"""  # noqa: S608 - static column list, no external input


def _attempt(row: sqlite3.Row) -> dict[str, Any]:
    """Keep host identity inside the ledger and expose only known scheduler details."""
    item = dict(row)
    item.pop("host", None)
    item.pop("pidns", None)
    item.update(local=bool(row["local"]), is_array=bool(row["is_array"]))
    return item


def _has_id(value: object) -> bool:
    """Only use nonempty text identifiers when checking process or queue evidence."""
    return isinstance(value, str) and value.isprintable() and bool(value.strip())


def _pending(db: sqlite3.Connection) -> list[sqlite3.Row]:
    """Never interpret a damaged unresolved attempt as evidence that a job finished."""
    rows = list(db.execute(_PENDING))
    for row in rows:
        if row["state"] == "submitting":
            valid_receipt = all(row[key] is None for key in ("pid", "job_id", "accepted_at"))
        else:
            valid_receipt = (
                row["state"] == "accepted"
                and _has_id(row["job_id"])
                and isinstance(row["accepted_at"], (int, float))
            )
        if (
            not isinstance(row["attempt_id"], str)
            or not re.fullmatch("[0-9a-f]{32}", row["attempt_id"])
            or not _has_id(row["host"])
            or row["ended_at"] is not None
            or not valid_receipt
            or row["local"] not in (0, 1)
            or (not row["local"] and not _has_id(row["batch"]))
        ):
            raise CacheError(
                "Invalid pending execution record. Restore the journal before retrying."
            )
    return rows


def _attempts(db: sqlite3.Connection, run_id: str) -> list[dict[str, Any]]:
    """Read submissions in order, keeping the task mapping of each array chunk."""
    items = [
        _attempt(row)
        for row in db.execute(
            f"SELECT {_ATTEMPT_FIELDS} FROM attempts a WHERE a.run_id=? ORDER BY a.rowid",  # noqa: S608
            (run_id,),
        )
    ]
    for item in items:
        item["tasks"] = [
            dict(row)
            for row in db.execute(
                """SELECT task_index,structure_id,input_sha256,exit_code,scratch_kept
                   FROM tasks WHERE attempt_id=? ORDER BY task_index""",
                (item["attempt_id"],),
            )
        ]
    return items


def _run(
    db: sqlite3.Connection, row: sqlite3.Row, lock: LockStatus, detail: bool
) -> dict[str, Any]:
    """Do not mistake a hard-killed driver for a currently running workflow."""
    info = dict(row)
    pid, host = info.pop("driver_pid"), info.pop("host")
    if row["status"] == "running":
        if not lock.held:
            info["status"] = "interrupted"
        elif (lock.pid, lock.host, lock.alive) != (pid, host, True):
            info["status"] = "unknown"
    info["steps"] = [
        {**dict(step), "cache_hit": bool(step["cache_hit"])}
        for step in db.execute(
            """SELECT step,engine,mode,cache_hit,survivors,ended_at
               FROM steps WHERE run_id=? ORDER BY step""",
            (row["run_id"],),
        )
    ]
    if detail:
        info["attempts"] = _attempts(db, row["run_id"])
    return info


def history(config: Config, *, run_id: str | None = None, limit: int = 20) -> dict[str, Any]:
    """Read a consistent local snapshot, including all unresolved work regardless of limit.

    Supplying a run ID includes its attempt and task details. An older output tree
    returns an empty report. No lock is acquired and no scheduler is contacted.
    """
    return history_at(config.output_dir, run_id=run_id, limit=limit)


def history_at(root: Path, *, run_id: str | None = None, limit: int = 20) -> dict[str, Any]:
    """Read an already selected output tree without reloading its potentially changed YAML."""
    from chemrefine.pipeline import lock_status

    if type(limit) is not int or not 1 <= limit <= 100:
        raise ConfigError("History limit must be between 1 and 100.")
    result: dict[str, Any] = {"schema": SCHEMA, "runs": [], "pending": [], "truncated": False}
    with execution.database(root, readonly=True) as db:
        if db is not None:
            try:
                db.execute("BEGIN")
                rows = db.execute(
                    """SELECT r.run_id,r.action,r.started_at,r.ended_at,r.step_target,
                       r.profile,r.dispatch,r.max_cores,r.max_gpus,r.config_sha256,r.status,
                       r.driver_pid,r.host,
                       (SELECT count(*) FROM attempts a WHERE a.run_id=r.run_id) AS attempt_count
                       FROM runs r WHERE (? IS NULL OR r.run_id=?) ORDER BY r.rowid DESC LIMIT ?""",
                    (run_id, run_id, limit + 1),
                ).fetchall()
                lock = lock_status(root)
                result["runs"] = [_run(db, r, lock, run_id is not None) for r in rows[:limit]]
                result["truncated"] = len(rows) > limit
                result["pending"] = [_attempt(r) for r in _pending(db)]
            except sqlite3.Error as exc:
                raise CacheError("Cannot read execution history. Check the journal.") from exc
    if run_id is not None and not result["runs"]:
        raise ConfigError("Unknown execution ID in this output tree.")
    return result


def _local_active(row: sqlite3.Row) -> bool | None:
    """Only a missing process group on the original host and namespace proves inactivity."""
    pid = row["pid"]
    if (
        runtime.windows()
        or row["host"] != socket.gethostname()
        or row["pidns"] != slurm.pid_namespace()
        or type(pid) is not int
        or pid <= 0
    ):
        return None
    try:
        os.killpg(pid, 0)
    except ProcessLookupError:
        return False
    except PermissionError:
        return True
    except (OSError, OverflowError):
        return None
    return True


def _queue(rows: list[sqlite3.Row]) -> slurm.QueueState | None:
    """Ask once about both scheduler IDs and pre-submission tags, across accounts."""
    ids = {
        key
        for row in rows
        if not row["local"] and row["host"] == socket.gethostname()
        for key in (row["batch"], row["job_id"])
        if key
    }
    if not ids or not slurm.scheduler_reachable():
        return None
    return slurm.poll_jobs(tuple(sorted(ids)), every_account=True)


def _active(row: sqlite3.Row, queue: slurm.QueueState | None) -> bool | None:
    """A negative queue observation alone never clears a missing submission receipt."""
    if row["local"]:
        return _local_active(row)
    if queue is None or queue.rows is None or row["host"] != socket.gethostname():
        return None
    if row["batch"] not in queue.finished:
        return True
    if row["job_id"] is None:
        return None
    return row["job_id"] not in queue.finished


def _review(config: Config, confirm: str | None) -> list[str]:
    """Under the driver lock, resolve only proven inactive jobs or a named attestation."""
    pending = []
    with execution.database(config.output_dir) as db:
        if db is None:
            if confirm is not None:
                raise ConfigError("No pending attempt with this ID.")
            return []
        try:
            rows = _pending(db)
        except sqlite3.Error as exc:
            raise CacheError("Cannot verify pending submissions. Check the journal.") from exc
        if confirm is not None and not any(row["attempt_id"] == confirm for row in rows):
            raise ConfigError("No pending attempt with this ID.")
        queue = _queue(rows)
        with execution.transaction(db):
            for row in rows:
                key = row["attempt_id"]
                active = _active(row, queue)
                if key == confirm and active:
                    raise RunLockError("This attempt is still active. Wait for it to finish.")
                if active is not False and key != confirm:
                    pending.append(key)
                    continue
                state = "confirmed_inactive" if key == confirm else "inactive"
                db.execute(
                    "UPDATE attempts SET state=?,ended_at=? WHERE attempt_id=?",
                    (state, time.time(), key),
                )
    return pending


def guard(config: Config) -> None:
    """Fence all submissions in this output tree, including since-renamed or removed steps."""
    if pending := _review(config, None):
        raise RunLockError(
            f"Cannot verify that attempt {pending[0]} has stopped. "
            "Inspect 'chemrefine history CONFIG --json' and use 'chemrefine reconcile CONFIG' "
            "before retrying. No new jobs were submitted."
        )


def reconcile(config: Config, *, confirm_inactive: str | None = None) -> dict[str, Any]:
    """Refresh pending evidence under the run lock without invalidating or submitting.

    An explicit ID attests that the operator has independently verified inactivity.
    This never bypasses a known live job, deletes leases or declares an output valid.
    """
    from chemrefine.pipeline import run_lock

    if confirm_inactive is not None and (
        not isinstance(confirm_inactive, str) or not re.fullmatch("[0-9a-f]{32}", confirm_inactive)
    ):
        raise ConfigError("Supply the full 32-character attempt ID.")
    with run_lock(config.output_dir):
        _review(config, confirm_inactive)
    return history(config)
