"""The plan document over ACP (#346): method names and the ``plan`` update.

The plan's rules live in :mod:`agent_forge.agent.session_plan`.
"""

from __future__ import annotations

from typing import Any

PLAN_GET_METHOD = "_agentforge/plan/get"
PLAN_EDIT_METHOD = "_agentforge/plan/edit"
PLAN_COMMENT_METHOD = "_agentforge/plan/comment"

#: Mode id of plan mode: read-only, and the agent writes a plan.
PLAN_MODE_ID = "plan"


def plan_entries(plan: dict[str, Any]) -> list[dict[str, str]]:
    """Return the plan as standard ACP ``plan`` entries."""
    return [
        {"content": step["title"], "priority": "medium", "status": step["status"]}
        for step in plan["steps"]
    ]


def plan_update(session_id: str, plan: dict[str, Any]) -> dict[str, Any]:
    """Build the ``session/update`` that carries the plan to the client.

    Standard ACP clients read ``entries``; Studio reads the full document in
    ``_meta.agentForge.plan``, with ids, checks and comments.
    """
    return {
        "sessionId": session_id,
        "update": {
            "sessionUpdate": "plan",
            "entries": plan_entries(plan),
            "_meta": {"agentForge": {"plan": plan}},
        },
    }
