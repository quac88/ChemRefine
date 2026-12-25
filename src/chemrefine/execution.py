"""Durable records of workflow invocations and job submissions.

The ordinary output-tree lock serializes writers. Each state transition commits
separately, especially the intent *before* a submission and the receipt after it.
The scientific cache and job leases retain their own roles.
"""

from __future__ import annotations

import hashlib
import os
import socket
import sqlite3
import stat
import time
import uuid
from contextlib import contextmanager
from contextvars import ContextVar
from dataclasses import dataclass, field
from typing import TYPE_CHECKING, cast

from chemrefine import io, job_log, slurm
from chemrefine.errors import CacheError, OutputTreeError, RunLockError

if TYPE_CHECKING:
    from collections.abc import Iterable, Iterator, Sequence
    from pathlib import Path

    from chemrefine.config import Config, StepConfig
    from chemrefine.state import JobTriple, StepContext
    from chemrefine.step import StepMode, StepOutcome

DATABASE = ".chemrefine-executions.sqlite3"
_SCHEMA = """
BEGIN IMMEDIATE;
CREATE TABLE runs (
    run_id TEXT NOT NULL PRIMARY KEY, started_at REAL NOT NULL, ended_at REAL,
    action TEXT NOT NULL, step_target INTEGER, dispatch TEXT NOT NULL,
    max_cores INTEGER NOT NULL, max_gpus INTEGER, profile TEXT,
    config_sha256 TEXT NOT NULL, status TEXT NOT NULL
      CHECK(status IN ('running','completed','failed','interrupted')),
    driver_pid INTEGER NOT NULL, host TEXT NOT NULL, pidns TEXT
);
CREATE TABLE steps (
    run_id TEXT REFERENCES runs, step INTEGER NOT NULL, engine TEXT NOT NULL,
    mode TEXT NOT NULL, cache_hit INTEGER NOT NULL, survivors INTEGER NOT NULL,
    ended_at REAL NOT NULL, PRIMARY KEY (run_id,step)
);
CREATE TABLE attempts (
    attempt_id TEXT NOT NULL PRIMARY KEY, run_id TEXT NOT NULL REFERENCES runs,
    step INTEGER NOT NULL, engine TEXT NOT NULL, local INTEGER NOT NULL CHECK(local IN (0,1)),
    batch TEXT, is_array INTEGER NOT NULL, task_count INTEGER NOT NULL CHECK(task_count>0),
    ntasks INTEGER NOT NULL, cpus_per_task INTEGER NOT NULL, gpus INTEGER NOT NULL,
    memory_mb INTEGER, script_sha256 TEXT NOT NULL,
    state TEXT NOT NULL CHECK(state IN
        ('submitting','accepted','drained','inactive','confirmed_inactive')),
    started_at REAL NOT NULL, accepted_at REAL, ended_at REAL,
    job_id TEXT, pid INTEGER,
    CHECK(state!='accepted' OR job_id IS NOT NULL)
);
CREATE INDEX by_run ON attempts(run_id);
CREATE INDEX outstanding ON attempts(state)
    WHERE ended_at IS NULL OR state IN ('submitting','accepted');
CREATE UNIQUE INDEX live_id ON attempts(run_id, job_id) WHERE state='accepted';
CREATE TABLE tasks (
    attempt_id TEXT REFERENCES attempts, task_index INTEGER NOT NULL,
    structure_id TEXT NOT NULL, input_sha256 TEXT NOT NULL, exit_code INTEGER,
    scratch_kept INTEGER, PRIMARY KEY(attempt_id,task_index)
);
PRAGMA user_version=1;
COMMIT;
"""


@dataclass
class _Session:
    """Only bookkeeping for this driver. The durable state lives in SQLite."""

    root: Path
    db: sqlite3.Connection
    run_id: str
    logs: dict[str, list[Path]] = field(default_factory=dict)


_CURRENT: ContextVar[_Session | None] = ContextVar("execution_session", default=None)
_PROFILE: ContextVar[str | None] = ContextVar("execution_profile", default=None)


@contextmanager
def selected(profile: str | None) -> Iterator[None]:
    """Carry the CLI's already resolved compute alias without changing workflow identity."""
    token = _PROFILE.set(profile)
    try:
        yield
    finally:
        _PROFILE.reset(token)


@contextmanager
def transaction(db: sqlite3.Connection) -> Iterator[None]:
    """Roll back partial transitions and surface a durable-write failure to the caller."""
    try:
        with db:
            yield
    except sqlite3.Error as exc:
        raise OutputTreeError("Cannot commit the execution journal. Check disk and locks.") from exc


def _open(root: Path, *, create: bool, readonly: bool) -> sqlite3.Connection | None:
    """Open an existing versioned ledger or create a private one under the driver lock."""
    path = root / DATABASE
    fresh = False
    try:
        info = path.lstat()
    except FileNotFoundError:
        if not create:
            return None
        with io.tree_write(path):
            os.close(os.open(path, os.O_CREAT | os.O_EXCL | os.O_WRONLY, 0o600))
        fresh = True
    except OSError as exc:
        raise CacheError("Cannot inspect the execution journal.") from exc
    else:
        if not stat.S_ISREG(info.st_mode) or info.st_nlink != 1:
            raise CacheError("The execution journal must be an ordinary file without links.")
    mode = "ro" if readonly else "rw"
    db = sqlite3.connect(f"{path.absolute().as_uri()}?mode={mode}", uri=True, timeout=5)
    try:
        db.row_factory = sqlite3.Row
        db.execute("PRAGMA trusted_schema=OFF")
        db.execute("PRAGMA foreign_keys=ON")
        if not readonly:
            db.execute("PRAGMA synchronous=FULL")
        if fresh:
            with transaction(db):
                db.executescript(_SCHEMA)
        if db.execute("PRAGMA user_version").fetchone()[0] != 1:
            raise CacheError("Unsupported or incomplete execution journal. Restore a valid copy.")
    except BaseException:
        db.close()
        raise
    return db


@contextmanager
def database(
    root: Path, *, create: bool = False, readonly: bool = False
) -> Iterator[sqlite3.Connection | None]:
    """Access a journal, distinguishing a legacy tree from an unreadable one."""
    try:
        db = _open(root, create=create, readonly=readonly)
    except sqlite3.Error as exc:
        raise CacheError("Cannot open the execution journal. Check its integrity.") from exc
    try:
        yield db
    finally:
        if db is not None:
            db.close()


@contextmanager
def recording(config: Config, action: str, target: int | None = None) -> Iterator[None]:
    """Record a locked action once, including its reentrant call into the pipeline."""
    root = config.output_dir.resolve()
    parent = _CURRENT.get()
    if parent is not None and parent.root == root:
        yield
        return
    with database(root, create=True) as db:
        db = cast(sqlite3.Connection, db)
        run = _Session(root, db, uuid.uuid4().hex)
        with transaction(db):
            db.execute("UPDATE runs SET status='interrupted' WHERE status='running'")
            db.execute(
                """INSERT INTO runs (run_id,started_at,action,step_target,dispatch,max_cores,
                   max_gpus,profile,config_sha256,status,driver_pid,host,pidns)
                   VALUES (?,?,?,?,?,?,?,?,?,'running',?,?,?)""",
                (
                    run.run_id,
                    time.time(),
                    action,
                    target,
                    config.dispatch,
                    config.max_cores,
                    config.max_gpus,
                    _PROFILE.get(),
                    hashlib.sha256(config.model_dump_json().encode()).hexdigest(),
                    os.getpid(),
                    socket.gethostname(),
                    slurm.pid_namespace(),
                ),
            )
        token = _CURRENT.set(run)
        result = "failed"
        try:
            yield
            result = "completed"
        except (KeyboardInterrupt, SystemExit):
            result = "interrupted"
            raise
        finally:
            _CURRENT.reset(token)
            with io.cleanup(), transaction(db):
                db.execute(
                    "UPDATE runs SET status=?,ended_at=? WHERE run_id=?",
                    (result, time.time(), run.run_id),
                )


def step_finished(step: StepConfig, mode: StepMode, outcome: StepOutcome) -> None:
    """Record the outcome after the pipeline has written the step summary."""
    run = cast(_Session, _CURRENT.get())
    with transaction(run.db):
        run.db.execute(
            "INSERT INTO steps VALUES (?,?,?,?,?,?,?)",
            (
                run.run_id,
                step.step,
                step.engine,
                mode.value,
                outcome.cache_hit,
                len(outcome.state),
                time.time(),
            ),
        )


def _digest(path: Path) -> str:
    """Fingerprint a rendered file without copying its contents into the history."""
    try:
        with path.open("rb") as stream:
            return hashlib.file_digest(stream, "sha256").hexdigest()
    except OSError as exc:
        raise CacheError("Cannot fingerprint the prepared submission. No job submitted.") from exc


def intent(
    ctx: StepContext,
    jobs: Sequence[JobTriple],
    script_path: Path,
    *,
    local: bool,
    batch: str | None,
    array: bool,
    ntasks: int,
    cpus_per_task: int,
    gpus: int,
    memory_mb: int | None,
) -> str | None:
    """Commit the script and ordered input identities before a job can be launched."""
    run = _CURRENT.get()
    if run is None:
        return None
    key = uuid.uuid4().hex
    inputs = [(key, i, sid, _digest(inp)) for i, (inp, _, sid) in enumerate(jobs)]
    with transaction(run.db):
        run.db.execute(
            """INSERT INTO attempts
               (attempt_id,run_id,step,engine,local,batch,is_array,task_count,
                ntasks,cpus_per_task,gpus,memory_mb,script_sha256,state,started_at)
               VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?,'submitting',?)""",
            (
                key,
                run.run_id,
                ctx.step_cfg.step,
                ctx.step_cfg.engine,
                local,
                batch,
                array,
                len(jobs),
                ntasks,
                cpus_per_task,
                gpus,
                memory_mb,
                _digest(script_path),
                time.time(),
            ),
        )
        run.db.executemany(
            """INSERT INTO tasks (attempt_id,task_index,structure_id,input_sha256)
               VALUES (?,?,?,?)""",
            inputs,
        )
    run.logs[key] = [job_log.runlog_path(out.parent, inp.stem) for inp, out, _ in jobs]
    return key


def accepted(attempt: str | None, job_id: str, *, pid: int | None) -> None:
    """Bind a scheduler receipt to exactly one pending intent."""
    if attempt is None:
        return
    run = cast(_Session, _CURRENT.get())
    with transaction(run.db):
        updated = run.db.execute(
            """UPDATE attempts SET state='accepted',job_id=?,pid=?,accepted_at=?
               WHERE attempt_id=? AND run_id=? AND state='submitting'""",
            (job_id, pid, time.time(), attempt, run.run_id),
        )
        if updated.rowcount != 1:
            raise RunLockError("Unexpected execution receipt. Check submission history.")


def drained(job_ids: Iterable[str]) -> None:
    """Distinguish a job leaving the queue from scientific validation of its outputs."""
    run = _CURRENT.get()
    if run is None:
        return
    with transaction(run.db):
        for job_id in job_ids:
            row = run.db.execute(
                "SELECT attempt_id FROM attempts WHERE run_id=? AND job_id=? AND state='accepted'",
                (run.run_id, job_id),
            ).fetchone()
            if row is None:
                raise RunLockError("A completion has no matching active submission.")
            key = row[0]
            for index, path in enumerate(run.logs.pop(key)):
                footer = job_log.read_footer(path)
                if footer is not None:
                    run.db.execute(
                        "UPDATE tasks SET exit_code=?,scratch_kept=? "
                        "WHERE attempt_id=? AND task_index=?",
                        (footer.exit_code, footer.scratch_kept, key, index),
                    )
            run.db.execute(
                "UPDATE attempts SET state='drained',ended_at=? WHERE attempt_id=?",
                (time.time(), key),
            )
