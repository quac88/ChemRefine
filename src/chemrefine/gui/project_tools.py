"""Trusted desktop operations on immutable revisions, kept separate from job submission."""

from __future__ import annotations

import hashlib
from pathlib import Path
from typing import Any, Literal

from pydantic import Field, ValidationError

from chemrefine import io, project_backup, team, team_connection
from chemrefine import remote_wire as wire
from chemrefine.errors import ConfigError
from chemrefine.team_client import Client, connect
from chemrefine.team_records import Result, Workflow, checkout


class _Maintenance(wire.Record):
    """Only new destination folders and new restore IDs are accepted."""

    action: Literal["backup", "verify", "restore", "retention"]
    project: project_backup.Name
    folder: str = Field(default="", max_length=4096)
    target: project_backup.Name | None = None
    keep: int = Field(default=0, ge=0, le=30)
    digest: wire.Digest | None = None
    confirm: bool = False


class _Inspect(wire.Record):
    """Use the project connection already selected by the session."""

    action: Literal["files", "checkout", "compare"]
    remote: bool
    project: project_backup.Name
    revision: wire.Digest
    other: wire.Digest | None = None
    folder: str = Field(default="", max_length=4096)
    approve: wire.Digest | None = None
    confirm: bool = False


def _read(client: Client, project: str, revision: str) -> team.Document:
    """Enforce the selected revision even when a remote response changes in flight."""
    data = client.call("get", project=project, revision=revision)
    document = team.parse_document(data["document"])
    if document.revision != revision:
        raise ConfigError("The selected project revision changed.")
    return document


def _files(doc: Workflow) -> dict[str, str]:
    """Detect exact file changes without returning script contents."""
    return {f.path: hashlib.sha256(f.text.encode()).hexdigest() for f in doc.files}


def _inspect(req: _Inspect) -> dict[str, Any]:
    """Recreate a private study, or compare metadata with a second authorized revision."""
    client = team_connection.desktop_client() if req.remote else connect()
    source = _read(client, req.project, req.revision)
    if req.action == "compare":
        if not req.other or req.other == req.revision:
            raise ConfigError("Select two different revisions.")
        previous = _read(client, req.project, req.other)
        if previous.kind != source.kind:
            raise ConfigError("Compare revisions of the same record kind.")
        left = previous.model_dump(mode="json")
        right = source.model_dump(mode="json")
        changed = sorted(k for k in left if left[k] != right[k])
        files = []
        if isinstance(previous, Workflow) and isinstance(source, Workflow):
            a, b = _files(previous), _files(source)
            files = sorted(k for k in set(a) | set(b) if a.get(k) != b.get(k))
        return {
            "changed": changed,
            "files": files,
            "left": previous.title,
            "right": source.title,
            "prior": req.other,
            "revision": req.revision,
        }
    if isinstance(source, Result) and source.workflow:
        source = _read(client, req.project, source.workflow)
    if not isinstance(source, Workflow):
        raise ConfigError("Choose a workflow or a result with a pinned workflow.")
    summary = {
        "workflow": source.revision,
        "files": _files(source),
        "title": source.title,
        "dependencies": len(source.inputs),
    }
    if req.action == "files":
        return summary
    if not req.confirm or req.approve != source.revision or not req.folder.strip():
        raise ConfigError("Review and confirm this exact workflow first.")
    path = io.expand_user_path(req.folder).resolve(strict=True) / ("study-" + source.revision[:12])
    checkout(source, path)
    return {**summary, "path": str(path / "input.yaml")}


def handle(data: dict[str, Any]) -> dict[str, Any]:
    """Perform a single owner-selected local operation or read a permitted project revision."""
    try:
        if data.get("action") in ("files", "checkout", "compare"):
            return _inspect(_Inspect.model_validate(data))
        req = _Maintenance.model_validate(data)
    except (ValidationError, ValueError, TypeError, KeyError, OSError):
        raise ConfigError("Review the project, revision and private destination.") from None
    if req.action != "retention" and (
        not req.folder.strip() or not Path(io.expand_home(req.folder)).is_absolute()
    ):
        raise ConfigError("Choose an absolute local folder.")
    if req.action == "verify":
        return project_backup.inspect(io.expand_user_path(req.folder))
    if not req.confirm:
        raise ConfigError("Confirm this project storage operation.")
    service = project_backup.operator(False)
    if req.action == "retention":
        return project_backup.configure(service, req.project, "local", req.keep)
    folder = io.expand_user_path(req.folder)
    if req.action == "backup":
        return project_backup.backup(
            service, req.project, "local", folder / ("ChemRefine-" + req.project)
        )
    if not req.target or not req.digest:
        raise ConfigError("Verify the snapshot and choose a new project ID first.")
    return project_backup.restore(service, folder, req.target, "local", req.digest)
