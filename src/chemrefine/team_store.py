"""Transactional project metadata. One SQL model for a workstation or a team server."""

from __future__ import annotations

import os
import sqlite3
import stat
from collections.abc import Iterator, Sequence
from contextlib import closing, contextmanager
from importlib import import_module
from pathlib import Path
from typing import Any

from chemrefine import io
from chemrefine.errors import ConfigError

_SCHEMA = """
CREATE TABLE IF NOT EXISTS cr_schema (
 singleton INTEGER PRIMARY KEY CHECK(singleton=1), version INTEGER NOT NULL
);
INSERT INTO cr_schema VALUES (1,1) ON CONFLICT DO NOTHING;
CREATE TABLE IF NOT EXISTS cr_projects (
 project TEXT PRIMARY KEY, owner_id TEXT NOT NULL, generation BIGINT NOT NULL
);
CREATE TABLE IF NOT EXISTS cr_members (
 project TEXT NOT NULL REFERENCES cr_projects, actor TEXT NOT NULL,
 authority TEXT NOT NULL CHECK(authority IN ('owner','maintainer','contributor','viewer')),
 PRIMARY KEY(project,actor)
);
CREATE TABLE IF NOT EXISTS cr_records (
 project TEXT NOT NULL REFERENCES cr_projects, revision TEXT NOT NULL,
 kind TEXT NOT NULL, record_key TEXT NOT NULL, version TEXT NOT NULL, title TEXT NOT NULL,
 creator TEXT NOT NULL, created_at DOUBLE PRECISION NOT NULL, terms TEXT NOT NULL,
 blocks TEXT NOT NULL,
 PRIMARY KEY(project,revision), UNIQUE(project,kind,record_key,version)
);
CREATE INDEX IF NOT EXISTS cr_search ON cr_records(project,kind,created_at);
CREATE TABLE IF NOT EXISTS cr_edges (
 project TEXT NOT NULL, source TEXT NOT NULL, target TEXT NOT NULL, role TEXT NOT NULL,
 ordinal INTEGER NOT NULL, coefficient DOUBLE PRECISION,
 PRIMARY KEY(project,source,role,ordinal),
 FOREIGN KEY(project,source) REFERENCES cr_records,
 FOREIGN KEY(project,target) REFERENCES cr_records
);
CREATE INDEX IF NOT EXISTS cr_dependent ON cr_edges(project,target);
CREATE TABLE IF NOT EXISTS cr_access (
 project TEXT NOT NULL, audience TEXT NOT NULL, root TEXT NOT NULL, revision TEXT NOT NULL,
 PRIMARY KEY(project,audience,root,revision),
 FOREIGN KEY(project,root) REFERENCES cr_records,
 FOREIGN KEY(project,revision) REFERENCES cr_records
);
CREATE INDEX IF NOT EXISTS cr_read ON cr_access(project,revision,audience);
CREATE TABLE IF NOT EXISTS cr_receipts (
 project TEXT NOT NULL, actor TEXT NOT NULL, digest TEXT NOT NULL,
 PRIMARY KEY(project,actor,digest),
 FOREIGN KEY(project,actor) REFERENCES cr_members ON DELETE CASCADE
);
CREATE TABLE IF NOT EXISTS cr_chunks (
 project TEXT NOT NULL, revision TEXT NOT NULL, ordinal INTEGER NOT NULL, digest TEXT NOT NULL,
 PRIMARY KEY(project,revision,ordinal), FOREIGN KEY(project,revision) REFERENCES cr_records
);
CREATE TABLE IF NOT EXISTS cr_events (
 project TEXT NOT NULL REFERENCES cr_projects, sequence BIGINT NOT NULL,
 stamp DOUBLE PRECISION NOT NULL, actor TEXT NOT NULL, action TEXT NOT NULL,
 subject TEXT NOT NULL, detail TEXT NOT NULL, PRIMARY KEY(project,sequence)
)
"""


class Session:
    """Bind parameters in the driver's native format. Never format a supplied value into SQL."""

    def __init__(self, db: Any, postgres: bool) -> None:
        """Wrap just the current transaction."""
        self.db = db
        self.postgres = postgres

    def execute(self, sql: str, *args: Any) -> Any:
        """Execute a fixed parameterized statement."""
        return self.db.execute(sql.replace("?", "%s") if self.postgres else sql, args)

    def many(self, sql: str, args: Sequence[tuple[Any, ...]]) -> None:
        """Insert large ordered edge lists and payload chunk maps efficiently."""
        with closing(self.db.cursor()) as cursor:
            cursor.executemany(sql.replace("?", "%s") if self.postgres else sql, args)

    def member(self, project: str, actor: str) -> tuple[str, int]:
        """Serialize access checks with grants and withdrawals, including after transfers."""
        sql = """
        SELECT m.authority,p.generation FROM cr_projects p JOIN cr_members m USING(project)
        WHERE p.project=? AND m.actor=?
        """
        # Lock the project row first so a concurrent revoke cannot race a stale membership.
        if self.postgres:
            self.execute("SELECT project FROM cr_projects WHERE project=? FOR UPDATE", project)
        row = self.execute(sql, project, actor).fetchone()
        if row is None:
            raise ConfigError("Project unavailable or access denied.")
        return row[0], row[1]


class Database:
    """A private local index or a server-owned PostgreSQL schema, never client credentials."""

    def __init__(self, *, root: Path | None = None, dsn: str | None = None) -> None:
        """Choose one backend explicitly and initialize its schema once."""
        self.root = root
        self._dsn = dsn
        if (root is None) == (not dsn):
            raise ConfigError("Choose one private local project root or a PostgreSQL connection.")
        if root is not None:
            self._initialize_directory(root)
        with self.transaction() as session:
            if session.postgres:
                session.execute("SELECT pg_advisory_xact_lock(593012831)")
            for statement in _SCHEMA.strip().split(";"):
                session.execute(statement)
            if session.execute("SELECT version FROM cr_schema WHERE singleton=1").fetchone() != (
                1,
            ):
                raise ConfigError("Unsupported project database version.")

    @staticmethod
    def _initialize_directory(root: Path) -> None:
        """Refuse world-accessible or redirected workspaces before opening SQLite."""
        with io.user_write(root):
            if root.resolve() != root:
                raise ConfigError("Use an absolute project directory without links.")
            root.mkdir(mode=0o700, parents=True, exist_ok=True)
            path = root / "projects.sqlite3"
            folder = root.lstat()
            if folder.st_mode & 0o077 or folder.st_uid != os.geteuid():
                raise ConfigError("Project directory must be private and owned by this user.")
            try:
                fd = os.open(path, os.O_CREAT | os.O_EXCL | os.O_NOFOLLOW | os.O_RDWR, 0o600)
            except FileExistsError:
                info = path.lstat()
                if (
                    info.st_mode & 0o077
                    or info.st_uid != os.geteuid()
                    or not stat.S_ISREG(info.st_mode)
                    or info.st_nlink != 1
                ):
                    raise ConfigError(
                        "Project storage must be private and owned by this user."
                    ) from None
            else:
                os.close(fd)

    @contextmanager
    def transaction(self) -> Iterator[Session]:
        """Finish a short transaction before returning or making an object-store call."""
        if self.root is not None:
            path = self.root / "projects.sqlite3"
            try:
                with (
                    io.user_write(path),
                    closing(
                        sqlite3.connect(path.as_uri() + "?mode=rw", uri=True, timeout=15)
                    ) as db,
                    db,
                ):
                    db.execute("PRAGMA foreign_keys=ON")
                    db.execute("PRAGMA trusted_schema=OFF")
                    db.execute("BEGIN IMMEDIATE")
                    yield Session(db, False)
            except sqlite3.Error:
                raise ConfigError(
                    "Project transaction failed. Check storage and revision conflicts."
                ) from None
        else:
            try:
                driver = import_module("psycopg")
            except ImportError:
                raise ConfigError("Install the team extra to use PostgreSQL.") from None
            try:
                with driver.connect(self._dsn, connect_timeout=10) as conn:
                    yield Session(conn, True)
            except driver.Error:
                raise ConfigError(
                    "Project transaction failed. Check PostgreSQL and revision conflicts."
                ) from None
