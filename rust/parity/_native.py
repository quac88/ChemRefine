"""Version-checked adapter shared by isolated wheels and the comparison suite."""

from inspect import isbuiltin
from itertools import chain
from types import ModuleType
from typing import assert_never
from weakref import WeakKeyDictionary

from chemrefine import _decisions as d
from chemrefine import (
    _evidence,
    _handoff,
    _integrity,
    _ownership,
    _resolution,
    _scientific,
    _workflow,
    cache,
)
from chemrefine.config import Config, StepConfig
from chemrefine.errors import ChemRefineError
from chemrefine.step import RunPlan, StepMode, step_dir_for

# A partial upgrade can leave an old adapter next to a new binary and loader.
CONTRACT_VERSION = 8


def _parents(rows):
    """Preserve opaque membership keys, including historical escaped Unicode."""
    return [(_identity(sid), _identity(ref) if ref and ref.strip() else None) for sid, ref in rows]


def _encode(value: str) -> str:
    """Escape opaque identifiers losslessly, including lone surrogates in legacy JSON."""
    return value.encode("unicode_escape").decode("ascii")


def _decode(value: str) -> str:
    """Unescape an identifier after a possible ASCII fan-out suffix was appended."""
    return value.encode("ascii").decode("unicode_escape")


def _label(label):
    """Normalize Python whitespace rules and reject invalid indices without bool aliasing."""
    if label is None:
        return None
    proof = label.provenance
    if proof is not None:
        proof = tuple(_encode(v) for v in proof) if all(v.strip() for v in proof) else None
    ids = [_encode(atom) if atom.strip() else "" for atom in label.atom_ids]
    rows = label.rows
    if any(type(i) is not int or not 0 <= i < len(ids) for i in rows):
        rows = ()
    return proof, ids, rows


def _pair(value):
    """Validate nested integer types before comparison. True must never stand for one."""
    if type(value) is not tuple or len(value) != 2 or any(type(n) is not int for n in value):
        raise ValueError("invalid resource pair")
    return value


def _step(number: int) -> int:
    """A boolean must never alias step one when checking discard permissions."""
    if type(number) is not int or number < 1:
        raise ValueError("invalid step number from planner")
    return number


def _identity(value: str) -> bytes:
    """Preserve even legacy IDs containing unpaired surrogates, without interpreting names."""
    return value.encode("utf-8", "surrogatepass")


def _indices(value):
    """A bool compares equal to a frame index in a nested Python list."""
    if type(value) is not list or any(type(i) is not int or i < 0 for i in value):
        raise ValueError("invalid planner indices")
    return value


def _emission(rows):
    """Check nested types before the executor compares the full decision by value."""
    if type(rows) is not list:
        raise ValueError("invalid job ledger")
    for row in rows:
        if row is not None:
            if type(row) is not tuple or len(row) != 2 or type(row[1]) is not bool:
                raise ValueError("invalid job verdict")
            _indices(row[0])
    return rows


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


def decide_resolution(binding, fact):
    """Translate only evidence already observed by the Python executor."""
    match fact:
        case _resolution.Stationary():
            return binding.stationary_v8(*fact)
        case _resolution.NmsChoice():
            route, index = binding.nms_choice_v8(*fact)
            if type(route) is not str or (index is not None and type(index) is not int):
                raise ValueError("invalid NMS choice")
            return route, index
        case _resolution.NmsRecord():
            stored = _identity(fact.stored) if fact.stored is not None else None
            return binding.nms_record_v8(stored, _identity(fact.requested))
        case _resolution.Promotion():
            return binding.promotion_v8(fact.completed)
        case _resolution.Reattempt():
            jobs, rows = binding.reattempt_v8(
                [_identity(sid) for sid in fact.failed],
                [_identity(sid) for sid in fact.jobs],
                [
                    (_identity(sid), None if parent is None else _identity(parent))
                    for sid, parent in fact.rows
                ],
            )
            return _indices(jobs), _indices(rows)
        case _resolution.Completion():
            status, index = binding.completion_v8(*fact)
            if type(status) is not str or (index is not None and type(index) is not int):
                raise ValueError("invalid artifact evidence")
            return status, index
        case _:
            raise ValueError("unknown resolution decision")


def probe_resolution(binding):
    """Check the recovery rules before any mutable operation."""
    if (
        binding.stationary_v8(True, False, None, 0) is not False
        or binding.nms_choice_v8(False, True, [None, -1.0]) != ("promote", 1)
        or binding.nms_record_v8(None, b"current") is not False
        or binding.promotion_v8(["record", "seal"]) != "promote"
        or binding.reattempt_v8([b"a"], [b"a"], [(b"x", b"a")]) != ([0], [])
        or binding.completion_v8(True, [None, (False, False)]) != ("failed", 1)
    ):
        raise ValueError("incompatible resolution contract")


def decide_ownership(binding, fact):
    """Pass opaque IDs and queue rows, never host names or process IDs."""
    match fact:
        case _ownership.Lock():
            return binding.lock_v8(*fact)
        case _ownership.LockMatch():
            return binding.lock_match_v8(*fact)
        case _ownership.LeaseUpdate():
            return _indices(binding.lease_update_v8([_identity(j) for j in fact.ids]))
        case _ownership.LocalLease():
            return binding.local_lease_v8(*fact)
        case _ownership.QueueFence():
            return binding.queue_fence_v8(*fact)
        case _ownership.QueueRows():
            finished, live = binding.queue_rows_v8(
                [_identity(j) for j in fact.requested],
                [(_identity(j), _identity(name)) for j, name in fact.rows],
            )
            return _indices(finished), _indices(live)
        case _ownership.WaitState():
            return binding.wait_state_v8(*fact)
    raise ValueError("unknown ownership observation")


def probe_ownership(binding):
    """Require definite proof of termination and distinguish lost receipts."""
    if (
        binding.lock_v8(True, False, None) is not False
        or binding.lock_match_v8(True, False, True) is not False
        or _indices(binding.lease_update_v8([b"local-2", b"cr1"])) != [0]
        or binding.local_lease_v8(False, None) != "foreign"
        or binding.queue_fence_v8(True, False, False) != "unknown"
        or binding.queue_rows_v8([b"cr1", b"2"], [(b"11", b"run.cr1")]) != ([1], [0])
        or binding.wait_state_v8(True, False, False, True) != "waiting"
    ):
        raise ValueError("incompatible ownership contract")


def decide_evidence(binding, fact):
    """Return indices only after checking nested integer types."""
    if isinstance(fact, _evidence.Inventory):
        answer = binding.inventory_v8(
            [_identity(x) for x in fact.source],
            [_identity(x) for x in fact.additions],
            [_identity(x) for x in fact.evaluated],
            fact.rows,
        )
    else:
        answer = binding.binding_v8(
            _identity(fact.expected),
            _identity(fact.observed),
            [(_identity(sid), _identity(rev)) for sid, rev in fact.available],
            [(_identity(sid), _identity(rev)) for sid, rev in fact.selected],
        )
    return None if answer is None else _indices(answer)


def probe_evidence(binding):
    """Check both producer selection and explicit inventory additions."""
    rows = [(b"a", b"revision")]
    if _indices(binding.binding_v8(b"k", b"k", rows, rows)) != [0] or _indices(
        binding.inventory_v8([b"a"], [b"b"], [b"b", b"a"], [None, 0])
    ) != [1, 0]:
        raise ValueError("invalid scientific evidence contract")


class NativePlanner:
    """Validate native decisions and hand the decoded plan to the normal executor."""

    def __init__(self, native: ModuleType) -> None:
        self.binding = native
        self._ledgers = WeakKeyDictionary()
        if type(native.CONTRACT_VERSION) is not int or native.CONTRACT_VERSION != CONTRACT_VERSION:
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

    def _ledger(self, scope: d.JobScope):
        """Keep one native ledger per live scope without retaining completed batches."""
        if scope not in self._ledgers:
            ledger = self.binding.jobs_v4(
                [_identity(sid) for sid in scope.manifest], scope.writable
            )
            # Other callbacks may have accepted a report while we encoded
            # the manifest. Keep the first ledger installed for this scope.
            return self._ledgers.setdefault(scope, ledger)
        return self._ledgers[scope]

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
            case _integrity.Component():
                self._record("decision", "component")
                return self.binding.component_v8(_identity(fact.name))
            case _integrity.ManifestPath():
                self._record("decision", "manifest-path")
                return self.binding.manifest_path_v8(
                    fact.absolute, [_identity(n) for n in fact.parts], fact.contained
                )
            case _integrity.Replacement():
                self._record("decision", "replacement")
                return self.binding.replacement_v8(*fact)
            case _integrity.Dependencies():
                self._record("decision", "dependencies")
                return tuple(self.binding.dependencies_v8(*fact))
            case _integrity.InputProof():
                self._record("decision", "input-proof")
                return self.binding.input_conflict_v8(fact.rows)
            case _integrity.Diagnostic():
                self._record("decision", "diagnostic")
                return self.binding.diagnostic_v8(*fact)
            case _integrity.ExitEvidence():
                self._record("decision", "exit-evidence")
                return self.binding.abnormal_v8(*fact)
            case (
                _resolution.Stationary()
                | _resolution.NmsChoice()
                | _resolution.NmsRecord()
                | _resolution.Reattempt()
                | _resolution.Promotion()
                | _resolution.Completion()
            ):
                self._record("decision", "resolution")
                return decide_resolution(self.binding, fact)
            case (
                _ownership.Lock()
                | _ownership.LockMatch()
                | _ownership.LocalLease()
                | _ownership.QueueFence()
                | _ownership.LeaseUpdate()
                | _ownership.QueueRows()
                | _ownership.WaitState()
            ):
                self._record("decision", "ownership")
                return decide_ownership(self.binding, fact)
            case _evidence.Inventory() | _evidence.Binding():
                self._record("decision", "evidence")
                return decide_evidence(self.binding, fact)
            case _handoff.Selection():
                self._record("decision", "selection")
                members = [
                    (_identity(sid), _identity(parent) if parent else None, flags)
                    for sid, parent, flags in fact.members
                ]
                groups, missing = self.binding.selection_v7(members, fact.energy, fact.grouped)
                if type(groups) is not list:
                    raise ValueError("invalid selection groups")
                return [_indices(group) for group in groups], _indices(missing)
            case _handoff.Parents():
                self._record("decision", "parents")
                return self.binding.parents_v7(_parents(fact.selected), _parents(fact.required))
            case _handoff.Training():
                self._record("decision", "training")
                refusal = self.binding.training_v7(*fact)
                if refusal is not None and (
                    type(refusal) is not tuple
                    or len(refusal) != 2
                    or type(refusal[0]) is not int
                    or type(refusal[1]) is not str
                ):
                    raise ValueError("invalid training refusal")
                return refusal
            case _handoff.Partition():
                self._record("decision", "partition")
                bounds = self.binding.partition_v7(*fact)
                return None if bounds is None else _pair(bounds)
            case _handoff.Modes():
                self._record("decision", "modes")
                return self.binding.modes_v7(*fact)
            case _handoff.Column():
                self._record("decision", "column")
                return self.binding.column_v7(*fact)
            case d.UnitScale():
                self._record("decision", "units")
                return self.binding.factor_v6(
                    _stored(fact.source), _stored(fact.target), fact.gradient_to_force
                )
            case d.Lineage():
                self._record("decision", "lineage")
                sid, parent = self.binding.lineage_v6(
                    _encode(fact.source),
                    None if fact.parent is None else _encode(fact.parent),
                    fact.frame_count,
                    fact.frame_index,
                )
                return _decode(sid), None if parent is None else _decode(parent)
            case d.Ranking():
                self._record("decision", "ranking")
                return self.binding.ranking_v6(fact.kind)
            case d.Scientific():
                self._record("decision", "scientific")
                positions, forces = self.binding.scientific_v6(fact.frames)
                return _indices(positions), _indices(forces)
            case d.Measurements():
                self._record("decision", "measurements")
                return self.binding.finite_v6(*fact)
            case _scientific.Correspondence():
                self._record("decision", "atom-rows")
                ids, rows = self.binding.compose_v6(
                    [_encode(i) for i in fact.label.atom_ids], fact.label.rows, fact.order
                )
                return tuple(_decode(i) for i in ids), tuple(_indices(rows))
            case _scientific.Pair():
                self._record("decision", "pair")
                return self.binding.pair_v6(_label(fact.energy), _label(fact.forces))
            case _scientific.MolecularState():
                self._record("decision", "molecular-state")
                return self.binding.molecular_v6(*fact)
            case d.Layout():
                self._record("decision", "layout")
                return self.binding.layout_v5(*fact)
            case d.ArrayWave():
                self._record("decision", "array-plan")
                return _pair(self.binding.array_wave_v5(*fact))
            case d.Admission():
                self._record("decision", "admission")
                return self.binding.admission_v5(*fact)
            case d.Device():
                self._record("decision", "device")
                return self.binding.device_v5(
                    [_identity(token) for token in fact.granted],
                    [_identity(token) for token in fact.held],
                )
            case d.Release():
                self._record("decision", "release")
                freed = self.binding.release_v5(
                    [(_identity(jid), charge) for jid, charge in fact.active],
                    [_identity(jid) for jid in fact.finished],
                )
                if type(freed) is not list:
                    raise ValueError("invalid release list")
                return [_pair(charge) for charge in freed]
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
            case d.JobWrite():
                self._record("decision", "job-write")
                return self._ledger(fact.scope).may_write(fact.has_frames)
            case d.JobReport():
                self._record("decision", "job-report")
                return self._ledger(fact.scope).report(
                    _identity(fact.origin), fact.flags, fact.failed
                )
            case d.JobEmit():
                self._record("decision", "job-emit")
                return _emission(self._ledger(fact.scope).emit())
            case d.JobAction():
                jobs = self._ledger(fact.scope)
                origin = _identity(fact.origin)
                match fact.action:
                    case "restart":
                        self._record("decision", "job-restart")
                        return jobs.restart(origin)
                    case "spent":
                        self._record("decision", "retry-spent")
                        return jobs.spent(origin)
                    case "claim":
                        self._record("decision", "retry-claim")
                        return jobs.claim(origin)
                    case "register-round":
                        self._record("decision", "register-round")
                        return jobs.register_round(origin)
                    case _:
                        assert_never(fact.action)
            case d.ChildEligible():
                self._record("decision", "child-round")
                return self._ledger(fact.scope).eligible(_identity(fact.parent), fact.successful)
            case d.BatchRetry():
                self._record("decision", "batch-retry")
                return _indices(self.binding.batch_retries_v4(fact.flags))
            case d.ParentOrder():
                self._record("decision", "parent-order")
                parents = [_identity(sid) for sid in fact.parents]
                frames = [
                    (
                        _identity(sid),
                        None if parent is None else _identity(parent),
                        "" if number < 0 else str(number),
                    )
                    for sid, parent, number in fact.frames
                ]
                return _indices(self.binding.parent_order_v4(parents, frames))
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
    "component_v8",
    "manifest_path_v8",
    "replacement_v8",
    "dependencies_v8",
    "input_conflict_v8",
    "diagnostic_v8",
    "abnormal_v8",
    "stationary_v8",
    "nms_choice_v8",
    "nms_record_v8",
    "promotion_v8",
    "reattempt_v8",
    "completion_v8",
    "lock_v8",
    "lock_match_v8",
    "lease_update_v8",
    "local_lease_v8",
    "queue_fence_v8",
    "queue_rows_v8",
    "wait_state_v8",
    "binding_v8",
    "inventory_v8",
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
    "jobs_v4",
    "batch_retries_v4",
    "parent_order_v4",
    "layout_v5",
    "array_wave_v5",
    "admission_v5",
    "device_v5",
    "release_v5",
    "factor_v6",
    "scientific_v6",
    "finite_v6",
    "lineage_v6",
    "ranking_v6",
    "compose_v6",
    "pair_v6",
    "molecular_v6",
    "selection_v7",
    "parents_v7",
    "training_v7",
    "partition_v7",
    "modes_v7",
    "column_v7",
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
    if (
        binding.component_v8(b"..") is not False
        or binding.manifest_path_v8(False, [b"..", b"file"], True) is not False
        or binding.replacement_v8(True, False, True) is not False
        or binding.dependencies_v8("resolution", False, False) != ["criterion", "search"]
        or binding.input_conflict_v8([(True, True, False)]) is not True
        or binding.diagnostic_v8("frame", False, False) != "NOT_TERMINATED_NORMALLY"
        or binding.abnormal_v8(None, True) is not True
    ):
        raise ValueError("invalid integrity decisions")
    probe_resolution(binding)
    probe_ownership(binding)
    probe_evidence(binding)
    if (
        binding.selection_v7([], None, False) != ([], [])
        or binding.parents_v7([(b"a", None)], [(b"a", None)]) != "unverified"
        or binding.training_v7(["missing-energy"], True) != (0, "missing-energy")
        or _pair(binding.partition_v7(2, 0, 0, True)) != (1, 2)
        or binding.modes_v7(True, True, False) != "missing-frequencies"
        or binding.column_v7(0, 1, [2, 3], [2, 3]) != "ready"
    ):
        raise ValueError("incompatible scientific handoff contract")
    # Reject inconsistent representations before the first discard or job.
    if (
        binding.scientific_v6([(2, False), (1, True)]) != ([0, 2, 3], [0, 1])
        or binding.finite_v6((0.0, None, None, None), [-1.0]) is not True
        or binding.ranking_v6("gibbs") != "gibbs_hartree"
        or binding.lineage_v6("a", None, 2, 1) != ("a-1", "a")
        or binding.molecular_v6(b"\x01\x01", b"\x01\x01", [0, 1], 0, 1) is not True
        or binding.factor_v6("hartree/bohr", "hartree/bohr", True) != -1.0
        or binding.compose_v6(["a", "b"], [0, 1], [1, 0]) != (["b", "a"], [1, 0])
        or binding.pair_v6((None, [], []), (None, [], [])) != "unverified"
    ):
        raise ValueError("incompatible scientific contract")
    probe = binding.jobs_v4([], False)
    methods = (
        "restart",
        "may_write",
        "report",
        "emit",
        "spent",
        "claim",
        "eligible",
        "register_round",
    )
    if not all(isbuiltin(getattr(probe, name)) for name in methods):
        raise ValueError("incomplete job ledger")
    if probe.emit() != [] or probe.may_write(True) is not False:
        raise ValueError("invalid read-only job ledger")
    # Detect a mixed installation before any discard or submission. The probe
    # uses only values, so it never touches devices, processes or the scheduler.
    if (
        binding.layout_v5(2, 4, 1, 16, 2, False) != "accept"
        or _pair(binding.array_wave_v5((8, 1), 16, 2, 3)) != (2, 1)
        or binding.admission_v5((16, 1), [(8, 1)], (8, 1)) is not False
        or binding.device_v5([b"first", b"second"], [b"first"]) != 1
        or binding.release_v5([(b"job", (8, 1))], [b"job"]) != [(8, 1)]
    ):
        raise ValueError("invalid resource planner")
    return _InstalledPlanner(binding)
