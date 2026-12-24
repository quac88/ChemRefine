"""Version-checked adapter shared by isolated wheels and the comparison suite."""

from inspect import isbuiltin
from itertools import chain
from types import ModuleType
from typing import assert_never

from chemrefine import _decisions as d
from chemrefine import _native, _workflow, cache
from chemrefine.config import Config, StepConfig
from chemrefine.errors import ChemRefineError
from chemrefine.step import RunPlan, StepMode, step_dir_for


def _step(number: int) -> int:
    """A boolean must never alias step one when checking discard permissions."""
    if type(number) is not int or number < 1:
        raise ValueError("invalid step number from planner")
    return number


def _stored(value: object) -> str:
    """A malformed historical token cannot equal a generated ASCII key or policy.

    JSON also admits escaped lone surrogates that cannot cross a UTF-8 boundary.
    Keep an actual empty stamp empty. An unrecognized stamp is still present.
    """
    return value if isinstance(value, str) and value.isascii() else "<invalid>"


def _rows(binding: ModuleType, fact: d.Rows) -> tuple[list[str], list[str], list[str]]:
    """Preserve Python ID equality and ordering even for escaped surrogates in JSON."""
    current = {sid: row for sid, (row, _) in fact.current.items()}
    stored = {sid: _stored(row) for sid, (row, _) in fact.stored.items()}
    if all(sid.isascii() for sid in chain(current, stored)):
        return binding.rows_v2(current, stored)

    # Rust strings cannot hold lone surrogates. Hex of UTF-8 with surrogatepass
    # preserves code point order. Encode both sides so literal hex IDs stay distinct.
    def encode(rows: dict[str, str]) -> dict[str, str]:
        return {sid.encode("utf-8", "surrogatepass").hex(): row for sid, row in rows.items()}

    def decode(ids: list[str]) -> list[str]:
        return [bytes.fromhex(sid).decode("utf-8", "surrogatepass") for sid in ids]

    changed, foreign, missing = binding.rows_v2(encode(current), encode(stored))
    return decode(changed), decode(foreign), decode(missing)


class NativePlanner:
    """Validate native decisions and hand the decoded plan to the normal executor."""

    def __init__(self, native: ModuleType) -> None:
        self.binding = native
        if (
            type(native.CONTRACT_VERSION) is not int
            or native.CONTRACT_VERSION != _native.CONTRACT_VERSION
        ):
            raise ValueError("unsupported planner contract")
        self.rules: dict[StepMode, tuple[bool, bool, bool]] = {}
        for mode in StepMode:
            rules = native.mode_rules_v1(mode.value)
            expected = (mode.may_submit(), mode.runs_through_run_step(), mode.can_halt())
            if rules != expected or any(type(rule) is not bool for rule in rules):
                raise ValueError(f"invalid permissions for {mode}")
            self.rules[mode] = rules

    def _record(self, event: str, value: object) -> None:
        """Only the comparison harness collects traces."""

    def prepare(
        self, steps: tuple[int, ...], action: str, target: int | None
    ) -> _workflow.Dispatch:
        raw = self.binding.plan_v1(steps, action, target)
        if set(raw) != {"discard", "default", "overrides", "stop_after"}:
            raise ValueError("malformed planner result")
        overrides = {_step(n): StepMode(mode) for n, mode in raw["overrides"]}
        if len(overrides) != len(raw["overrides"]):
            raise ValueError("duplicate override")
        end = raw["stop_after"]
        plan = RunPlan(
            default=StepMode(raw["default"]),
            overrides=overrides,
            stop_after=None if end is None else _step(end),
        )
        self._record("action", action)
        return _workflow.Dispatch(tuple(map(_step, raw["discard"])), plan)

    def recovery(self, fact: d.Observation) -> object:
        """Pass only already-observed evidence across the native boundary."""
        match fact:
            case d.Identity():
                self._record("decision", fact.source)
                return self.binding.fingerprint_v2(_stored(fact.stored), fact.expected)
            case d.Cache():
                self._record("decision", "cache")
                # None means a miss. An unknown policy on a hit only matters
                # when a failure ledger makes stored backfills observable.
                return self.binding.cache_v2(
                    "resume" if fact.may_submit else "cache-only",
                    _stored(fact.stored) if fact.hit else None,
                    fact.current,
                    fact.failed,
                )
            case d.Manifest():
                self._record("decision", "manifest")
                return self.binding.manifest_v2(fact.mode, fact.state)
            case d.Rows():
                self._record("decision", "rows")
                changed, foreign, missing = _rows(self.binding, fact)
                return changed if fact.mode == "resume" else (foreign, missing)
            case d.Search():
                self._record("decision", "search")
                return self.binding.search_conflict_v2(
                    fact.enabled, _stored(fact.stored), fact.current
                )
            case d.ArtifactStamp():
                self._record("decision", "artifact-stamp")
                return self.binding.artifact_stamp_v2(fact.mode, _stored(fact.stored), fact.current)
            case d.Product():
                self._record("decision", "product")
                return self.binding.product_v2(fact.mode, fact.evidence)
            case d.Retry():
                self._record("decision", "retry")
                return self.binding.retry_v2(
                    fact.stage, fact.kind.name, fact.has_best, fact.stale, fact.spent
                )
            case d.Retention():
                self._record("decision", "policy")
                return self.binding.policy_v2(fact.policy, fact.has_best, fact.has_input)
            case d.Commit():
                self._record("decision", "commit")
                return self.binding.commit_v3(fact.failures, fact.merged, fact.completed)
            case _:
                assert_never(fact)

    def may_submit(self, mode: StepMode) -> bool:
        return self.rules[mode][0]

    def ordinary(self, mode: StepMode) -> bool:
        return self.rules[mode][1]

    def best_effort(self, step: int, stop_after: int | None) -> bool:
        scope = self.binding.report_scope_v1(step, stop_after)
        tail = RunPlan(stop_after=stop_after).best_effort(step)
        if scope != ("best-effort" if tail else "required"):
            raise ValueError("unexpected report scope")
        return scope == "best-effort"

    def stop_after_summary(
        self, config: Config, step: StepConfig, mode: StepMode, has_survivors: bool
    ) -> bool:
        args = (mode.value, step.on_failure, has_survivors)
        result = self.binding.after_step_v1(*args, "not-read")
        if (result == "read-ledger") != (step.halts_on_failure and self.rules[mode][2]):
            raise ValueError("unexpected ledger decision")
        pending = False
        if result == "read-ledger":
            pending = bool(cache.load_failure_records(step_dir_for(config, step)))
            result = self.binding.after_step_v1(*args, "pending" if pending else "empty")
        expected = "halt" if pending else ("continue" if has_survivors else "stop-empty")
        if result != expected:
            raise ValueError("unexpected post-step decision")
        self._record("transition", (step.step, result))
        if result == "halt":
            raise ChemRefineError(d.pending_message(step.step))
        return result == "stop-empty"


_REQUIRED = (
    "plan_v1",
    "mode_rules_v1",
    "report_scope_v1",
    "after_step_v1",
    "fingerprint_v2",
    "cache_v2",
    "manifest_v2",
    "rows_v2",
    "search_conflict_v2",
    "artifact_stamp_v2",
    "product_v2",
    "retry_v2",
    "policy_v2",
    "commit_v3",
)


class _InstalledPlanner(NativePlanner):
    """Translate a faulty native answer at the binding boundary without replaying work."""

    def prepare(self, steps, action, target):
        try:
            return super().prepare(steps, action, target)
        except Exception as exc:
            raise ChemRefineError("workflow planner could not prepare the run") from exc

    def recovery(self, fact):
        try:
            return super().recovery(fact)
        except Exception as exc:
            raise ChemRefineError("workflow planner could not evaluate recovery") from exc

    def best_effort(self, step, stop_after):
        try:
            return super().best_effort(step, stop_after)
        except Exception as exc:
            raise ChemRefineError("workflow planner could not resolve reporting scope") from exc

    def stop_after_summary(self, config, step, mode, has_survivors):
        try:
            return super().stop_after_summary(config, step, mode, has_survivors)
        except ChemRefineError:
            raise
        except Exception as exc:
            raise ChemRefineError("workflow planner could not finish the step") from exc


def attach(binding: ModuleType) -> NativePlanner:
    """Reject an incomplete binding before constructing a run-scoped planner."""
    if not all(isbuiltin(getattr(binding, name)) for name in _REQUIRED):
        raise ValueError("incomplete planner binding")
    return _InstalledPlanner(binding)
