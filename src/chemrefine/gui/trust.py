"""Native Builder execution reviews. A review freezes a decision, never executes a file."""

from __future__ import annotations

import hashlib
import json
import re
import secrets
import threading
import time
from pathlib import Path
from typing import Any

from chemrefine import compute, io, scaffold
from chemrefine.config import STEP_OPTION_PATHS, load_config
from chemrefine.errors import ConfigError

Row = dict[str, Any]
_CREDENTIALS = re.compile(
    rb"(?i)-----BEGIN [^-]*PRIVATE KEY-----|\b(?:AKIA|ASIA)[A-Z0-9]{16}\b|"
    rb"""(?:api[_-]?key|secret|token|password|authorization)["']?\s*[:=]\s*["'][^"'\r\n]{8,}"""
)


def _digest(file: Path, *, code: bool) -> str:
    """Digest large seeds in chunks. Refuse embedded credential literals in executable inputs."""
    if io.absent(file):
        return "missing"
    if not io.file_there(file):
        raise ConfigError("Review requires a regular file for each input.")
    previous = b""
    digest = hashlib.sha256()
    with file.open("rb") as stream:
        while chunk := stream.read(1024**2):
            if code and _CREDENTIALS.search(previous + chunk):
                raise ConfigError(
                    "Possible credential in a workflow or template. Remove it and link the "
                    "account in Compute, then review again."
                )
            previous = chunk[-256:]
            digest.update(chunk)
    return digest.hexdigest()


def summary(options: Row) -> Row:
    """Use the runtime's own resolver, template planner and selected machine settings."""
    try:
        source = io.expand_user_path(options["config_path"]).resolve()
        config_digest = _digest(source, code=True)
        cfg = load_config(source)
        seed = cfg.input or cfg.default_input()
        files = {seed: "seed"}
        if io.dir_there(seed):
            files = dict.fromkeys(io.gather_output_files(seed, "*.xyz"), "seed")
        for step in cfg.steps:
            for key in STEP_OPTION_PATHS:
                if value := (step.options or {}).get(key):
                    files[Path(value)] = "option"
        for template in scaffold.plan_templates(cfg):
            files[template.path] = template.kind
        items = [(str(source), config_digest)]
        roles = []
        for file, kind in files.items():
            checksum = _digest(file, code=kind in ("step", "slurm-header"))
            items.append((str(file.resolve()), checksum))
            roles.append({"file": file.name, "kind": kind, "missing": checksum == "missing"})
        profile = options["compute_profile"]
        target = compute.get_target(profile).model_dump() if profile else {}
        data = json.dumps([options, items, target], sort_keys=True).encode()
    except (OSError, ValueError, RuntimeError, TypeError):
        raise ConfigError("Review could not read this workflow and its inputs.") from None
    return {
        "digest": hashlib.sha256(data).hexdigest(),
        "files": roles,
        "programs": len(cfg.executables),
        "steps": len(cfg.steps),
        "dispatch": target.get("kind", cfg.dispatch),
    }


class Reviews:
    """Single-use, short-lived decisions scoped to the authenticated app session."""

    def __init__(self) -> None:
        self._lock = threading.Lock()
        self._active: tuple[str, float, str] | None = None

    def preview(self, options: Row) -> Row:
        """Review does not create an execution, watch, write or allocation."""
        info = summary(options)
        grant = secrets.token_hex(32)
        with self._lock:
            self._active = (grant, time.monotonic() + 300, info["digest"])
        return {**info, "ticket": grant}

    def consume(self, options: Row, ticket: object) -> None:
        """Invalidate the ticket before re-reading inputs or handing control to the runner."""
        with self._lock:
            if not self._active or ticket != self._active[0] or time.monotonic() >= self._active[1]:
                raise ConfigError("Review the trusted workflow again before starting it.")
            _, _, digest = self._active
            self._active = None
        if summary(options)["digest"] != digest:
            raise ConfigError("Workflow, target or files changed. Review again before starting.")
