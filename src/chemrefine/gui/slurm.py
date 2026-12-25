"""Desktop Slurm tasks. Keep the reviewed request and its one-use credential on the server."""

from __future__ import annotations

import secrets
import subprocess
import threading
import time
from typing import Annotated, Any, Literal

from pydantic import Field, TypeAdapter, ValidationError

from chemrefine import cluster, slurm_results, slurm_review
from chemrefine import remote_wire as wire
from chemrefine.errors import ChemRefineError, ConfigError


class _Check(wire.Record):
    """Check an exact workflow selection, including the location of its work files."""

    action: Literal["review"]
    selection: slurm_review.Selection


class _Submit(wire.Record):
    """Acknowledge the visible review. Never accept arbitrary new launch details."""

    action: Literal["submit"]
    run_id: wire.ID
    confirm: Literal[True]
    repeat: bool


class _Collect(wire.Record):
    """Resume a recorded transfer by run ID."""

    action: Literal["collect"]
    run_id: wire.ID


class _Report(wire.Record):
    """Inspect one verified result from a batch."""

    action: Literal["report"]
    run_id: wire.ID
    index: int = Field(ge=0)


class _Save(wire.Record):
    """Request a new local folder for a verified table and report."""

    action: Literal["save"]
    run_id: wire.ID
    index: int = Field(ge=0)
    parent: str = Field(min_length=1, max_length=4096, pattern=r"^[^\x00-\x1f]+$")


class _Send(wire.Record):
    """Bind sharing to the displayed destination and verified local run."""

    action: Literal["send"]
    run_id: wire.ID
    index: int = Field(ge=0)
    name: str
    host: str
    confirm: Literal[True]


class _Poll(wire.Record):
    """Query a task. Retrieving status has no side effects."""

    action: Literal["status"]
    operation: str = Field(pattern=r"^([a-f0-9]{24})?$")


_Task = _Check | _Submit | _Collect | _Report | _Save | _Send
_REQUEST = TypeAdapter(Annotated[_Task | _Poll, Field(discriminator="action")])


class Session:
    """Serialize long connections per desktop, allowing reconnection without replay."""

    def __init__(self) -> None:
        self._lock = threading.RLock()
        self._review: slurm_review.Review | None = None
        self._until = 0.0
        self._start = 0.0
        self._view: dict[str, Any] = {
            "operation": "",
            "busy": False,
            "action": "idle",
            "message": "",
        }

    def request(self, body: dict[str, Any]) -> dict[str, Any]:
        """Validate before starting a task, then return without keeping a webview fetch open."""
        try:
            task = _REQUEST.validate_python(body)
        except ValidationError:
            raise ConfigError("Check the workflow, profile, source and requested action.") from None
        with self._lock:
            if isinstance(task, _Poll):
                if task.operation and task.operation != self._view["operation"]:
                    raise ConfigError("Another request replaced this view. Check saved jobs.")
                return {
                    **self._view,
                    "elapsed": int(time.monotonic() - self._start) if self._view["busy"] else 0,
                }
            if self._view["busy"]:
                raise ConfigError("A cluster action is in progress. Reconnect to it first.")
            reviewed = self._review
            if isinstance(task, _Submit) and (
                not reviewed
                or task.run_id != reviewed.summary["run_id"]
                or time.monotonic() > self._until
                or body.get("confirm") is not True
            ):
                raise ConfigError(
                    "Review this exact job again. The previous approval is not active."
                )
            if isinstance(task, _Send) and body.get("confirm") is not True:
                raise ConfigError("Confirm the exact SSH destination.")
            self._review = None
            self._start = time.monotonic()
            self._view = {
                "operation": secrets.token_hex(12),
                "action": task.action,
                "busy": True,
                "message": "Starting the cluster request",
            }
            threading.Thread(
                target=self._execute, args=(task, reviewed), name="slurm-desktop", daemon=True
            ).start()
            return dict(self._view)

    def _stage(self, message: str) -> None:
        """Only fixed progress strings are sent to the UI."""
        with self._lock:
            self._view["message"] = message

    def _perform(self, task: _Task, reviewed: slurm_review.Review | None) -> dict[str, Any]:
        """Run only the requested operation. Polling can never call submit."""
        if isinstance(task, _Check):
            review = slurm_review.prepare(task.selection, self._stage)
            with self._lock:
                self._review = review
                self._until = time.monotonic() + 900
            return {"plan": review.summary}
        if isinstance(task, _Submit):
            assert reviewed is not None  # noqa: S101 - guarded under the session lock
            self._stage("Reserving this run and contacting Slurm")
            return {"job": reviewed.submit(task.repeat)}
        if isinstance(task, _Collect):
            self._stage("Checking the original job and collecting verified files")
            return {"job": cluster.recover(task.run_id)}
        if isinstance(task, _Report):
            self._stage("Verifying inputs, returned files and Slurm accounting")
            summary, body = slurm_results.report(task.run_id, task.index)
            summary["preview"] = slurm_results.preview(body)
            return {"report": summary}
        if isinstance(task, _Save):
            self._stage("Saving the report and verified table")
            return {"saved": slurm_results.export(task.run_id, task.index, task.parent)}
        self._stage("Transferring the report and verified table over SSH")
        return {"sent": slurm_results.send(task.run_id, task.index, task.name, task.host)}

    def _execute(self, task: _Task, reviewed: slurm_review.Review | None) -> None:
        """Persist a safe final state even if a remote request ends unexpectedly."""
        try:
            view = self._perform(task, reviewed)
        except ChemRefineError as exc:
            view = {"error": str(exc)}
        except (OSError, ValueError, subprocess.SubprocessError):
            view = {"error": "Check file access and the saved job before any further action."}
        except Exception:
            view = {"error": "The request stopped unexpectedly. Check saved jobs. Do not resubmit."}
        with self._lock:
            self._view.update(view, busy=False, message="")
