"""Private desktop tasks, serialized per application. No launch, scheduler or cloud API."""

from __future__ import annotations

import secrets
import threading
import time
from typing import Any, Literal

from pydantic import Field, ValidationError

from chemrefine import desktop_updates as updates
from chemrefine import environments, qualification
from chemrefine import remote_wire as wire
from chemrefine.errors import ChemRefineError, ConfigError
from chemrefine.gui import jobs

Row = dict[str, Any]


class _Engine(wire.Record):
    """Select a registered extra or built-in benchmark, never a command line."""

    action: Literal["install", "verify", "restore", "validate"]
    extra: str = Field(pattern=r"^[a-z][a-z0-9-]{0,63}$")
    generation: str = Field(default="", pattern="^([0-9a-f]{24})?$")
    confirm: Literal[True]


class _Settings(wire.Record):
    """Persist an explicit choice to check for releases or download in the background."""

    action: Literal["settings"]
    mode: Literal["manual", "notify", "download"]
    channel: updates.Channel
    confirm: Literal[True]


class _Asset(wire.Record):
    """Bind a download or OS handoff to the specific displayed artifact."""

    action: Literal["download", "open"]
    revision: str = Field(pattern=r"^[0-9a-f]{40}$")
    sha256: wire.Digest
    confirm: Literal[True]


class Session:
    """One task per private desktop. Status survives page navigation and interrupted fetches."""

    def __init__(self) -> None:
        self._lock = threading.RLock()
        self._view: Row = {"busy": False, "message": "", "operation": "", "action": "idle"}
        self._offers: list[updates.Offer] = []
        self._report: Row | None = None

    def automatic(self) -> bool:
        """Only check on startup after opt-in. A failed or absent setup never stops startup."""
        try:
            app = updates.identity()
            prefs = updates.settings(app)
            self._offers = prefs.offers
            if prefs.mode == "manual":
                return False
            if int(time.time()) - prefs.checked >= 86400:
                self.request({"action": "check"})
            return True
        except (OSError, ChemRefineError):
            return False

    def _snapshot(self) -> Row:
        """Return display fields only. A busy operation never tries to read a half-built engine."""
        view = self._view.copy()
        if not view["busy"]:
            app = updates.identity()
            cached = updates.cached(app)
            items = {v.revision: v for v in [*cached, *self._offers]}
            view.update(
                identity=app.model_dump(exclude={"public_key"}),
                preferences=updates.settings(app).model_dump(exclude={"offers", "revision"}),
                releases=[updates.describe(app, v) for v in items.values()],
                inventory=environments.inventory(),
                suites=qualification.suites(),
                report=self._report,
            )
        return view

    def request(self, body: Row) -> Row:
        """Never replay an install or transfer on a status request."""
        with self._lock:
            if body == {"action": "status"}:
                return self._snapshot()
            if self._view["busy"]:
                raise ConfigError("Another maintenance task is already running.")
            if body != {"action": "check"}:
                try:
                    if body.get("confirm") is not True:
                        raise ValueError
                    kind = body.get("action")
                    if kind == "settings":
                        prefs = _Settings.model_validate(body)
                        updates.configure(
                            updates.identity(),
                            updates.Preferences(channel=prefs.channel, mode=prefs.mode),
                        )
                        self._offers = []
                        self._view.update(message="Update preferences saved.", error="")
                        return self._snapshot()
                    if kind in ("download", "open"):
                        _Asset.model_validate(body)
                    else:
                        _Engine.model_validate(body)
                except (ValueError, ValidationError):
                    raise ConfigError("Review and confirm this exact desktop action.") from None
            self._view = {
                "operation": secrets.token_hex(12),
                "busy": True,
                "message": "Checking desktop settings",
                "action": body["action"],
            }
            threading.Thread(
                target=self._execute, args=(body.copy(),), name="desktop-tools", daemon=True
            ).start()
            return self._snapshot()

    def _progress(self, text: str) -> None:
        """Only controlled local messages reach the view."""
        with self._lock:
            self._view["message"] = text

    def _stage(self, app: updates.Desktop, target: updates.Offer) -> str:
        """Retain the original installer before downloading an upgrade."""
        if updates.describe(app, target)["action"] == "upgrade":
            original = next(
                (v for v in [*self._offers, *updates.cached(app)] if v.revision == app.revision),
                None,
            )
            if not original:
                raise ConfigError(
                    "Current installer unavailable for rollback. Keep your original copy."
                )
            updates.stage(app, original, self._progress)
        updates.stage(app, target, self._progress)
        return "Download verified. Review the installer before changing the application."

    def _perform(self, body: Row) -> str:
        """Only the signed installer handoff may ask the OS to open an executable."""
        app = updates.identity()
        action = body["action"]
        if action == "validate":
            self._report = None
            self._report = qualification.run(body["extra"], self._progress)
            return (
                "All checks passed."
                if self._report["passed"]
                else "One or more results are outside tolerance."
            )
        if action in ("install", "restore", "verify"):
            return environments.manage(
                action, body["extra"], body.get("generation", ""), self._progress
            )["message"]
        if action == "check":
            self._progress("Checking this edition on GitHub")
            prefs = updates.settings(app)
            self._offers = updates.discover(app, prefs)
            updates.configure(
                app,
                prefs.model_copy(
                    update={
                        "checked": int(time.time()),
                        "offers": self._offers,
                        "revision": app.revision,
                    }
                ),
            )
            for offer in self._offers:
                if updates.describe(app, offer)["action"] == "upgrade":
                    if prefs.mode == "download":
                        return self._stage(app, offer)
                    return "Update available · " + offer.build
            return "No newer compatible build found on this channel."
        items = self._offers if action == "download" else updates.cached(app)
        for item in items:
            if (item.revision, item.artifact.sha256) == (body["revision"], body["sha256"]):
                if action == "download":
                    return self._stage(app, item)
                if app.channel != "preview" and not app.portable:
                    current = jobs.overview()
                    if current["warnings"] or any(
                        r["active"] or r["state"] == "unresolved" for r in current["rows"]
                    ):
                        raise ConfigError(
                            "Review active or incomplete jobs before opening the installer."
                        )
                updates.open_installer(app, item)
                return "Opened the verified download. Existing projects and workers are unchanged."
        raise ConfigError("This release changed or expired. Check for updates again.")

    def _execute(self, body: Row) -> None:
        """Keep untrusted installer output, environment variables and URLs out of errors."""
        try:
            result = {"message": self._perform(body)}
        except ConfigError as exc:
            result = {"error": str(exc), "message": ""}
        except Exception:
            result = {
                "error": "Task stopped. Check the network, storage and selected engine.",
                "message": "",
            }
        with self._lock:
            self._view.update(result, busy=False)
