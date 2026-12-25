"""Public projections of the role graph for the builder, projects and archived results."""

from __future__ import annotations

from typing import Any

import yaml

from chemrefine import roles
from chemrefine.errors import ConfigError

Row = dict[str, Any]


def directory() -> Row:
    """Expose exactly the same role catalog and local operations in every client."""
    from chemrefine.role_actions import examples

    return {**roles.catalog(), "actions": examples()}


def preview(config: Row, *, compile_steps: bool = False) -> Row:
    """Review even partial plans. Execution requires a separately validated configuration."""
    try:
        plan = config.get("role_plan")
        if plan is None:
            plan = roles.infer(config)
        if not isinstance(plan, dict) or not plan:
            raise ConfigError("Expected a versioned role plan.")
        source = {**config, "role_plan": plan}
        report = roles.review(source)
        result = {**report, "plan": plan}
        if compile_steps:
            result["config"] = {**roles.compile_plan(source), "role_plan": plan}
        return result
    except (ValueError, TypeError, KeyError, AttributeError, RecursionError):
        raise ConfigError("Check task inputs and step definitions.") from None


def bound_roles(plan: Row | None, number: int) -> tuple[str, ...]:
    """Preserve explicit associations without guessing a role from an energy or file."""
    return tuple(n["role"] for n in (plan or {}).get("nodes", []) if n.get("step") == number)


def role_ids(config: Row) -> list[str]:
    """List role codes in first-use order, preserving an explicit plan when available."""
    plan = config.get("role_plan") or roles.infer(config)
    return list(dict.fromkeys(node["role"] for node in plan["nodes"] if node["role"]))


def stage_metadata(manifest: Row) -> Row:
    """Prefer archived bindings, falling back to reproducible legacy step vocabulary."""
    steps = manifest["steps"]
    inferred = roles.infer(
        {
            "steps": [
                {
                    "step": s["number"],
                    "engine": s["engine"],
                    "operation": s.get("operation"),
                    "options": {"algorithm": s.get("algorithm")},
                }
                for s in steps
            ]
        }
    )
    stages = [
        s.get("roles") or list(filter(None, bound_roles(inferred, s["number"]))) for s in steps
    ]
    return {"stage_roles": stages, "roles": list(dict.fromkeys(t for row in stages for t in row))}


def metadata(document: Row) -> Row:
    """Derive display fields without rewriting a versioned project document."""
    if document["kind"] == "result":
        return stage_metadata(document["manifest"])
    if document["kind"] == "workflow":
        text = next(f["text"] for f in document["files"] if f["path"] == "input.yaml")
        return {"roles": role_ids(yaml.safe_load(text))}
    return {"roles": []}
