"""Project selector and session-bound reviews for local or preconfigured team services."""

from __future__ import annotations

import hmac
import secrets
from typing import TYPE_CHECKING, Annotated, Any, Literal, Self

from flask import Blueprint, Response, current_app, request
from pydantic import BaseModel, ConfigDict, Field, ValidationError, model_validator

from chemrefine import compute
from chemrefine.catalog import Catalog, default_root
from chemrefine.catalog_models import Digest, canonical
from chemrefine.errors import ConfigError

if TYPE_CHECKING:
    from chemrefine.team_client import Client

routes = Blueprint("team", __name__, url_prefix="/api/team")
_Slug = Annotated[str, Field(pattern=r"^[A-Za-z0-9][A-Za-z0-9_.-]{0,63}$")]
_MAX_BODY = 256 * 1024
_PAGE = 25


@routes.after_request
def private(response: Response) -> Response:
    """Revision details and approvals are private to this GUI."""
    response.cache_control.no_store = True
    return response


class _Fields(BaseModel):
    """Reject unknown or coercible inputs, including remote URLs and credential overrides."""

    model_config = ConfigDict(strict=True, extra="forbid", hide_input_in_errors=True)


class _Connection(_Fields):
    """The GUI process owns both connection configurations."""

    remote: bool

    @classmethod
    def read(cls) -> Self:
        """Bound the request before parsing. Report no invalid field values to clients."""
        body = request.stream.read(_MAX_BODY + 1)
        if request.args or len(body) > _MAX_BODY:
            raise ConfigError("Expected a bounded project request without query parameters.")
        try:
            return cls.model_validate(compute.decode_object(body))
        except ValidationError:
            raise ConfigError("Invalid project request. Check the supplied fields.") from None

    def client(self) -> Client:
        """Connect only when the user visits Projects or explicitly selects the team service."""
        from chemrefine.team_client import connect

        if self.remote and current_app.config["CHEMREFINE_DESKTOP"]:
            from chemrefine.team_connection import desktop_client

            return desktop_client()
        return connect(remote=self.remote)


class _Project(_Connection):
    """An existing project or the proposed name of a new project."""

    project: _Slug


class _Search(_Project):
    """A page of visible records from one project."""

    query: str = Field("", max_length=128, pattern=r"^[^\x00-\x1f]*$")
    kind: Literal["result", "workflow", "dataset", "artifact"] | None = None
    offset: int = Field(0, ge=0, le=1_000_000_000)


class _Record(_Project):
    """Read one immutable version by its complete digest."""

    revision: Digest


class _Create(_Fields):
    """Create a new project under the configured identity."""

    kind: Literal["create"]


class _Workflow(_Fields):
    """Register an installed library bundle, never workflow content from a request."""

    kind: Literal["workflow"]
    identifier: _Slug


class _SavedWorkflow(_Fields):
    """Freeze one explicitly reviewed directory without unrelated files or run outputs."""

    kind: Literal["working"]
    path: str = Field(min_length=1, max_length=4096)
    key: _Slug
    version: _Slug
    title: str = Field(min_length=1, max_length=128)


class _Result(_Fields):
    """Copy one validated local result and optionally link a project workflow."""

    kind: Literal["result"]
    revision: Digest
    workflow: Digest | None = None


class _Selection(_Fields):
    """One ordered occurrence in a dataset."""

    result: Digest
    step: int = Field(ge=1)
    ordinal: int = Field(ge=0)
    split: Literal["train", "validation", "test", "unspecified"]


class _Dataset(_Fields):
    """Freeze membership in the user-selected order."""

    kind: Literal["dataset"]
    key: _Slug
    version: _Slug
    title: str = Field(min_length=1, max_length=128)
    members: list[_Selection] = Field(min_length=1, max_length=1000)


class _Visibility(_Fields):
    """Release or withdraw a particular project revision."""

    kind: Literal["publish", "withdraw"]
    revision: Digest


class _Member(_Fields):
    """Only an owner can change membership."""

    kind: Literal["grant", "revoke"]
    user: _Slug
    role: Literal["maintainer", "contributor", "viewer"] | None = None

    @model_validator(mode="after")
    def assignment(self) -> Self:
        """Reject incomplete grants before any connection."""
        if (self.kind == "grant") != (self.role is not None):
            raise ValueError("Use a role only to grant access.")
        return self


class _Quota(_Fields):
    """An explicit total reservation limit in bytes, or zero for unlimited."""

    kind: Literal["limit"]
    size: int = Field(ge=0, le=2**53 - 1)


class _Proposal(_Project):
    """A closed set of selectors. Documents and service approvals stay server-side."""

    change: (
        _Create | _Workflow | _SavedWorkflow | _Result | _Dataset | _Visibility | _Member | _Quota
    ) = Field(discriminator="kind")


class _Confirmation(_Proposal):
    """The signed review, rechecked against the session and live project before writing."""

    approval: Digest


def _identity(client: Client) -> str:
    """Expose a session-specific destination marker without a reusable credential digest."""
    key = current_app.extensions["team_review_key"]
    return hmac.digest(key, client.identity.encode(), "sha256").hex()


@routes.post("/projects")
def projects() -> dict[str, Any]:
    """Return only the configured identity and visible project roles."""
    client = _Connection.read().client()
    return {**client.call("projects"), "identity": _identity(client)}


@routes.post("/search")
def search() -> dict[str, Any]:
    """Look up a project page without exposing the service's access configuration."""
    args = _Search.read()
    page = args.client().call(
        "search",
        project=args.project,
        query=args.query,
        kind=args.kind,
        limit=_PAGE + 1,
        offset=args.offset,
    )
    rows = page["records"]
    return {"records": rows[:_PAGE], "more": len(rows) > _PAGE, "limit": _PAGE}


@routes.post("/get")
def detail() -> dict[str, Any]:
    """Inspect one authorized record."""
    args = _Record.read()
    from chemrefine.role_bridge import metadata

    row = args.client().call("get", project=args.project, revision=args.revision)
    return {**row, **metadata(row["document"])}


@routes.post("/graph")
def graph() -> dict[str, Any]:
    """Inspect one revision's visible dependencies in their recorded order."""
    args = _Record.read()
    return args.client().call("graph", project=args.project, revision=args.revision)


def _prepare(args: _Proposal, client: Client) -> tuple[dict[str, Any], str, dict[str, Any]]:
    """Regenerate both the display and the exact action. No proposed content leaves the host."""
    from chemrefine.team_records import Dataset, Member, Result, bundled_workflow

    change = args.change
    access = client.call("projects")
    review = {
        "project": args.project,
        "actor": access["actor"],
        "identity": _identity(client),
        "remote": args.remote,
        "kind": change.kind,
    }
    roles = {item["project"]: item["role"] for item in access["projects"]}
    if isinstance(change, _Create):
        if args.project in roles:
            raise ConfigError("That project already exists. Select it from the project list.")
        return review, "create", {}
    role = roles.get(args.project)
    if role not in ("owner", "maintainer", "contributor"):
        raise ConfigError("This project requires write access.")
    review["role"] = role
    if isinstance(change, (_Member, _Quota)):
        if role != "owner":
            raise ConfigError("Only the project owner can change this policy.")
        if isinstance(change, _Quota):
            usage = client.call("usage", project=args.project)
            if change.size and change.size < usage["bytes"]:
                raise ConfigError("The limit is smaller than the reserved storage.")
            review.update(usage=usage, size=change.size)
            return review, "limit", {"size": change.size}
        previous = {
            r["user"]: r["role"] for r in client.call("members", project=args.project)["members"]
        }
        if previous.get(change.user) == "owner" or (
            change.kind == "revoke" and change.user not in previous
        ):
            raise ConfigError("Review this project member and role.")
        review.update(user=change.user, prior=previous.get(change.user), authority=change.role)
        return (
            review,
            change.kind,
            {"user": change.user, **({"role": change.role} if change.role else {})},
        )
    if isinstance(change, _Visibility):
        if role == "contributor":
            raise ConfigError("Only a maintainer or owner can change project visibility.")
        selector = {"project": args.project, "revision": change.revision}
        if change.kind == "publish":
            plan = client.call("preview", **selector)
            review["records"] = plan["records"]
            return review, "publish", {"revision": change.revision, "approve": plan["approval"]}
        review["records"] = [client.call("get", **selector)["summary"]]
        return review, "withdraw", {"revision": change.revision}

    record: Any
    if isinstance(change, _Workflow):
        record = bundled_workflow(change.identifier)
        review["files"] = [f.path for f in record.files]
    elif isinstance(change, _SavedWorkflow):
        from chemrefine import io
        from chemrefine.team_records import read_workflow

        path = io.expand_user_path(change.path)
        if path.name != "input.yaml":
            raise ConfigError("Choose a saved input.yaml with its portable inputs.")
        record = read_workflow(
            path.parent, key=change.key, version=change.version, title=change.title
        )
        review["files"] = [file.path for file in record.files]
    elif isinstance(change, _Result):
        local = Catalog(default_root()).get(change.revision)
        record = Result(manifest=local, workflow=change.workflow)
        review["local"] = local.summary()
    else:
        record = Dataset(
            key=change.key,
            version=change.version,
            title=change.title,
            members=tuple(Member(**entry.model_dump()) for entry in change.members),
        )
        review["count"] = len(record.members)
    document = record.model_dump(mode="json")
    review.update(
        title=record.title,
        key=record.key,
        version=record.version,
        revision=record.revision,
        size=len(canonical(document)),
    )
    return review, "put", {"document": document}


def _action(args: _Proposal) -> dict[str, Any]:
    """Bind destination, role, ordered selectors, complete content and publication closure."""
    client = args.client()
    try:
        review, action, fields = _prepare(args, client)
    except ValidationError:
        raise ConfigError(
            "Invalid project record. Check the name, version and selections."
        ) from None
    request_data = args.model_dump(mode="json", exclude={"approval"})
    signed = canonical([request_data, review, action, fields])
    approval = hmac.digest(current_app.extensions["team_review_key"], signed, "sha256").hex()
    if not isinstance(args, _Confirmation):
        return {"review": review, "approval": approval}
    if not secrets.compare_digest(approval, args.approval):
        raise ConfigError("The project, inputs or publication changed. Review this action again.")
    return client.call(action, project=args.project, **fields)


@routes.post("/review")
def review_change() -> dict[str, Any]:
    """Preview a project change with no write privileges for the resulting browser data."""
    return _action(_Proposal.read())


@routes.post("/confirm")
def confirm_change() -> dict[str, Any]:
    """Perform exactly one explicitly approved project operation."""
    return _action(_Confirmation.read())


@routes.post("/management")
def management() -> dict[str, Any]:
    """Read permissions, recent events, storage and backup controls on explicit request."""
    args = _Project.read()
    client = args.client()
    data = {
        **client.call("members", project=args.project),
        **client.call("usage", project=args.project),
        **client.call("audit", project=args.project, limit=25),
    }
    if not args.remote and current_app.config["CHEMREFINE_DESKTOP"]:
        from chemrefine.project_backup import operator, policy

        data["backups"] = policy(operator(False), args.project)
    return data
