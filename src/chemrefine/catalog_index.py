"""Rebuildable SQLite projections of immutable scientific snapshots."""

from __future__ import annotations

import json
import sqlite3
from itertools import zip_longest
from typing import Any

from ase.formula import Formula

from chemrefine.catalog_models import ResultManifest, canonical
from chemrefine.errors import CacheError, ConfigError

_SCHEMA = """
CREATE TABLE runs (
 revision TEXT PRIMARY KEY, producer TEXT NOT NULL, run_id TEXT NOT NULL,
 label TEXT NOT NULL, ended_at REAL NOT NULL, evidence TEXT NOT NULL,
 config_sha256 TEXT NOT NULL, keywords TEXT NOT NULL, summary TEXT NOT NULL,
 UNIQUE(producer,run_id)
) WITHOUT ROWID;
CREATE INDEX recent ON runs(ended_at DESC,revision);
CREATE TABLE stages (
 revision TEXT REFERENCES runs NOT NULL, step INTEGER NOT NULL,
 engine TEXT NOT NULL, operation TEXT, fingerprint TEXT NOT NULL,
 algorithm TEXT, basis TEXT, xc TEXT,
 charge INTEGER NOT NULL, multiplicity INTEGER NOT NULL, cache_hit INTEGER NOT NULL,
 passthrough INTEGER NOT NULL, PRIMARY KEY(revision,step)
) WITHOUT ROWID;
CREATE INDEX engines ON stages(engine,revision);
CREATE TABLE attempts (
 producer TEXT NOT NULL, attempt_id TEXT NOT NULL, revision TEXT NOT NULL, step INTEGER NOT NULL,
 state TEXT NOT NULL, task_count INTEGER NOT NULL,
 PRIMARY KEY(producer,attempt_id), FOREIGN KEY(revision,step) REFERENCES stages
) WITHOUT ROWID;
CREATE TABLE observations (
 revision TEXT NOT NULL, step INTEGER NOT NULL, ordinal INTEGER NOT NULL,
 structure_id TEXT NOT NULL, parent_id TEXT, resolved_from TEXT, evaluation_id TEXT,
 selection_rank INTEGER, formula TEXT NOT NULL, geometry TEXT NOT NULL, forces TEXT,
 energy_hartree REAL, gibbs_hartree REAL, converged INTEGER, terminated_normally INTEGER,
 PRIMARY KEY(revision,step,ordinal), FOREIGN KEY(revision,step) REFERENCES stages
) WITHOUT ROWID;
CREATE INDEX coordinates ON observations(geometry);
CREATE INDEX energies ON observations(energy_hartree);
CREATE TABLE objects (digest TEXT PRIMARY KEY) WITHOUT ROWID;
PRAGMA user_version=1;
"""


def create(db: sqlite3.Connection) -> None:
    """Create the full set of projections in an empty index."""
    db.execute("PRAGMA foreign_keys=ON")
    db.executescript(_SCHEMA)


def check(db: sqlite3.Connection) -> None:
    """Require the expected schema before any query or write."""
    db.execute("PRAGMA foreign_keys=ON")
    db.execute("PRAGMA trusted_schema=OFF")
    if db.execute("PRAGMA user_version").fetchone() != (1,):
        raise CacheError("Unknown index version. Check the catalog version and reindex.")


def insert(db: sqlite3.Connection, model: ResultManifest, record: dict[str, Any]) -> None:
    """Index all observations in order, including filtered-out structures."""
    summary = model.summary()
    ref = model.revision
    terms = {ref, model.producer, model.run_id, model.label, model.config_sha256}
    blocks = {frame["positions_angstrom"] for frame in record["frames"]}
    stages = []
    observations = []
    for stage, row in zip(model.steps, record["steps"], strict=True):
        stages.append(
            (
                ref,
                stage.number,
                stage.engine,
                stage.operation,
                stage.fingerprint,
                stage.algorithm,
                stage.basis,
                stage.xc,
                stage.charge,
                stage.multiplicity,
                stage.cache_hit,
                stage.passthrough,
            )
        )
        terms.update(
            (
                stage.engine,
                stage.name or "",
                stage.operation or "",
                stage.algorithm or "",
                stage.basis or "",
                stage.xc or "",
                stage.kind or "",
            )
        )
        ranks = {index: i for i, index in enumerate(stage.selected)}
        for i, item in enumerate(stage.observations):
            stored = row["observations"][i]
            geometry = stored["positions_angstrom"]
            forces = stored["forces_ev_per_a"]
            blocks.add(geometry)
            if forces is not None:
                blocks.add(forces)
            formula = Formula.from_list(list(item.symbols)).format("hill")
            terms.update((formula, item.structure_id, item.evaluation_id or ""))
            observations.append(
                (
                    ref,
                    stage.number,
                    i,
                    item.structure_id,
                    item.parent_id,
                    item.resolved_from,
                    item.evaluation_id,
                    ranks.get(i),
                    formula,
                    geometry,
                    forces,
                    item.energy_hartree,
                    item.gibbs_hartree,
                    item.converged,
                    item.terminated_normally,
                )
            )
    db.execute(
        "INSERT INTO runs VALUES(?,?,?,?,?,?,?,?,?)",
        (
            ref,
            model.producer,
            model.run_id,
            model.label,
            model.ended_at,
            model.evidence,
            model.config_sha256,
            " ".join(sorted(terms)).casefold(),
            canonical(summary).decode(),
        ),
    )
    db.executemany("INSERT INTO stages VALUES(?,?,?,?,?,?,?,?,?,?,?,?)", stages)
    db.executemany(
        "INSERT INTO attempts VALUES(?,?,?,?,?,?)",
        [
            (model.producer, a.attempt_id, ref, a.step, a.state, len(a.tasks))
            for a in model.attempts
        ],
    )
    db.executemany("INSERT INTO observations VALUES(?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)", observations)
    db.executemany("INSERT OR IGNORE INTO objects VALUES(?)", [(key,) for key in blocks])


def counts(db: sqlite3.Connection) -> dict[str, int]:
    """Count only referenced blocks. Interrupted writes can leave unreferenced bytes."""
    return {
        "runs": db.execute("SELECT count(*) FROM runs").fetchone()[0],
        "observations": db.execute("SELECT count(*) FROM observations").fetchone()[0],
        "objects": db.execute("SELECT count(*) FROM objects").fetchone()[0],
    }


def compare(actual: sqlite3.Connection, expected: sqlite3.Connection) -> None:
    """Compare every row to a reconstruction in primary-key order."""
    for sql in (
        "SELECT * FROM runs ORDER BY revision",
        "SELECT * FROM stages ORDER BY revision,step",
        "SELECT * FROM attempts ORDER BY producer,attempt_id",
        "SELECT * FROM observations ORDER BY revision,step,ordinal",
        "SELECT * FROM objects ORDER BY digest",
    ):
        if any(a != b for a, b in zip_longest(actual.execute(sql), expected.execute(sql))):
            raise CacheError("Catalog index disagrees with the manifests. Reindex the catalog.")


def _page(limit: int, offset: int) -> None:
    """Keep scans and page sizes bounded in both local and remote callers."""
    if (
        type(limit) is not int
        or not 1 <= limit <= 100
        or type(offset) is not int
        or not 0 <= offset < 2**31
    ):
        raise ConfigError("Invalid catalog page. Use limit 1 to 100 and a nonnegative offset.")


def search(
    db: sqlite3.Connection,
    query: str,
    engine: str | None,
    evidence: str | None,
    limit: int,
    offset: int,
) -> list[dict[str, Any]]:
    """Match literal text in portable summary fields and indexed chemical formulae."""
    _page(limit, offset)
    if len(query) > 128 or evidence not in (None, "cache", "scientific"):
        raise ConfigError(
            "Invalid query. Use at most 128 characters and cache or scientific evidence."
        )
    records = db.execute(
        """
       SELECT summary FROM runs r WHERE instr(r.keywords,?)>0
       AND (? IS NULL OR r.evidence=?)
       AND (? IS NULL OR EXISTS (SELECT 1 FROM stages s WHERE s.revision=r.revision AND s.engine=?))
       ORDER BY ended_at DESC, revision LIMIT ? OFFSET ?
       """,
        (query.strip().casefold(), evidence, evidence, engine, engine, limit, offset),
    )
    return [json.loads(row[0]) for row in records]


def observations(
    db: sqlite3.Connection,
    engine: str | None,
    selected: bool,
    geometry: str | None,
    limit: int,
    offset: int,
) -> list[dict[str, Any]]:
    """Surface the matching state and method alongside each numerical label."""
    _page(limit, offset)
    db.row_factory = sqlite3.Row
    rows = db.execute(
        """
        SELECT o.*,s.engine,s.operation,s.algorithm,s.basis,s.xc,s.charge,s.multiplicity,
               s.cache_hit,s.passthrough,
               r.evidence,r.producer,r.run_id,r.label
        FROM observations o JOIN stages s USING(revision,step) JOIN runs r USING(revision)
        WHERE (? IS NULL OR s.engine=?) AND (? IS NULL OR o.geometry=?)
        AND (?=0 OR o.selection_rank IS NOT NULL)
        ORDER BY r.ended_at DESC,r.revision,o.step,o.ordinal LIMIT ? OFFSET ?
        """,
        (engine, engine, geometry, geometry, selected, limit, offset),
    )
    return [dict(row) for row in rows]
