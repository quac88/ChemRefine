"""Scientific task plans, typed connections and lowering into the existing job pipeline.

The plan is an extra contract. A task may belong to an existing job, to a
local review, or to no job at all. Only an ordered, fully resolved set of job
bindings can enter the pipeline. Planning never imports a computational backend,
reads a user's templates, grants hardware permission or submits a job.
"""

from __future__ import annotations

from collections import Counter
from copy import deepcopy
from typing import Annotated, Any

from pydantic import BaseModel, ConfigDict, Field, JsonValue, ValidationError

from chemrefine import io
from chemrefine import role_catalog as directory
from chemrefine.config import Config, NmsKnobs, StepConfig
from chemrefine.engines.api import (
    ENGINES,
    PreflightChecking,
    get_engine,
    get_step_engine,
    plan_inputs,
)
from chemrefine.errors import ChemRefineError, ConfigError
from chemrefine.role_catalog import catalog as catalog
from chemrefine.role_numbers import portable_digest

_Code = Annotated[str, Field(pattern=r"^[A-Za-z0-9][A-Za-z0-9_.-]{0,95}$")]
_Row = dict[str, Any]


class _Contract(BaseModel):
    """Keep role data portable and forbid implicit conversions of IDs and scalar types."""

    model_config = ConfigDict(frozen=True, strict=True, extra="forbid", allow_inf_nan=False)


class TaskNode(_Contract):
    """One task invocation. Several distinct roles can attach to one scheduled step."""

    id: _Code
    role: str = Field(pattern=r"^(T[0-9]{2})?$")
    step: int | None = Field(default=None, ge=1)
    settings: dict[str, JsonValue] = Field(default_factory=dict)
    inputs: dict[str, JsonValue] = Field(default_factory=dict)
    evidence: dict[str, JsonValue] | None = None


class Connection(_Contract):
    """A directed, typed use, identified by invocation IDs rather than human labels."""

    source: _Code
    target: _Code
    record: str = Field(pattern=r"^D[0-9]{2}$")


class RolePlan(_Contract):
    """Versioned scientific workflow. Nodes are in proposed execution order."""

    version: int = Field(ge=1, le=1)
    nodes: list[TaskNode] = Field(max_length=1024)
    links: list[Connection] = Field(default_factory=list, max_length=4096)


def _steps(config: _Row) -> list[_Row]:
    """Use copies so review cannot change an advanced option, template or path in the GUI."""
    items = config.get("steps", [])
    if not isinstance(items, list):
        raise ConfigError("Supply an ordered list of steps.")
    return [
        item.model_dump(mode="json", exclude_unset=True)
        if isinstance(item, StepConfig)
        else deepcopy(item)
        for item in items
    ]


def _method(step: _Row) -> str | None:
    """Accept the short and long spelling of a named algorithm."""
    engine = ENGINES.get(str(step.get("engine")).lower())
    model = getattr(engine, "options_cls", None)
    if model is None or "algorithm" not in model.accepted_names():
        return None
    try:
        parsed = model.from_raw_lenient(step.get("options"))
    except (ConfigError, TypeError, AttributeError):
        return None
    return str(parsed.algorithm.name)


def _operation(step: _Row) -> str | None:
    """Normalize operation spellings without inventing a template's contents."""
    value = step.get("operation")
    return value.lower().replace("+", "_") if isinstance(value, str) else None


def _matches(step: _Row, binding: _Row) -> bool:
    """Keep explicit choices when valid, rejecting unrelated engine/method pairs."""
    if binding["engine"] != str(step.get("engine")).lower():
        return False
    if binding.get("algorithm") and binding["algorithm"] != _method(step):
        return False
    op = _operation(step)
    if op is None:
        return bool(binding["default"])
    return bool(binding["operation"] == op)


def _infer_role(step: _Row, tasks: dict[str, _Row]) -> str:
    """Only infer a role when an explicit operation or an engine default supplies it."""
    operation = _operation(step)
    if operation is None:
        operation = next(
            (
                b["operation"]
                for task in tasks.values()
                for b in task["bindings"]
                if b["default"] and _matches(step, b)
            ),
            None,
        )
    role: str | None
    method = _method(step)
    if operation == "sp" and method in directory.EXCITED:
        role = "T10"
    else:
        role = directory.OPERATIONS.get(operation or "") or directory.REPORTS.get(method or "")
    if role and any(_matches({**step, "operation": operation}, b) for b in tasks[role]["bindings"]):
        return role
    return ""


def infer(config: _Row) -> _Row:
    """Suggest reversible scientific roles for a legacy workflow, preserving all raw steps.

    An empty role explicitly requests inspection. This never guesses optimizer
    intent from the step name or turns an arbitrary script into a force provider.
    """
    nodes: list[_Row] = []
    links: list[_Row] = []
    tasks = directory.interfaces()
    for index, step in enumerate(_steps(config), 1):
        if not isinstance(step, dict):
            raise ConfigError("Every step must be an object.")
        number = step.get("step", index)
        task = _infer_role(step, tasks)
        key = f"step{index}"
        if nodes and task and nodes[-1]["role"]:
            previous = nodes[-1]["role"]
            if _port(tasks[previous], "outputs", "D01") and _port(tasks[task], "inputs", "D01"):
                links.append({"source": nodes[-1]["id"], "target": key, "record": "D01"})
        nodes.append({"id": key, "role": task, "step": number})
        options = step.get("options") or {}
        sample = step.get("sample") or {}
        if step.get("nms") and isinstance(options, dict):
            for role, target in directory.NMS.items():
                if options.get("target") == target:
                    nodes.append({"id": key + "-modes", "role": role, "step": number})
        if isinstance(sample, dict):
            for role, method in directory.SELECTION.items():
                if sample.get("method") == method:
                    nodes.append({"id": key + "-select", "role": role, "step": number})
    return {"version": 1, "nodes": nodes, "links": links}


def _port(task: _Row, side: str, record: str) -> set[str]:
    """Retain alternative and conditional uses when one record has several ports."""
    return {p["role"] for p in task[side] if p["record"] == record}


def _merge(output: _Row, values: _Row) -> None:
    """Apply an explicit role setting exactly once. Never replace an unreconciled choice."""
    for key, value in values.items():
        if key in output and output[key] is not None and output[key] != value:
            raise ConfigError(f"Resolve conflicting {key} settings on this step and its role.")
        output[key] = deepcopy(value)


def _attach(node: TaskNode, step: _Row, parent: str) -> None:
    """Translate a configuration role into exactly the controls that a worker will read."""
    role = node.role
    settings = dict(node.settings)
    engine = get_engine(step["engine"])
    if role == "T06":
        if settings.keys() - {"charge", "multiplicity"}:
            raise ConfigError("Use charge and multiplicity for a state selection.")
        _merge(step, settings)
    elif role in directory.SELECTION:
        if parent in {"T42", "T48"}:
            raise ConfigError("An energy selection requires an energy-bearing collection.")
        sample = step.get("sample") or {}
        _merge(sample, settings)
        _merge(sample, {"method": directory.SELECTION[role]})
        if role != "T30" and not {"count", "window_kcalmol"}.intersection(sample):
            sample["count"] = 1
        step["sample"] = sample
    elif role in directory.ANALYSIS:
        if (
            settings
            or (role == "T21" and parent != "T20")
            or (role == "T31" and parent in {"T32", "T42", "T48"})
        ):
            raise ConfigError("Attach this report to a compatible calculation without overrides.")
    else:
        options = step.setdefault("options", {})
        if role in directory.NMS:
            if parent not in {"T08", "T13", "T14", "T15", "T20"} or not hasattr(
                engine, "nms_input_info"
            ):
                raise ConfigError("Normal-mode sampling needs a compatible frequency template.")
            if settings.keys() - NmsKnobs.model_fields.keys():
                raise ConfigError("Use only normal-mode settings for this task.")
            _merge(options, settings)
            _merge(options, {"target": directory.NMS[role]})
            NmsKnobs.from_raw(options)
            _merge(step, {"nms": True})
        elif role == "T33":
            cls = getattr(engine, "options_cls", None)
            if not settings.get(
                "model_path",
                getattr(cls.from_raw_lenient(options) if cls else None, "model_path", None),
            ) or settings.keys() - {
                "task_name",
                "model_path",
            }:
                raise ConfigError("Provide a model_path and its matching provider task.")
            _merge(options, settings)
        elif role == "T34":
            if settings.keys() - {"localized", "tensor_folder"}:
                raise ConfigError("Use localized or tensor_folder for orbital extraction.")
            _merge(options, {"save_tensors": True, **settings})
        else:
            if settings.keys() - {"max_bytes"}:
                raise ConfigError("Use max_bytes for the bound circuit export limit.")
            spec = (
                engine.component_catalog()["algorithm"]
                if hasattr(engine, "component_catalog")
                else None
            )
            method = spec.components.get(_method(step) or spec.default) if spec else None
            if (
                method is None
                or "bound_circuit" not in method.capabilities
                or parent not in {"T05", "T10"}
            ):
                raise ConfigError("Select a molecular solver that exports bound circuits.")
            export = options.setdefault("circuit_export", {})
            if not isinstance(export, dict):
                raise ConfigError("Enable circuit export on the source calculation.")
            _merge(export, settings)
        if role not in directory.NMS:
            cls = getattr(engine, "options_cls", None)
            if cls is None or options.keys() - cls.accepted_names() - NmsKnobs.model_fields.keys():
                raise ConfigError("The selected implementation cannot consume these settings.")
            cls.from_raw(StepConfig.model_validate(step).engine_options())


def _evidence(node: TaskNode) -> None:
    """Never accept an edited decision or a stale output after changing the input records."""
    proof = node.evidence
    if not proof:
        raise ConfigError("Evaluate this task and retain the evidence before use.")
    from chemrefine.role_actions import validate_evidence

    validate_evidence(node.role, proof)
    if (node.inputs and portable_digest(proof.get("inputs")) != portable_digest(node.inputs)) or (
        node.settings and portable_digest(proof.get("settings")) != portable_digest(node.settings)
    ):
        raise ConfigError("Inputs or settings changed. Evaluate this task again.")


def _bind(
    node: TaskNode, task: _Row, steps: list[_Row], owners: dict[int, str], config: _Row
) -> None:
    """Resolve one node against the selected provider and parent operation."""
    mode = task["mode"]
    number = node.step
    if mode == "review" or (mode == "report" and number is None):
        if number is not None:
            raise ConfigError("Evidence tasks are independent of scheduled steps.")
        _evidence(node)
        return
    if node.evidence is not None or node.inputs:
        raise ConfigError("Do not attach unverified evidence to a worker step.")
    if mode == "input":
        if number is not None or node.settings or not config.get("input"):
            raise ConfigError("Select a workflow input file. Preparation does not own a job.")
        return
    if number is None or number > len(steps):
        raise ConfigError("Bind this role to an existing calculation step.")
    step = steps[number - 1]
    if mode == "calculation":
        if node.settings:
            raise ConfigError("Use the bound step's options for calculation settings.")
        if not any(_matches(step, b) for b in task["bindings"]):
            raise ConfigError("Select a compatible engine, operation and algorithm for this task.")
    else:
        if number not in owners:
            raise ConfigError("Attach this task to a calculation.")
        original = config["steps"][number - 1]
        if node.role == "T33" and isinstance(original, StepConfig):
            value = node.settings.get("model_path")
            if isinstance(value, str) and value:
                path = original.source_dir / io.expand_home(value)
                if path.resolve().as_posix() == step.get("options", {}).get("model_path"):
                    node = node.model_copy(
                        update={
                            "settings": {**node.settings, "model_path": path.resolve().as_posix()}
                        }
                    )
        _attach(node, step, owners[number])
    StepConfig.model_validate(step)


# A plan may add a dependency only where a provider already owns resolution,
# member-by-member verification and export of that precise input product.
_PRODUCTS = {
    "T38": ("D25", {"T37"}),
    "T39": ("D25", {"T37"}),
    "T40": ("D24", {"T39"}),
    "T41": ("D25", {"T05"}),
    "T43": ("D21", {"T05", "T10"}),
    "T44": ("D25", {"T37"}),
    "T45": ("D25", {"T37"}),
    "T46": ("D26", {"T37"}),
    "T47": ("D21", {"T05", "T10"}),
}


def _product_link(steps: list[_Row], before: int, after: int) -> None:
    """Bind the selected product, rejecting any conflicting authored source or root."""
    if before >= after:
        raise ConfigError("The provider input must come from an earlier calculation.")
    options = steps[after - 1].setdefault("options", {})
    source = options.get("source")
    if source is None:
        options["source"] = {"step": before}
        return
    selector = (
        after - 1
        if source == "previous"
        else source.get("step")
        if isinstance(source, dict)
        else None
    )
    if selector != before and (not selector or selector != steps[before - 1].get("name")):
        raise ConfigError("The selected product conflicts with the step's existing source.")


def _check_providers(steps: list[_Row], config: _Row) -> None:
    """Reuse provider validation after binding all attachments, with no files or job calls."""
    # Do not pass role_plan to Config recursively. No source paths are read here.
    cfg = Config(
        steps=[StepConfig.model_validate(s) for s in steps],
        charge=config.get("charge", 0),
        multiplicity=config.get("multiplicity", 1),
    )
    planned = plan_inputs(cfg)
    for step in planned.steps:
        engine = get_step_engine(step)
        if isinstance(engine, PreflightChecking):
            engine.check_step(
                step,
                charge=step.effective_charge(cfg.charge),
                multiplicity=step.effective_multiplicity(cfg.multiplicity),
            )


def _link(
    link: Connection,
    source: TaskNode,
    target: TaskNode,
    tasks: dict[str, _Row],
    steps: list[_Row],
    rules: dict[tuple[str, str], dict[str, str]],
) -> None:
    """Require a typed port pair and an implemented path between those invocations."""
    rule = rules.get((source.role, target.role), {})
    emitted = _port(tasks[source.role], "outputs", link.record)
    accepted = _port(tasks[target.role], "inputs", link.record)
    if not emitted or not accepted:
        raise ConfigError("Choose a record emitted by the source and read by the destination.")
    if emitted == {"Native"} or accepted == {"Manual"}:
        raise ConfigError("Inspect and convert native evidence before connecting these records.")
    if source.evidence and target.evidence:
        values = source.evidence["outputs"]
        inputs = target.evidence["inputs"]
        if (
            not isinstance(values, dict)
            or not isinstance(inputs, dict)
            or link.record not in values
            or portable_digest(inputs.get(link.record)) != portable_digest(values[link.record])
        ):
            raise ConfigError(
                "The reviewed records do not match. Bind the exact upstream revision."
            )
        return
    if source.role == "T01" and target.step == 1 and link.record in {"D01", "D02"}:
        return
    if source.step is None or target.step is None:
        raise ConfigError("Materialize a checked input before crossing the evidence boundary.")
    if source.step == target.step:
        if rule.get("condition") not in {"Attach", "Report"}:
            raise ConfigError("Roles in one job must use an explicit configuration or report port.")
        return
    if link.record in {"D01", "D02"} and target.step == source.step + 1:
        return
    if (
        source.role == "T09"
        and target.role == "T32"
        and link.record in {"D03", "D04", "D07"}
        and target.step == source.step + 1
    ):
        return
    product = _PRODUCTS.get(target.role)
    if product and link.record == product[0] and source.role in product[1]:
        _product_link(steps, source.step, target.step)
        return
    raise ConfigError("No executable transfer for this record. Supply a verified input first.")


def _review(plan: RolePlan, steps: list[_Row], config: _Row) -> _Row:
    """Collect independent issues. Only ready plans may be lowered."""
    tasks = directory.interfaces()
    issues: list[str] = []
    owners: dict[int, str] = {}
    nodes: list[_Row] = []
    links: list[_Row] = []
    ids = Counter(n.id for n in plan.nodes)
    index = {n.id: i for i, n in enumerate(plan.nodes)}
    for n in plan.nodes:
        if directory.mode(n.role) == "calculation" and n.step is not None:
            if n.step in owners:
                issues.append(f"Step {n.step} has multiple calculation owners.")
            owners[n.step] = n.role
    if not steps:
        issues.append("A runnable workflow needs at least one calculation.")
    if list(owners) != list(range(1, len(steps) + 1)):
        issues.append("Bind every step to exactly one calculation role in execution order.")
    seen: set[tuple[int | None, str]] = set()
    for n in plan.nodes:
        errors: list[str] = []
        if ids[n.id] > 1:
            errors.append("Task invocation IDs must be unique.")
        if n.role not in tasks:
            errors.append("Choose a role from the scientific catalog.")
        else:
            if (n.step is not None or n.role == "T01") and (n.step, n.role) in seen:
                errors.append("This role is already bound to that step.")
            seen.add((n.step, n.role))
            try:
                _bind(n, tasks[n.role], steps, owners, config)
            except ChemRefineError as exc:
                errors.append(str(exc))
            except (ValidationError, TypeError, KeyError, AttributeError):
                errors.append("Check the step settings against this role's input contract.")
        status = "ready" if not errors else "review" if n.role in directory.ACTIONS else "blocked"
        nodes.append(
            {"id": n.id, "role": n.role, "step": n.step, "status": status, "issues": errors}
        )
        issues.extend(f"{n.id}: {e}" for e in errors)
    rules = directory.handoffs()
    connected: set[tuple[str, str, str]] = set()
    for link in plan.links:
        errors = []
        edge = (link.source, link.target, link.record)
        if edge in connected:
            errors.append("Duplicate connection.")
        connected.add(edge)
        if (
            not ids[link.source] == ids[link.target] == 1
            or index[link.source] >= index[link.target]
        ):
            errors.append("Connect a unique earlier task to a later task.")
        else:
            a, b = index[link.source], index[link.target]
            rule = rules.get((plan.nodes[a].role, plan.nodes[b].role))
            if rule and rule["condition"] == "Blocked":
                errors.append(rule["requirement"])
            elif nodes[a]["issues"] or nodes[b]["issues"]:
                errors.append("Resolve both task contracts before binding their records.")
            else:
                try:
                    _link(link, plan.nodes[a], plan.nodes[b], tasks, steps, rules)
                except ConfigError as exc:
                    errors.append(str(exc))
        links.append(
            {**link.model_dump(), "status": "blocked" if errors else "ready", "issues": errors}
        )
        issues.extend(f"{link.source} → {link.target}: {e}" for e in errors)
    if not issues:
        try:
            _check_providers(steps, config)
        except ValidationError:
            issues.append("Check number, name, charge and spin settings for each step.")
        except ChemRefineError as exc:
            issues.append(str(exc))
    return {"ready": not issues, "nodes": nodes, "links": links, "steps": steps, "issues": issues}


def review(config: _Row) -> _Row:
    """Inspect either a draft or an existing configuration without dispatch or mutation."""
    try:
        raw = config.get("role_plan")
        plan = RolePlan.model_validate(infer(config) if raw is None else raw)
        steps = _steps(config)
        if any(
            not isinstance(step, dict) or type(step.get("step")) is not int or step["step"] != n
            for n, step in enumerate(steps, 1)
        ):
            raise ConfigError("Provide contiguous ordered step numbers starting at one.")
        return _review(plan, steps, config)
    except (ValidationError, ConfigError, RecursionError):
        return {
            "ready": False,
            "nodes": [],
            "links": [],
            "steps": [],
            "issues": ["Check the version, task IDs, numbered steps and typed connection fields."],
        }


def compile_plan(config: _Row) -> _Row:
    """Lower a verified plan into pipeline fields. The caller retains the source plan."""
    result = review(config)
    if not result["ready"]:
        raise ConfigError("Scientific plan: " + " ".join(result["issues"]))
    # Keep normalized input paths and immutable, non-serialized file provenance
    # when an existing Config is revalidated after anchoring or a budget update.
    steps = list(result["steps"])
    for i, prior in enumerate(config["steps"]):
        if isinstance(prior, StepConfig):
            validated = StepConfig.model_validate(steps[i])
            steps[i] = prior.model_copy(
                update={k: getattr(validated, k) for k in validated.model_fields_set}
            )
    return {
        **{key: value for key, value in config.items() if key != "role_plan"},
        "steps": steps,
    }


def check_template(plan: _Row | None, step: StepConfig, engine: Any, text: str) -> None:
    """Enforce declared native intent against the actual file before any submission."""
    if plan is None or not hasattr(engine, "role_intent"):
        return
    for node in plan["nodes"]:
        role = node["role"]
        if node.get("step") != step.step or directory.mode(role) != "calculation":
            continue
        intent = engine.role_intent(text)
        expected = role if role in {"T09", "T13", "T14", "T15", "T20"} else step.operation
        if intent != expected:
            raise ConfigError(
                f"Step {step.step} template requests {intent}, incompatible with {role}. "
                "Review its native directives or choose the matching task."
            )
