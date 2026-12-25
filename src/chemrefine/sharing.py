"""Service-owned sharing authority. Only the local peer-authenticated broker calls it.

Both the pool and the calling UID must grant the catalog workflow. Admission
commits before the pool is contacted for launch. Once admitted, the full planned
charge counts even for failed jobs. Ambiguous submissions keep their slots.
"""

from __future__ import annotations

import os
import secrets
import sqlite3
import stat
import time
from collections.abc import Iterator
from contextlib import closing, contextmanager
from decimal import ROUND_CEILING, Decimal
from pathlib import Path
from typing import Annotated, Any, Literal

from pydantic import BaseModel, ConfigDict, Field, TypeAdapter, ValidationError

from chemrefine import io
from chemrefine.errors import ConfigError, WriteRefusedError
from chemrefine.resources import ResourceName

_DATABASE = "sharing.sqlite3"
_LIFETIME = 600
_TERMINAL = ("complete", "failed", "cancelled")
_SCHEMA = """
CREATE TABLE grants (
  revision INTEGER PRIMARY KEY, pool TEXT NOT NULL, member INTEGER NOT NULL,
  issuer INTEGER NOT NULL, issued INTEGER NOT NULL, expires INTEGER NOT NULL,
  policy TEXT
);
CREATE INDEX current_grant ON grants(pool,member,revision);
CREATE TABLE reviews (
  id TEXT PRIMARY KEY, member INTEGER NOT NULL, pool TEXT NOT NULL, workflow TEXT NOT NULL,
  pool_revision INTEGER NOT NULL, member_revision INTEGER NOT NULL,
  expires INTEGER NOT NULL, approval TEXT NOT NULL UNIQUE, digest TEXT NOT NULL,
  requested INTEGER NOT NULL, workers INTEGER NOT NULL,
  cpus INTEGER NOT NULL, gpus INTEGER NOT NULL,
  minutes INTEGER NOT NULL, cents INTEGER NOT NULL, workflows INTEGER NOT NULL,
  state TEXT NOT NULL CHECK(state IN ('planned','held','complete','failed','cancelled')),
  admitted INTEGER, released INTEGER
);
CREATE UNIQUE INDEX receipt ON reviews(substr(approval,1,20));
CREATE INDEX quota ON reviews(pool,member,state);
PRAGMA user_version=1;
"""
_USAGE = """
SELECT
  COALESCE(SUM(CASE WHEN state='held' THEN workers ELSE 0 END),0) AS workers,
  COALESCE(SUM(CASE WHEN state='held' THEN cpus ELSE 0 END),0) AS cpus,
  COALESCE(SUM(CASE WHEN state='held' THEN gpus ELSE 0 END),0) AS gpus,
  COALESCE(SUM(workers*minutes),0) AS worker_minutes,
  COALESCE(SUM(cpus*minutes),0) AS cpu_minutes,
  COALESCE(SUM(gpus*minutes),0) AS gpu_minutes,
  COALESCE(SUM(cents),0) AS budget_cents
FROM reviews WHERE pool=? AND (member=? OR ?=-1) AND state!='planned'
"""


class Refusal(ConfigError):
    """A fixed public explanation safe to send back to a socket peer."""


class _Strict(BaseModel):
    """Trusted policy and untrusted requests both require exact field types."""

    model_config = ConfigDict(strict=True, frozen=True, extra="forbid", hide_input_in_errors=True)


class Limits(_Strict):
    """Concurrent slots, maximum forecast horizon and cumulative allocation units."""

    workflows: list[ResourceName] = Field(min_length=1, max_length=256)
    workers: int = Field(ge=1, le=65536)
    cpus: int = Field(ge=1, le=2**31)
    gpus: int = Field(ge=0, le=2**31)
    minutes: int = Field(ge=1, le=10080)
    worker_minutes: int = Field(ge=1, le=10**14)
    cpu_minutes: int = Field(ge=1, le=10**14)
    gpu_minutes: int = Field(ge=0, le=10**14)
    budget_cents: int = Field(ge=0, le=10**14)


class _Plan(_Strict):
    """Staff-approved names only. No paths, account selectors or command strings."""

    action: Literal["plan"]
    pool: ResourceName
    workflow: ResourceName
    workers: int = Field(ge=1, le=256)


class _Reference(_Strict):
    """The handle is scoped to one OS principal and one durable request."""

    action: Literal["launch", "status"]
    id: str = Field(pattern=r"^[a-f0-9]{32}$")


_Request = Annotated[_Plan | _Reference, Field(discriminator="action")]
_REQUEST: TypeAdapter[_Request] = TypeAdapter(_Request)


class _Quote(_Strict):
    """Whitelist only the metered fields of a pool plan. Keep its approval private."""

    model_config = ConfigDict(extra="ignore")
    approval: str = Field(pattern=r"^[a-f0-9]{64}$")
    digest: str = Field(pattern=r"^[a-f0-9]{64}$")
    workers: int = Field(ge=1, le=256)
    workflows: int = Field(ge=1, le=1000)
    cpus: int = Field(ge=1, le=262144)
    gpus: int = Field(ge=0, le=4096)
    max_minutes: int = Field(ge=1, le=10080)
    estimated_usd: float = Field(ge=0, le=10**12, allow_inf_nan=False)

    @property
    def cents(self) -> int:
        """Round charges up once, before checking either cumulative allocation."""
        return int(
            (Decimal(str(self.estimated_usd)) * 100).to_integral_value(rounding=ROUND_CEILING)
        )


def _owned(path: Path, *, directory: bool, private: bool = False) -> None:
    """Protect the policy, ledger and every catalog entry against client modification."""
    info = path.lstat()
    valid = (
        stat.S_ISDIR(info.st_mode)
        if directory
        else (stat.S_ISREG(info.st_mode) and info.st_nlink == 1)
    )
    if not valid or info.st_uid != os.geteuid() or info.st_mode & (0o077 if private else 0o022):
        raise ConfigError("Use service-owned, unlinked files and protected directories.")


def _catalog(state: Path, workflow: str) -> str:
    """Check the staff tree itself before the pool validates its input manifest."""
    base = state / "catalog"
    _owned(base, directory=True, private=True)
    root = base / workflow
    _owned(root, directory=True)
    pending = [root]
    while pending:
        for path in pending.pop().iterdir():
            directory = stat.S_ISDIR(path.lstat().st_mode)
            _owned(path, directory=directory)
            if directory:
                pending.append(path)
    return str(root)


@contextmanager
def _ledger(state: Path, *, initialize: bool = False) -> Iterator[sqlite3.Connection]:
    """Serialize policy changes and quota checks in one local durable write transaction."""
    try:
        state = state.absolute()
        path = state / _DATABASE
        if initialize:
            if state.parent.resolve(strict=True) != state.parent:
                raise ConfigError("Choose a trusted directory for the sharing authority.")
            with io.user_write(state):
                state.mkdir(mode=0o700)
                (state / "catalog").mkdir(mode=0o700)
                os.close(os.open(path, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600))
        if state.resolve(strict=True) != state:
            raise ConfigError("Use a sharing state directory without symlinks.")
        _owned(state, directory=True, private=True)
        _owned(path, directory=False, private=True)
        with closing(sqlite3.connect(f"{path.as_uri()}?mode=rw", uri=True)) as db:
            db.row_factory = sqlite3.Row
            db.execute("PRAGMA trusted_schema=OFF")
            db.execute("PRAGMA synchronous=FULL")
            if initialize:
                db.executescript(_SCHEMA)
            if db.execute("PRAGMA user_version").fetchone()[0] != 1:
                raise ConfigError("Unsupported sharing ledger. Restore a verified backup.")
            with db:
                db.execute("BEGIN IMMEDIATE")
                yield db
    except (OSError, RuntimeError, sqlite3.Error, WriteRefusedError, ValueError):
        raise ConfigError(
            "Cannot access the sharing ledger. Check ownership and integrity."
        ) from None


def initialize(state: Path) -> None:
    """Create an empty private authority once. Never replace an existing directory."""
    with _ledger(state, initialize=True):
        pass


def set_grant(
    state: Path, pool: str, uid: int | None, limits: Limits | None, *, hours: int = 0
) -> int:
    """Issue or revoke a grant. New revisions invalidate previews and retain all usage."""
    if uid is not None and (type(uid) is not int or not 0 <= uid < 2**32 - 1 or uid == 65534):
        raise ConfigError("Invalid local user ID.")
    try:
        TypeAdapter(ResourceName).validate_python(pool, strict=True)
    except ValidationError:
        raise ConfigError("Invalid pool name.") from None
    if limits is not None and (type(hours) is not int or not 1 <= hours <= 8760):
        raise ConfigError("Choose a grant lifetime from 1 to 8760 hours.")
    with _ledger(state) as db:
        now = int(time.time())
        row = db.execute(
            "INSERT INTO grants(pool,member,issuer,issued,expires,policy) VALUES(?,?,?,?,?,?)",
            (
                pool,
                -1 if uid is None else uid,
                os.geteuid(),
                now,
                now + 3600 * hours,
                limits.model_dump_json() if limits else None,
            ),
        )
        return int(row.lastrowid or 0)


def _policy(
    db: sqlite3.Connection, uid: int, pool: str, workflow: str, cost: dict[str, int]
) -> tuple[int, int, int]:
    """Intersect the aggregate pool and individual grant in the same transaction."""
    revisions = []
    until = int(time.time()) + _LIFETIME
    for member in (uid, -1):
        row = db.execute(
            "SELECT * FROM grants WHERE pool=? AND member=? ORDER BY revision DESC LIMIT 1",
            (pool, member),
        ).fetchone()
        if not row or not row["policy"] or row["expires"] <= time.time():
            raise Refusal("No active grant for this request.")
        limit = Limits.model_validate_json(row["policy"])
        if workflow not in limit.workflows:
            raise Refusal("Workflow is outside the approved catalog.")
        usage = dict(db.execute(_USAGE, (pool, member, member)).fetchone())
        if any(usage.get(k, 0) + amount > getattr(limit, k) for k, amount in cost.items()):
            raise Refusal("Request exceeds the available allocation.")
        revisions.append(row["revision"])
        until = min(until, row["expires"])
    return revisions[1], revisions[0], until


def _cost(workers: int, cpus: int, gpus: int, minutes: int, cents: int) -> dict[str, int]:
    """Keep concurrency, job horizon and cumulative estimates in separate units."""
    return {
        "workers": workers,
        "cpus": cpus,
        "gpus": gpus,
        "minutes": minutes,
        "worker_minutes": workers * minutes,
        "cpu_minutes": cpus * minutes,
        "gpu_minutes": gpus * minutes,
        "budget_cents": cents,
    }


def _review(state: Path, uid: int, request: _Plan) -> dict[str, Any]:
    """Prepare a short-lived, single-use review without exposing pool tokens or paths."""
    from chemrefine import pool

    name, workflow = request.pool, request.workflow
    with _ledger(state) as db:
        _policy(db, uid, name, workflow, {})
    try:
        proposal = pool.preview(name, _catalog(state, workflow), request.workers)
        quote = _Quote.model_validate(proposal)
        if quote.workers > request.workers or quote.workflows < quote.workers:
            raise ValueError
    except Exception:
        raise Refusal("Cannot plan this catalog workflow. Ask the pool administrator.") from None
    ref = secrets.token_hex(16)
    cost = _cost(quote.workers, quote.cpus, quote.gpus, quote.max_minutes, quote.cents)
    with _ledger(state) as db:
        group, user, expires = _policy(db, uid, name, workflow, cost)
        db.execute("DELETE FROM reviews WHERE state='planned' AND expires<=?", (time.time(),))
        if (
            db.execute(
                "SELECT COUNT(*) FROM reviews WHERE member=? AND state='planned'", (uid,)
            ).fetchone()[0]
            >= 32
        ):
            raise Refusal("Too many outstanding plans. Wait for earlier plans to expire.")
        db.execute(
            """INSERT INTO reviews(id,member,pool,workflow,pool_revision,member_revision,
               expires,approval,digest,requested,workers,cpus,gpus,minutes,cents,workflows,state)
               VALUES(?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,'planned')""",
            (
                ref,
                uid,
                name,
                workflow,
                group,
                user,
                expires,
                quote.approval,
                quote.digest,
                request.workers,
                quote.workers,
                quote.cpus,
                quote.gpus,
                quote.max_minutes,
                quote.cents,
                quote.workflows,
            ),
        )
    return {
        "approval": ref,
        "pool": name,
        "workflow": workflow,
        "workflows": quote.workflows,
        "expires": expires,
        "digest": quote.digest,
        "estimated_usd": quote.cents / 100,
        **cost,
    }


def _receipt(state: Path, uid: int, ref: str, *, reserve: bool) -> sqlite3.Row:
    """Acquire a caller-owned receipt, optionally committing the launch hold first."""
    with _ledger(state) as db:
        row: sqlite3.Row | None = db.execute(
            "SELECT * FROM reviews WHERE id=? AND member=?", (ref, uid)
        ).fetchone()
        if not row or (row["state"] == "planned" and not reserve):
            raise Refusal("No such submission.")
        if reserve:
            if row["state"] != "planned" or row["expires"] <= time.time():
                raise Refusal("Approval expired or already used. Check status before retrying.")
            cost = _cost(row["workers"], row["cpus"], row["gpus"], row["minutes"], row["cents"])
            group, user, _ = _policy(db, uid, row["pool"], row["workflow"], cost)
            if (group, user) != (row["pool_revision"], row["member_revision"]):
                raise Refusal("Grant changed. Review a new plan.")
            _verify_preview(state, row)
            if row["expires"] <= time.time():
                raise Refusal("Approval expired. Review a new plan.")
            db.execute("UPDATE reviews SET state='held',admitted=? WHERE id=?", (time.time(), ref))
        return row


def _verify_preview(state: Path, row: sqlite3.Row) -> None:
    """Reject changed inputs, policy, resources or price before committing a hold."""
    from chemrefine import pool

    try:
        current = _Quote.model_validate(
            pool.preview(row["pool"], _catalog(state, row["workflow"]), row["requested"])
        )
    except Exception:
        raise Refusal("Cannot recheck this workflow. Ask the pool administrator.") from None
    if (
        current.digest,
        current.workers,
        current.workflows,
        current.cpus,
        current.gpus,
        current.max_minutes,
        current.cents,
    ) != (
        row["digest"],
        row["workers"],
        row["workflows"],
        row["cpus"],
        row["gpus"],
        row["minutes"],
        row["cents"],
    ):
        raise Refusal("The plan changed. Review a new plan.")


def _submit(state: Path, uid: int, ref: str) -> dict[str, Any]:
    """Never repeat a launch after a lost reply, even after a process restart."""
    from chemrefine import pool

    row = _receipt(state, uid, ref, reserve=True)
    try:
        reply = pool.launch(
            row["pool"], _catalog(state, row["workflow"]), row["requested"], row["approval"]
        )
        if reply["run_id"] != row["approval"][:20]:
            raise ValueError
    except Exception:
        return {"id": ref, "state": "unknown"}
    return {"id": ref, "state": "held"}


def _status(state: Path, uid: int, ref: str) -> dict[str, Any]:
    """Release concurrent slots only after authoritative terminal evidence."""
    from chemrefine import pool

    row = _receipt(state, uid, ref, reserve=False)
    outcome = row["state"]
    if outcome == "held":
        run = row["approval"][:20]
        try:
            current = pool.status(run)
            if current["run_id"] != run or current["state"] not in (
                *_TERMINAL,
                "pending",
                "running",
                "recovery_required",
            ):
                raise ValueError
            outcome = current["state"]
        except Exception:
            outcome = "unknown"
        if outcome in _TERMINAL:
            with _ledger(state) as db:
                db.execute(
                    "UPDATE reviews SET state=?,released=? WHERE id=? AND state='held'",
                    (outcome, time.time(), ref),
                )
    return {"id": ref, "pool": row["pool"], "workflow": row["workflow"], "state": outcome}


def sweep(state: Path) -> list[dict[str, Any]]:
    """Let an operator recheck held submissions even after their owners lose access."""
    with _ledger(state) as db:
        held = db.execute(
            "SELECT id,member,substr(approval,1,20) AS pool_run FROM reviews WHERE state='held'"
        ).fetchall()
    return [
        {
            "uid": row["member"],
            "pool_run_id": row["pool_run"],
            **_status(state, row["member"], row["id"]),
        }
        for row in held
    ]


def respond(state: Path, uid: int, payload: object) -> dict[str, Any]:
    """Handle a request with the UID of an authenticated peer, never one from the wire."""
    if type(uid) is not int or not 0 <= uid < 2**32 - 1 or uid == 65534:
        raise Refusal("Invalid peer identity.")
    try:
        request = _REQUEST.validate_python(payload)
    except ValidationError:
        raise Refusal("Expected a plan, launch or status request.") from None
    if isinstance(request, _Plan):
        return _review(state, uid, request)
    if request.action == "launch":
        return _submit(state, uid, request.id)
    return _status(state, uid, request.id)
