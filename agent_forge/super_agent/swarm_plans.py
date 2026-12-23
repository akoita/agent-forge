"""Saved swarm plans: reusable ``start_swarm`` arguments kept in the folder.

A plan is a YAML file in ``.agent-forge/swarms/<name>.yaml`` (issue #399). It
holds the same fields the supervisor's ``start_swarm`` tool takes, so a team
can keep, review and reuse a swarm setup. Starting a plan still shows the
approval card with its cost estimate; a plan never starts anything alone.

Example::

    title: Debug a failing test
    pattern: hypothesis
    goal: tests/test_api.py fails on CI only
    hypotheses:
      - The test depends on the local time zone
      - A fixture leaks state between tests
"""

from __future__ import annotations

import re
from pathlib import Path
from typing import Any

import yaml

PLAN_DIR = Path(".agent-forge") / "swarms"
"""Where saved plans live, relative to the folder root."""

PLAN_FIELDS = frozenset(
    {
        "title",
        "description",
        "goal",
        "pattern",
        "instructions",
        "count",
        "members",
        "lenses",
        "hypotheses",
        "refute",
        "select",
        "min_confidence",
        "caps",
    }
)
_NAME = re.compile(r"^[a-z0-9][a-z0-9_-]{0,63}$")
_MAX_BYTES = 64_000


class SwarmPlanError(ValueError):
    """A saved plan is missing, unreadable, or holds unknown fields."""


def _plan_dir(root: Path) -> Path:
    return (root / PLAN_DIR).resolve()


def _plan_path(root: Path, name: str) -> Path:
    """The file of plan *name*, refusing names or links that leave the plan folder."""
    clean = name.strip().removesuffix(".yaml").removesuffix(".yml")
    if not _NAME.match(clean):
        msg = f"{name!r} is not a plan name: use lowercase letters, digits, - and _."
        raise SwarmPlanError(msg)
    folder = _plan_dir(root)
    for suffix in (".yaml", ".yml"):
        path = (folder / f"{clean}{suffix}").resolve()
        if path.parent != folder:
            msg = f"Plan {clean!r} points outside {PLAN_DIR}."
            raise SwarmPlanError(msg)
        if path.is_file():
            return path
    msg = f"No saved plan {clean!r} in {PLAN_DIR}."
    raise SwarmPlanError(msg)


def load_plan(root: Path, name: str) -> dict[str, Any]:
    """Read and check the saved plan *name*.

    Only the shape is checked here; the swarm runtime validates the plan
    itself when it starts.

    Raises:
        SwarmPlanError: The plan is missing, too large, not YAML, or holds
            fields ``start_swarm`` does not take.
    """
    path = _plan_path(root, name)
    if path.stat().st_size > _MAX_BYTES:
        msg = f"Plan {name!r} is larger than {_MAX_BYTES // 1000} KB."
        raise SwarmPlanError(msg)
    try:
        data = yaml.safe_load(path.read_text(encoding="utf-8"))
    except (OSError, UnicodeDecodeError, yaml.YAMLError) as exc:
        msg = f"Plan {name!r} is not readable YAML: {exc}"
        raise SwarmPlanError(msg) from exc
    if not isinstance(data, dict):
        msg = f"Plan {name!r} must be a mapping of start_swarm fields."
        raise SwarmPlanError(msg)
    unknown = sorted(str(k) for k in data if k not in PLAN_FIELDS)
    if unknown:
        msg = f"Plan {name!r} has unknown fields: {', '.join(unknown)}."
        raise SwarmPlanError(msg)
    if not data.get("pattern"):
        msg = f"Plan {name!r} needs a pattern."
        raise SwarmPlanError(msg)
    return data


def list_plans(root: Path) -> list[dict[str, Any]]:
    """Every saved plan with its name, title, pattern and description, or why it is broken."""
    folder = _plan_dir(root)
    if not folder.is_dir():
        return []
    out: list[dict[str, Any]] = []
    for path in sorted(folder.iterdir()):
        if path.suffix not in (".yaml", ".yml") or not _NAME.match(path.stem):
            continue
        row: dict[str, Any] = {"name": path.stem}
        try:
            plan = load_plan(root, path.stem)
        except SwarmPlanError as exc:
            row["error"] = str(exc)
        else:
            row.update(
                title=str(plan.get("title") or path.stem),
                pattern=str(plan["pattern"]),
                description=str(plan.get("description") or ""),
            )
        out.append(row)
    return out


def merge_plan(plan: dict[str, Any], args: dict[str, Any]) -> dict[str, Any]:
    """The plan's fields, with every field set in *args* taking precedence."""
    merged = {k: v for k, v in plan.items() if k != "description"}
    merged.update({k: v for k, v in args.items() if k != "plan" and v not in (None, "", [])})
    return merged


__all__ = [
    "PLAN_DIR",
    "PLAN_FIELDS",
    "SwarmPlanError",
    "list_plans",
    "load_plan",
    "merge_plan",
]
