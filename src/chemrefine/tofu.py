"""Explicit, operator-run OpenTofu deployments with private local state.

A trusted, flat root module describes one managed resource per SSH alias. All
provider handling stays in OpenTofu. The workflow runner cannot supply modules,
override backend settings, or turn an inventory read into a provisioning call.
"""

from __future__ import annotations

import fcntl
import hashlib
import json
import os
import re
import secrets
import shutil
import stat
import subprocess
import tempfile
from collections.abc import Iterator
from contextlib import contextmanager
from dataclasses import dataclass
from functools import cached_property
from pathlib import Path
from typing import Any

from chemrefine import io
from chemrefine.errors import ConfigError, WriteRefusedError

_LIMIT = 256
_MODULE_LIMIT = 4 * 1024 * 1024
_PLAN = "reviewed.tfplan"
_CHECK = "refresh.tfplan"
_STATE = "terraform.tfstate"
_BACKEND = "chemrefine_backend.tf"
_LOCAL = b'terraform {\n  backend "local" {\n    path = "terraform.tfstate"\n  }\n}\n'
_ALLOWED = (
    "HOME",
    "PATH",
    "USER",
    "LANG",
    "SSL_CERT_FILE",
    "AWS_PROFILE",
    "AWS_CONFIG_FILE",
    "AWS_SHARED_CREDENTIALS_FILE",
    "GOOGLE_APPLICATION_CREDENTIALS",
    "CLOUDSDK_CONFIG",
)
_CHANGED = "OpenTofu inputs changed. Restore the pinned module, state and tools before retrying."
_VERIFY = "Check provider resources and local state, then inspect chemrefine tofu status."


def _digest(data: object) -> str:
    """Fingerprint a JSON value without retaining its provider data."""
    return hashlib.sha256(json.dumps(data, sort_keys=True, allow_nan=False).encode()).hexdigest()


def _regular(path: Path) -> os.stat_result:
    """Keep symlinks, hard links, special files and shared writers out of the deployment."""
    info = path.lstat()
    if (
        not stat.S_ISREG(info.st_mode)
        or info.st_nlink != 1
        or info.st_uid != os.geteuid()
        or info.st_mode & 0o022
    ):
        raise ConfigError("Use owner-controlled regular files without links for OpenTofu.")
    return info


def _directory(path: Path, *, private: bool) -> None:
    """Refuse redirected or untrusted module and state directories."""
    info = path.lstat()
    if (
        not stat.S_ISDIR(info.st_mode)
        or info.st_uid != os.geteuid()
        or info.st_mode & (0o077 if private else 0o022)
        or path.resolve(strict=True) != path
    ):
        raise ConfigError("Use an owner-controlled OpenTofu directory without links.")


def _module(source: Path) -> dict[str, bytes]:
    """Copy only bounded configuration inputs. Never copy project state or plugin caches."""
    _directory(source, private=False)
    files: dict[str, bytes] = {}
    total = 0
    for path in source.iterdir():
        name = path.name
        if name.endswith((".tfvars", ".tofu", ".tofu.json")) or re.search(
            r"(?:^|_)override\.tf(?:\.json)?$", name
        ):
            raise ConfigError("Use plain .tf files and site.auto.tfvars.json without overrides.")
        if not name.endswith((".tf", ".tf.json", ".auto.tfvars.json")) and name not in (
            ".terraform.lock.hcl",
            "terraform.tfvars.json",
        ):
            continue
        if name == _BACKEND or not re.fullmatch(r"[A-Za-z0-9_.-]{1,128}", name):
            raise ConfigError("Invalid or reserved OpenTofu module filename.")
        total += _regular(path).st_size
        if total > _MODULE_LIMIT or len(files) >= 64:
            raise ConfigError("OpenTofu module exceeds 64 files or 4 MiB.")
        files[name] = path.read_bytes()
    if not any(name.endswith((".tf", ".tf.json")) for name in files):
        raise ConfigError("Choose a trusted local root module with .tf files.")
    return files


def _file_hash(path: Path) -> str:
    """Hash larger artifacts, including the actual CLI and provider executables, in chunks."""
    with path.open("rb") as stream:
        return hashlib.file_digest(stream, "sha256").hexdigest()


def _fingerprint(files: dict[str, bytes]) -> str:
    """Include both input filenames and their bytes in the module fingerprint."""
    return _digest({name: hashlib.sha256(data).hexdigest() for name, data in files.items()})


def _aliases(outputs: dict[str, Any], count: int) -> list[str]:
    """Accept one known, non-sensitive SSH alias per worker in stable order."""
    entry = outputs["ssh_aliases"]
    names = entry.get("value")
    if (
        entry.get("sensitive") is not False
        or not isinstance(names, list)
        or len(names) != count
        or not all(
            isinstance(name, str) and re.fullmatch(r"[A-Za-z][A-Za-z0-9_.-]{0,127}", name)
            for name in names
        )
        or len({name.lower() for name in names}) != count
    ):
        raise ConfigError("Expected one distinct non-sensitive SSH alias per worker.")
    return names


def _summary(plan_data: dict[str, Any], count: int) -> dict[str, Any]:
    """Limit the plan to one counted resource per worker and disclose only its actions."""
    config = plan_data["configuration"]["root_module"]
    resources = config["resources"]
    planned = plan_data["planned_values"]
    instances = planned["root_module"].get("resources", [])
    if (
        plan_data.get("errored", False)
        or config.get("module_calls")
        or "worker_count" not in config["variables"]
        or set(config["outputs"]) != {"ssh_aliases"}
        or len(resources) != 1
        or resources[0]["mode"] != "managed"
        or resources[0].get("provisioners")
        or len(instances) != count
        or {r["index"] for r in instances} != set(range(count))
    ):
        raise ConfigError("The module must manage one counted resource per worker and ssh_aliases.")
    aliases = _aliases(planned["outputs"], count) if count else []
    changes = []
    for row in plan_data.get("resource_changes", []):
        address, actions = row["address"], row["change"]["actions"]
        allowed = [["delete"], ["no-op"]]
        if count:
            allowed.extend([["create"], ["update"], ["delete", "create"]])
        if actions not in allowed or not re.fullmatch(r"[\w-]+\.[\w-]+\[\d+\]", address):
            raise ConfigError("Unsupported OpenTofu resource action or address.")
        changes.append({"address": address, "actions": actions})
    # Timestamp changes on every refresh. All other fields must compare exactly.
    plan_data.pop("timestamp", None)
    return {"changes": changes, "ssh_aliases": aliases, "digest": _digest(plan_data)}


@dataclass(frozen=True)
class _Deployment:
    """One named deployment under an exclusive local lock, retained by child processes."""

    root: Path
    lock: int

    @property
    def work(self) -> Path:
        """The only directory from which providers or workflows are evaluated."""
        return self.root / "module"

    def load(self) -> dict[str, Any]:
        """Check journal ownership and identity before reading the private deployment."""
        path = self.root / "deployment.json"
        _regular(path)
        meta = json.loads(path.read_bytes())
        if meta["name"] != self.root.name or meta["version"] != 1:
            raise ConfigError("Invalid or unsupported OpenTofu deployment journal.")
        _directory(self.work, private=True)
        return dict(meta)

    def save(self, meta: dict[str, Any]) -> None:
        """Commit each transition before running anything that can alter provider resources."""
        path = self.root / "deployment.json"
        with io.user_write(path):
            io.atomic_write(path, json.dumps(meta, sort_keys=True).encode(), mode=0o600)

    def artifact(self, name: str) -> str:
        """Read a file the adapter controls after checking its identity."""
        file = self.work / name
        _regular(file)
        return _file_hash(file)

    def state(self) -> str:
        """Record state absence distinctly from any existing state."""
        try:
            return self.artifact(_STATE)
        except FileNotFoundError:
            return "absent"

    def lineage(self, meta: dict[str, Any], count: int | None) -> str:
        """Reject transplanted or invalid local state before accepting SSH inventory."""
        path = self.work / _STATE
        _regular(path)
        data = json.loads(path.read_bytes())
        lineage = data["lineage"]
        resources = data["resources"]
        if (
            data["version"] != 4
            or not isinstance(lineage, str)
            or not lineage
            or meta.get("lineage", lineage) != lineage
            or not isinstance(resources, list)
        ):
            raise ConfigError("Invalid or unrelated OpenTofu state. " + _VERIFY)
        if count is not None:
            keys = [item["index_key"] for resource in resources for item in resource["instances"]]
            if sorted(keys) != list(range(count)):
                raise ConfigError("OpenTofu state has an unexpected worker count. " + _VERIFY)
        return lineage

    def workspace(self) -> str:
        """Pin configuration, provider binaries, backend metadata and dependency locks."""

        def walk(folder: Path) -> Iterator[tuple[str, str]]:
            for path in folder.iterdir():
                if path.parent == self.work and path.name in (
                    _PLAN,
                    _CHECK,
                    _STATE,
                    _STATE + ".backup",
                ):
                    _regular(path)
                    continue
                if stat.S_ISDIR(path.lstat().st_mode):
                    _directory(path, private=False)
                    yield from walk(path)
                else:
                    _regular(path)
                    yield str(path.relative_to(self.work)), _file_hash(path)

        return _digest(dict(walk(self.work)))

    @cached_property
    def binary(self) -> str:
        """Resolve a single absolute CLI path for this operation."""
        binary = shutil.which("tofu")
        if not binary or not Path(binary).is_absolute():
            raise ConfigError("Install OpenTofu 1.13.x and put tofu on PATH.")
        return binary

    @cached_property
    def environment(self) -> dict[str, str]:
        """Exclude ambient arguments, workspace overrides, provider keys and debug logs."""
        env = {k: os.environ[k] for k in _ALLOWED if k in os.environ}
        env.update(
            TF_CLI_CONFIG_FILE=os.devnull,
            TF_WORKSPACE="default",
            TF_IN_AUTOMATION="1",
            TF_INPUT="0",
            CHECKPOINT_DISABLE="1",
        )
        return env

    def command(self, *args: str, capture: bool = False) -> bytes:
        """Pass only file-based identity selectors and a fixed noninteractive command."""
        try:
            result = subprocess.run(  # noqa: S603 - fixed CLI operations, no shell
                [self.binary, *args],
                cwd=self.work,
                env=self.environment,
                stdin=subprocess.DEVNULL,
                stdout=subprocess.PIPE if capture else subprocess.DEVNULL,
                stderr=subprocess.DEVNULL,
                timeout=1800 if args[0] == "apply" else 300,
                pass_fds=(self.lock,),
                umask=0o077,
                check=False,
            )
        except (OSError, subprocess.TimeoutExpired):
            raise ConfigError("OpenTofu did not finish. " + _VERIFY) from None
        if result.returncode:
            raise ConfigError(f"OpenTofu {args[0]} failed. " + _VERIFY)
        return result.stdout

    def tool(self) -> str:
        """Pin the exact executable and provider selectors used by the approved plan."""
        return _digest([self.binary, _file_hash(Path(self.binary)), self.environment])

    def check(self, meta: dict[str, Any], *, source: bool) -> None:
        """Reject stale or interrupted deployments before any provider operation."""
        if meta["phase"] == "applying" or self.state() != meta["state"]:
            raise ConfigError("OpenTofu state needs reconciliation. " + _VERIFY)
        if self.tool() != meta["tool"] or self.workspace() != meta["workspace"]:
            raise ConfigError(_CHANGED)
        if source and _fingerprint(_module(Path(meta["source"]))) != meta["module"]:
            raise ConfigError(_CHANGED)

    def initialize(self, source: Path) -> dict[str, Any]:
        """Snapshot a trusted site module once. OpenTofu rejects duplicate backend blocks."""
        if self.root.is_relative_to(source) or source.is_relative_to(self.root):
            raise ConfigError("Keep OpenTofu state and source directories separate.")
        files = _module(source)
        tool = self.tool()
        with io.user_write(self.root):
            if not io.absent(self.work) or self.work.is_symlink():
                raise ConfigError("Existing OpenTofu workspace has no journal. " + _VERIFY)
            with tempfile.TemporaryDirectory(dir=self.root) as temporary:
                staged = _Deployment(Path(temporary), self.lock)
                staged.work.mkdir(mode=0o700)
                for name, data in {**files, _BACKEND: _LOCAL}.items():
                    io.atomic_write(staged.work / name, data, mode=0o600)
                if not staged.command("version", capture=True).startswith(b"OpenTofu v1.13."):
                    raise ConfigError("Use OpenTofu 1.13.x.")
                pinned = ["-lockfile=readonly"] if ".terraform.lock.hcl" in files else []
                staged.command("init", "-input=false", "-no-color", "-get=false", *pinned)
                staged.work.rename(self.work)
        meta = {
            "name": self.root.name,
            "version": 1,
            "source": str(source),
            "module": _fingerprint(files),
            "tool": tool,
            "workspace": self.workspace(),
            "state": "absent",
            "phase": "initialized",
            "workers": 0,
        }
        self.save(meta)
        return meta

    def inspect(self, workers: int, plan_file: str) -> dict[str, Any]:
        """Refresh provider evidence, save a plan and parse only its bounded public summary."""
        mode = ["-destroy"] if workers == 0 else []
        self.command(
            "plan",
            *mode,
            "-input=false",
            "-no-color",
            "-lock-timeout=15s",
            f"-var=worker_count={workers}",
            f"-out={plan_file}",
        )
        data = json.loads(self.command("show", "-json", plan_file, capture=True))
        return _summary(data, workers)


@contextmanager
def _locked(name: str, *, create: bool = False) -> Iterator[_Deployment]:
    """Serialize one fleet across processes and hide raw provider and filesystem diagnostics."""
    if not isinstance(name, str) or not re.fullmatch(r"[A-Za-z0-9][A-Za-z0-9_-]{0,62}", name):
        raise ConfigError("Choose a simple deployment name using letters, digits, - or _.")
    base = Path(os.environ.get("XDG_STATE_HOME", ""))
    if not base.is_absolute():
        base = Path.home() / ".local/state"
    root = base / "chemrefine" / "opentofu" / name
    try:
        with io.user_write(root):
            if create:
                root.parent.mkdir(parents=True, mode=0o700, exist_ok=True)
            _directory(root.parent, private=True)
            if create:
                root.mkdir(mode=0o700, exist_ok=True)
            _directory(root, private=True)
            flags = os.O_RDWR | os.O_CREAT | os.O_NOFOLLOW | os.O_NONBLOCK
            with os.fdopen(os.open(root / "lock", flags, 0o600), "r+b") as lock:
                try:
                    fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
                except BlockingIOError:
                    raise ConfigError("Another operation holds this OpenTofu deployment.") from None
                yield _Deployment(root, lock.fileno())
    except (WriteRefusedError, ValueError, KeyError, TypeError, IndexError, AttributeError):
        raise ConfigError("Cannot verify local OpenTofu files or state. " + _VERIFY) from None


def _review(deployment: _Deployment, meta: dict[str, Any], workers: int) -> dict[str, Any]:
    """Bind the review to a single plan, environment, worker count and prior state."""
    deployment.check(meta, source=workers > 0)
    summary = deployment.inspect(workers, _PLAN)
    deployment.check(meta, source=workers > 0)
    meta.update(
        phase="planned",
        approval_nonce=secrets.token_hex(16),
        plan=deployment.artifact(_PLAN),
        requested=workers,
        digest=summary.pop("digest"),
    )
    deployment.save(meta)
    return {
        "name": meta["name"],
        "action": "apply" if workers else "destroy",
        "workers": workers,
        **summary,
        "plan_file": str(deployment.work / _PLAN),
        "approval": _digest(meta),
    }


def plan(name: str, directory: str | Path, workers: int) -> dict[str, Any]:
    """Review a trusted local module and refresh its proposed infrastructure changes."""
    if type(workers) is not int or not 0 <= workers <= _LIMIT:
        raise ConfigError("The worker count must be an integer from 0 to 256.")
    source = io.expand_user_path(str(directory))
    with _locked(name, create=workers > 0) as deployment:
        if workers and io.absent(deployment.root / "deployment.json"):
            meta = deployment.initialize(source)
        else:
            meta = deployment.load()
            if str(source) != meta["source"]:
                raise ConfigError("This deployment is pinned to another root module.")
        return _review(deployment, meta, workers)


def _commit(
    deployment: _Deployment, meta: dict[str, Any], approve: str, *, destroying: bool
) -> dict[str, Any]:
    """Never auto-plan an apply. Execute only the original reviewed binary after a drift check."""
    if (
        meta["phase"] != "planned"
        or (meta["requested"] == 0) != destroying
        or not isinstance(approve, str)
        or not secrets.compare_digest(approve, _digest(meta))
    ):
        raise ConfigError("Review a fresh plan and pass its exact approval for this operation.")
    deployment.check(meta, source=not destroying)
    count = meta["requested"]
    if deployment.artifact(_PLAN) != meta["plan"]:
        raise ConfigError(_CHANGED)
    refreshed = deployment.inspect(count, _CHECK)
    deployment.check(meta, source=not destroying)
    if refreshed["digest"] != meta["digest"] or deployment.artifact(_PLAN) != meta["plan"]:
        raise ConfigError("The refreshed plan differs. Review a new plan before applying.")
    meta["phase"] = "applying"
    deployment.save(meta)
    deployment.command("apply", "-input=false", "-no-color", "-lock-timeout=15s", _PLAN)
    names = _outputs_from_state(deployment, count)
    if names != refreshed["ssh_aliases"]:
        raise ConfigError("The applied SSH inventory differs from the plan. " + _VERIFY)
    meta.update(
        phase="destroyed" if destroying else "ready",
        workers=count,
        state=deployment.state(),
        lineage=deployment.lineage(meta, count),
        inventory=_digest(names),
    )
    deployment.save(meta)
    return {"name": meta["name"], "phase": meta["phase"], "workers": count, "ssh_aliases": names}


def apply(name: str, approve: str) -> dict[str, Any]:
    """Apply the reviewed, nonzero deployment exactly once."""
    with _locked(name) as deployment:
        return _commit(deployment, deployment.load(), approve, destroying=False)


def _outputs_from_state(deployment: _Deployment, count: int) -> list[str]:
    """Read only the one non-sensitive output accepted by the SSH adapter."""
    values = json.loads(deployment.command("output", "-json", capture=True))
    if count == 0 and values == {}:
        return []
    return _aliases(values, count)


def outputs(name: str) -> list[str]:
    """Return only the aliases of a previously verified deployment."""
    with _locked(name) as deployment:
        meta = deployment.load()
        if meta["phase"] not in {"ready", "destroyed"}:
            raise ConfigError("SSH inventory requires a successfully applied deployment.")
        deployment.check(meta, source=False)
        names = _outputs_from_state(deployment, meta["workers"])
        if _digest(names) != meta["inventory"] or deployment.state() != meta["state"]:
            raise ConfigError("SSH inventory changed. " + _VERIFY)
        return names


def destroy(name: str, approve: str | None = None) -> dict[str, Any]:
    """Plan teardown by default. Execute only with the matching destruction approval."""
    with _locked(name) as deployment:
        meta = deployment.load()
        if approve is None:
            return _review(deployment, meta, 0)
        return _commit(deployment, meta, approve, destroying=True)


def _status(deployment: _Deployment, meta: dict[str, Any]) -> dict[str, Any]:
    """A recovery code attests only to independently verified state, never to a launch."""
    current = deployment.state()
    result = {"name": meta["name"], "phase": meta["phase"], "workers": meta["workers"]}
    if meta["phase"] == "applying" or meta["state"] != current:
        result.update(phase="interrupted", workers=None, confirm_state=_digest([meta, current]))
    return result


def status(name: str) -> dict[str, Any]:
    """Inspect only the local record without loading any provider."""
    with _locked(name) as deployment:
        return _status(deployment, deployment.load())


def reconcile(name: str, confirm_state: str) -> dict[str, Any]:
    """Acknowledge independently checked state. A new plan is required before any change."""
    with _locked(name) as deployment:
        meta = deployment.load()
        current = deployment.state()
        if (meta["phase"] != "applying" and meta["state"] == current) or not secrets.compare_digest(
            confirm_state, _digest([meta, current])
        ):
            raise ConfigError(
                "Review the interrupted deployment and supply its state confirmation."
            )
        if current == "absent" and meta["state"] != "absent":
            raise ConfigError("Restore missing OpenTofu state before reconciliation.")
        if current != "absent":
            meta["lineage"] = deployment.lineage(meta, None)
        meta.update(phase="reconciled", state=current, workers=None)
        deployment.save(meta)
        return _status(deployment, meta)
