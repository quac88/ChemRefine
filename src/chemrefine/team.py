"""Scientific projects. Only the trusted server supplies an authenticated actor.

Every change in visibility is serialized on the project row. No network or
object transfer occurs while that row is locked. Scientific execution and
recovery remain independent of this module.
"""

from __future__ import annotations

import base64
import hashlib
import json
import re
import time
from collections.abc import Iterator
from contextlib import contextmanager
from dataclasses import dataclass
from pathlib import Path
from typing import Annotated, Any, Literal, Self

from pydantic import BaseModel, ConfigDict, Field, TypeAdapter, model_validator

from chemrefine.catalog_models import Producer, canonical, digest
from chemrefine.errors import CacheError, ChemRefineError, ConfigError
from chemrefine.team_objects import CHUNK_BYTES, LocalObjects, Objects, Payload, verify
from chemrefine.team_records import Dataset, Edge, Member, Result, Workflow
from chemrefine.team_store import Database, Session

_NAME = re.compile("[A-Za-z0-9][A-Za-z0-9_.-]{0,63}")
_REF = re.compile("[0-9a-f]{64}")
_MAX_DOCUMENT = 40 * 1024**2
_MAX_GRAPH = 10000
_MANAGERS = ("owner", "maintainer")
_Row = dict[str, Any]


class Artifact(BaseModel):
    """An immutable file or numerical trajectory with explicit source relationships."""

    model_config = ConfigDict(strict=True, frozen=True, extra="forbid", hide_input_in_errors=True)
    kind: Literal["artifact"] = "artifact"
    key: Producer
    version: Producer
    title: str = Field(min_length=1, max_length=128)
    payload: Payload
    parents: tuple[Edge, ...] = ()

    @model_validator(mode="after")
    def _check(self) -> Self:
        """Keep edge order stable, and file paths out of portable titles."""
        if (
            not self.title.isprintable()
            or self.title != self.title.strip()
            or "/" in self.title
            or "\\" in self.title
            or any(e.ordinal != i for i, e in enumerate(self.parents))
        ):
            raise ValueError("Invalid title or parent ordinals.")
        return self

    @property
    def revision(self) -> str:
        """Pin the exact chunk ordering, units, metadata and inputs."""
        return digest(self.model_dump(mode="json"))

    def edges(self) -> tuple[Edge, ...]:
        """Return the declared scientific sources."""
        return self.parents

    def keywords(self) -> str:
        """Index numerical descriptors without local paths or object locators."""
        return " ".join(
            (self.title, self.payload.unit or "", self.payload.dtype or "", self.payload.sha256)
        )


Document = Workflow | Result | Dataset | Artifact
_DOCUMENT = TypeAdapter(Annotated[Document, Field(discriminator="kind")])


def parse_document(document: _Row) -> Document:
    """Decode data only. Do not resolve credentials, provider clients or run actions."""
    try:
        wire = canonical(document)
        model: Document = _DOCUMENT.validate_json(wire)
        if (
            len(wire) > _MAX_DOCUMENT
            or len(model.edges()) > _MAX_GRAPH
            or model.model_dump(mode="json") != document
        ):
            raise ValueError
        return model
    except (ValueError, TypeError, OverflowError, RecursionError):
        raise ConfigError(
            "Invalid project document. Check schema, size, values and references."
        ) from None


def _require(ok: bool, message: str = "Project record unavailable or access denied.") -> None:
    """Fail closed without echoing private identifiers in service errors."""
    if not ok:
        raise ConfigError(message)


def _name(value: str) -> str:
    """Require portable project IDs and subjects, never paths or SQL names."""
    _require(bool(_NAME.fullmatch(value)), "Invalid project or member name.")
    return value


def _page(limit: int, offset: int) -> None:
    """Validate pagination before passing it to a database driver."""
    _require(
        type(limit) is int and 1 <= limit <= 100 and type(offset) is int and 0 <= offset <= 10**9,
        "Invalid project result page.",
    )


def validate_dependencies(document: Document, sources: dict[str, Document]) -> None:
    """Validate pins for both offline transfers and live submissions."""
    _require(all(e.target in sources for e in document.edges()), "Missing dependency.")
    if isinstance(document, Result) and document.workflow:
        _require(isinstance(sources[document.workflow], Workflow), "Expected a workflow revision.")
    if isinstance(document, Dataset):
        document.validate_sources(
            {key: item for key, item in sources.items() if isinstance(item, Result)}
        )


@dataclass
class _Project:
    """One short transaction bound to an actor and an access-policy generation."""

    db: Session
    name: str
    actor: str
    role: str
    generation: int

    def event(self, action: str, subject: str, detail: str = "", *, policy: bool = False) -> None:
        """Append the audit entry in the transaction that changes project state."""
        if policy:
            self.db.execute(
                "UPDATE cr_projects SET generation=generation+1 WHERE project=?", self.name
            )
        self.db.execute(
            """INSERT INTO cr_events(project,sequence,stamp,actor,action,subject,detail)
             SELECT ?, COALESCE(MAX(sequence),0)+1, ?, ?, ?, ?, ?
             FROM cr_events WHERE project=?""",
            self.name,
            time.time(),
            self.actor,
            action,
            subject,
            detail,
            self.name,
        )

    def edit(self) -> None:
        """Reading a publication cannot grant write access."""
        _require(self.role != "viewer")

    def manage(self) -> None:
        """Only maintainers or owners may make records visible to other members."""
        _require(self.role in _MANAGERS)

    def records(
        self,
        *,
        revision: str | None = None,
        kind: str | None = None,
        query: str = "",
        limit: int = 1,
        offset: int = 0,
    ) -> list[tuple[_Row, list[str]]]:
        """Apply the same row predicate to searches, transfers, graph nodes and lookups."""
        rows = self.db.execute(
            """
            SELECT r.revision,r.kind,r.record_key,r.version,r.title,r.creator,r.created_at,
              EXISTS(SELECT 1 FROM cr_access a WHERE a.project=r.project
                    AND a.root=r.revision AND a.audience='*'),r.blocks
            FROM cr_records r WHERE r.project=?
              AND (CAST(? AS TEXT) IS NULL OR r.revision=?)
              AND (CAST(? AS TEXT) IS NULL OR r.kind=?)
              AND r.terms LIKE ? ESCAPE '!'
              AND (?=1 OR (?=1 AND r.creator=?) OR EXISTS(
                 SELECT 1 FROM cr_access a WHERE a.project=r.project
                   AND a.revision=r.revision AND a.audience IN ('*',?)))
            ORDER BY r.created_at DESC,r.revision LIMIT ? OFFSET ?""",
            self.name,
            revision,
            revision,
            kind,
            kind,
            "%" + query.casefold().replace("!", "!!").replace("%", "!%").replace("_", "!_") + "%",
            int(self.role in _MANAGERS),
            int(self.role == "contributor"),
            self.actor,
            self.actor,
            limit,
            offset,
        )
        keys = ("revision", "kind", "key", "version", "title", "creator", "created_at")
        return [
            (dict(zip(keys, row[:7], strict=True), published=bool(row[7])), json.loads(row[8]))
            for row in rows
        ]

    def lookup(self, revision: str) -> tuple[_Row, list[str]]:
        """Require membership and current visibility before revealing any revision."""
        _require(bool(_REF.fullmatch(revision)))
        rows = self.records(revision=revision)
        _require(bool(rows))
        return rows[0]

    def graph(self, revision: str, *, reverse: bool = False) -> _Row:
        """Walk only visible nodes. Repeated occurrences retain all their edges."""
        pending = [revision]
        visited = set()
        nodes = []
        edges = []
        while pending:
            ref = pending.pop()
            if ref in visited:
                continue
            visited.add(ref)
            nodes.append(self.lookup(ref)[0])
            _require(len(nodes) <= _MAX_GRAPH, "Graph exceeds the project traversal bound.")
            if reverse:
                # Apply the record ACL in SQL, before traversal or size accounting.
                rows = self.db.execute(
                    """SELECT e.source,e.target,e.role,e.ordinal,e.coefficient
                       FROM cr_edges e JOIN cr_records r
                       ON r.project=e.project AND r.revision=e.source
                       WHERE e.project=? AND e.target=?
                       AND (?=1 OR (?=1 AND r.creator=?) OR EXISTS(
                         SELECT 1 FROM cr_access a WHERE a.project=r.project
                         AND a.revision=r.revision AND a.audience IN ('*',?)))
                       ORDER BY e.source,e.ordinal""",
                    self.name,
                    ref,
                    int(self.role in _MANAGERS),
                    int(self.role == "contributor"),
                    self.actor,
                    self.actor,
                )
            else:
                rows = self.db.execute(
                    """SELECT source,target,role,ordinal,coefficient FROM cr_edges
                       WHERE project=? AND source=? ORDER BY ordinal""",
                    self.name,
                    ref,
                )
            for source, target, role, ordinal, coefficient in rows:
                pending.append(source if reverse else target)
                edges.append(
                    {
                        "source": source,
                        "target": target,
                        "role": role,
                        "ordinal": ordinal,
                        "coefficient": coefficient,
                    }
                )
                _require(len(edges) <= _MAX_GRAPH, "Too many relationships for one graph.")
        return {"nodes": nodes, "edges": edges}

    def preview(self, revision: str, audience: str) -> _Row:
        """Review all dependencies against the current membership and publication policy."""
        self.manage()
        if audience != "*":
            self.db.member(self.name, _name(audience))
        graph = self.graph(revision)
        policy = [self.name, self.actor, self.generation, audience, revision, graph]
        return {"approval": digest(policy), "records": graph["nodes"], "audience": audience}


def index_record(
    db: Session, project: str, doc: Document, creator: str, created: float, parts: list[str]
) -> None:
    """Build the relational index from immutable verified content, including during recovery."""
    revision = doc.revision
    terms = " ".join((revision, doc.key, doc.version, doc.title, doc.keywords())).casefold()
    db.execute(
        "INSERT INTO cr_records VALUES(?,?,?,?,?,?,?,?,?,?)",
        project,
        revision,
        doc.kind,
        doc.key,
        doc.version,
        doc.title,
        creator,
        created,
        terms,
        json.dumps(parts),
    )


def index_edges(db: Session, project: str, doc: Document) -> None:
    """Install only relationships and chunk references declared in the verified record."""
    revision = doc.revision
    db.many(
        "INSERT INTO cr_edges VALUES(?,?,?,?,?,?)",
        [(project, revision, e.target, e.role, e.ordinal, e.coefficient) for e in doc.edges()],
    )
    if isinstance(doc, Artifact):
        db.many(
            "INSERT INTO cr_chunks VALUES(?,?,?,?)",
            [(project, revision, i, key) for i, key in enumerate(doc.payload.chunks)],
        )


class Team:
    """Trusted API for a single workstation or authenticated service process."""

    def __init__(self, database: Database, objects: Objects) -> None:
        """Use one fixed storage domain controlled by the server operator."""
        self.database = database
        self.objects = objects

    @classmethod
    def local(cls, root: Path) -> Team:
        """Use the same contracts with private SQLite and local objects."""
        return cls(Database(root=root), LocalObjects(root / "objects"))

    @contextmanager
    def _project(self, project: str, actor: str, epoch: int | None = None) -> Iterator[_Project]:
        """Fence operations across access changes without holding locks during I/O."""
        with self.database.transaction() as db:
            role, generation = db.member(project, actor)
            _require(
                epoch is None or epoch == generation, "Access changed. Review the request again."
            )
            yield _Project(db, project, actor, role, generation)

    def call(self, actor: str, action: str, **fields: Any) -> _Row:
        """A backup error after commit is never reported as a failed submission."""
        from chemrefine.project_backup import checkpoint

        response = self._dispatch(actor, action, **fields)
        if action in ("put", "grant", "revoke", "publish", "withdraw", "limit"):
            try:
                checkpoint(self, fields["project"])
            except (OSError, ChemRefineError, ValueError, TypeError):
                response["backup_warning"] = (
                    "Change saved. Last backup could not be verified. Check project storage."
                )
        return response

    def _dispatch(self, actor: str, action: str, **fields: Any) -> _Row:
        """Dispatch only listed operations. Actor comes from the trusted transport."""
        try:
            _name(actor)
            if action == "projects" and not fields:
                with self.database.transaction() as db:
                    return {
                        "actor": actor,
                        "projects": [
                            {"project": p, "role": r}
                            for p, r in db.execute(
                                "SELECT project,authority FROM cr_members "
                                "WHERE actor=? ORDER BY project",
                                actor,
                            )
                        ],
                    }
            project = _name(fields.pop("project"))
            if action == "create" and not fields:
                with self.database.transaction() as db:
                    row = db.execute(
                        "INSERT INTO cr_projects VALUES(?,?,0) ON CONFLICT DO NOTHING",
                        project,
                        actor,
                    )
                    _require(row.rowcount == 1, "Project already exists.")
                    db.execute("INSERT INTO cr_members VALUES(?,?,'owner')", project, actor)
                    _Project(db, project, actor, "owner", 0).event("create", project)
                return {"project": project, "role": "owner"}
            if action in ("usage", "limit"):
                return self._capacity(project, actor, action, **fields)
            if action == "put":
                return self._put(project, actor, **fields)
            if action == "stage":
                return self._stage(project, actor, **fields)
            if action == "fetch":
                return self._fetch(project, actor, **fields)
            if action == "get":
                return self._get(project, actor, **fields)
            with self._project(project, actor) as scope:
                return self._control(scope, action, **fields)
        except (ValueError, TypeError, KeyError, OverflowError, RecursionError):
            raise ConfigError("Invalid project operation or arguments.") from None

    def _capacity(self, project: str, actor: str, action: str, *, size: int | None = None) -> _Row:
        """Backfill legacy object sizes without holding a database lock during object I/O."""
        with self._project(project, actor) as s:
            s.manage()
            if action == "limit":
                _require(
                    s.role == "owner" and type(size) is int and 0 <= size <= 2**53 - 1,
                    "Only the owner can set a nonnegative storage limit.",
                )
            known = {
                row[0]
                for row in s.db.execute("SELECT digest FROM cr_storage WHERE project=?", project)
            }
            refs = {
                row[0]
                for row in s.db.execute(
                    "SELECT digest FROM cr_chunks WHERE project=? UNION "
                    "SELECT digest FROM cr_receipts WHERE project=?",
                    project,
                    project,
                )
            }
            for row in s.db.execute("SELECT blocks FROM cr_records WHERE project=?", project):
                refs.update(json.loads(row[0]))
        missing = {ref: len(self.objects.get(project, ref)) for ref in refs - known}
        with self._project(project, actor, s.generation) as current:
            if missing:
                current.db.reserve(project, missing)
            result = current.db.capacity(project)
            if action == "limit":
                _require(
                    not size or size >= result["bytes"], "Limit is below the reserved storage."
                )
                current.db.execute(
                    "INSERT INTO cr_limits VALUES(?,?) ON CONFLICT(project) "
                    "DO UPDATE SET bytes_limit=excluded.bytes_limit",
                    project,
                    size,
                )
                current.event("limit", project, str(size), policy=True)
                result = current.db.capacity(project)
            return dict(result)

    def _control(
        self,
        s: _Project,
        action: str,
        *,
        revision: str = "",
        query: str = "",
        kind: str | None = None,
        limit: int = 50,
        offset: int = 0,
        user: str = "",
        role: str = "",
        audience: str = "*",
        approve: str = "",
        reverse: bool = False,
    ) -> _Row:
        """Execute metadata operations in one serialized project transaction."""
        _page(limit, offset)
        if action == "search":
            _require(
                isinstance(query, str)
                and len(query) <= 256
                and "\x00" not in query
                and kind in (None, "dataset", "workflow", "artifact", "result")
            )
            return {
                "records": [
                    r for r, _ in s.records(query=query, kind=kind, limit=limit, offset=offset)
                ]
            }
        if action == "graph":
            _require(type(reverse) is bool and bool(_REF.fullmatch(revision)))
            return s.graph(revision, reverse=reverse)
        if action in ("grant", "revoke"):
            _require(s.role == "owner")
            _name(user)
            current = s.db.execute(
                "SELECT authority FROM cr_members WHERE project=? AND actor=?", s.name, user
            ).fetchone()
            _require(not current or current[0] != "owner", "The project owner is fixed.")
            if action == "grant":
                _require(role in ("contributor", "viewer", "maintainer"), "Invalid project role.")
                s.db.execute(
                    """INSERT INTO cr_members VALUES(?,?,?) ON CONFLICT(project,actor)
                              DO UPDATE SET authority=excluded.authority""",
                    s.name,
                    user,
                    role,
                )
            else:
                _require(bool(current))
                s.db.execute("DELETE FROM cr_access WHERE project=? AND audience=?", s.name, user)
                s.db.execute("DELETE FROM cr_members WHERE project=? AND actor=?", s.name, user)
            s.event(action, user, role if action == "grant" else "", policy=True)
            return {"user": user, "role": role if action == "grant" else None}
        s.manage()
        if action == "members":
            return {
                "members": [
                    {"user": u, "role": r}
                    for u, r in s.db.execute(
                        "SELECT actor,authority FROM cr_members WHERE project=? ORDER BY actor",
                        s.name,
                    )
                ]
            }
        if action == "releases":
            return {
                "releases": [
                    {"revision": root, "audience": who, "records": count}
                    for root, who, count in s.db.execute(
                        """SELECT root,audience,count(*) FROM cr_access WHERE project=?
                   GROUP BY root,audience ORDER BY root,audience LIMIT ? OFFSET ?""",
                        s.name,
                        limit,
                        offset,
                    )
                ]
            }
        if action == "audit":
            keys = ("sequence", "stamp", "actor", "action", "subject", "detail")
            return {
                "events": [
                    dict(zip(keys, row, strict=True))
                    for row in s.db.execute(
                        """SELECT sequence,stamp,actor,action,subject,detail FROM cr_events
                   WHERE project=? ORDER BY sequence DESC LIMIT ? OFFSET ?""",
                        s.name,
                        limit,
                        offset,
                    )
                ]
            }
        if action == "preview":
            return s.preview(revision, audience)
        if action == "publish":
            preview = s.preview(revision, audience)
            _require(
                approve == preview["approval"],
                "Publication changed. Review all dependencies again.",
            )
            s.db.many(
                "INSERT INTO cr_access VALUES(?,?,?,?) ON CONFLICT DO NOTHING",
                [(s.name, audience, revision, record["revision"]) for record in preview["records"]],
            )
        elif action == "withdraw":
            s.lookup(revision)
            removed = s.db.execute(
                "DELETE FROM cr_access WHERE project=? AND root=? AND audience=?",
                s.name,
                revision,
                audience,
            )
            _require(removed.rowcount > 0, "No matching publication.")
        else:
            raise ConfigError("Unknown project operation.")
        s.event(action, revision, audience, policy=True)
        return {"revision": revision, "audience": audience}

    def _read(self, project: str, revision: str, blocks: list[str]) -> Document:
        """Read the verified document bytes before using embedded references."""
        data = b"".join(self.objects.get(project, b) for b in blocks)
        doc = parse_document(json.loads(data))
        if doc.revision != revision or canonical(doc.model_dump(mode="json")) != data:
            raise CacheError("Project document does not match the requested revision.")
        return doc

    def _get(self, project: str, actor: str, revision: str) -> _Row:
        """Read one authorized document and check visibility again before returning it."""
        with self._project(project, actor) as s:
            summary, blocks = s.lookup(revision)
        doc = self._read(project, revision, blocks)
        with self._project(project, actor, s.generation):
            return {"summary": summary, "document": doc.model_dump(mode="json")}

    def _stage(self, project: str, actor: str, data: str) -> _Row:
        """Issue proof of upload only after a verified write in the caller's project."""
        body = base64.b64decode(data, validate=True)
        _require(0 < len(body) <= CHUNK_BYTES, "Invalid block size.")
        with self._project(project, actor) as s:
            s.edit()
            s.db.reserve(project, {hashlib.sha256(body).hexdigest(): len(body)})
        key = self.objects.put(project, body)
        with self._project(project, actor, s.generation) as current:
            current.db.execute(
                "INSERT INTO cr_receipts VALUES(?,?,?) ON CONFLICT DO NOTHING", project, actor, key
            )
        return {"digest": key}

    def _fetch(self, project: str, actor: str, revision: str, index: int) -> _Row:
        """Never disclose or read a chunk from an inaccessible record."""
        _require(type(index) is int and 0 <= index < 2**31)
        with self._project(project, actor) as s:
            s.lookup(revision)
            row = s.db.execute(
                "SELECT digest FROM cr_chunks WHERE project=? AND revision=? AND ordinal=?",
                project,
                revision,
                index,
            ).fetchone()
            _require(bool(row))
        data = self.objects.get(project, row[0])
        with self._project(project, actor, s.generation):
            return {"data": base64.b64encode(data).decode()}

    def _put(self, project: str, actor: str, document: _Row) -> _Row:
        """Validate closure and stage immutable content before committing one record."""
        doc = parse_document(document)
        revision = doc.revision
        edges = doc.edges()
        dependencies = dict.fromkeys(e.target for e in edges)
        with self._project(project, actor) as s:
            s.edit()
            targets = {ref: s.lookup(ref) for ref in dependencies}
            if isinstance(doc, Result) and doc.workflow:
                _require(
                    targets[doc.workflow][0]["kind"] == "workflow", "Expected a workflow revision."
                )
            if isinstance(doc, Artifact):
                receipts = {
                    r[0]
                    for r in s.db.execute(
                        "SELECT digest FROM cr_receipts WHERE project=? AND actor=?", project, actor
                    )
                }
                _require(set(doc.payload.chunks) <= receipts, "Upload all artifact chunks first.")
        if isinstance(doc, Dataset):
            # Stream the pinned sources one at a time. A dataset can span far
            # more numerical data than can be held in the coordinator's memory.
            groups: dict[str, list[Member]] = {}
            for m in doc.members:
                groups.setdefault(m.result, []).append(m)
            for ref, members in groups.items():
                source = self._read(project, ref, targets[ref][1])
                validate_dependencies(
                    doc.model_copy(update={"members": tuple(members)}), {ref: source}
                )
        if isinstance(doc, Artifact):
            verify(doc.payload, lambda key: self.objects.get(project, key))
        data = canonical(doc.model_dump(mode="json"))
        with self._project(project, actor, s.generation) as storage:
            storage.db.reserve(
                project,
                {
                    hashlib.sha256(block).hexdigest(): len(block)
                    for i in range(0, len(data), CHUNK_BYTES)
                    for block in [data[i : i + CHUNK_BYTES]]
                },
            )
        parts = [
            self.objects.put(project, data[i : i + CHUNK_BYTES])
            for i in range(0, len(data), CHUNK_BYTES)
        ]
        with self._project(project, actor, s.generation) as current:
            db = current.db
            existing = db.execute(
                """SELECT revision FROM cr_records WHERE project=? AND kind=?
                                  AND record_key=? AND version=?""",
                project,
                doc.kind,
                doc.key,
                doc.version,
            ).fetchone()
            if existing:
                _require(existing[0] == revision, "Record version conflict. Choose a new version.")
                current.lookup(revision)
                return {"created": False, "revision": revision}
            index_record(db, project, doc, actor, time.time(), parts)
            index_edges(db, project, doc)
            current.event("put", revision, doc.kind)
        return {"created": True, "revision": revision}
