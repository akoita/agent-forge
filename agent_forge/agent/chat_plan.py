"""The terminal's ``/plan``: arguments and wording only.

The plan's rules are in :mod:`agent_forge.agent.session_plan`, shared with Studio.
"""

from __future__ import annotations

from typing import TYPE_CHECKING, Any

from agent_forge.agent.session_plan import (
    CHECK_MET,
    RUN_PLAN_PROMPT,
    PlanError,
    add_comment,
    apply_user_edit,
    load_plan,
    save_plan,
)

if TYPE_CHECKING:
    from agent_forge.agent.session import DevSession

_NO_PLAN = "No plan yet. /plan <request> has the agent write one without changing anything."
_STATUS = {"pending": " ", "in_progress": ">", "completed": "x"}


def plan_command(session: DevSession, text: str) -> tuple[str, dict[str, Any]]:
    """Run ``/plan`` with *text*, everything typed after it.

    Returns the text to print and the payload. A payload with ``prompt`` starts
    a turn, in plan mode when ``plan_mode`` is true. The caller saves *session*.
    """
    text = text.strip()
    plan = load_plan(session)
    if not text:
        return render_for_user(plan), {"plan": plan}
    if text == "go":
        if all(step["status"] == "completed" for step in plan["steps"]):
            return ("The plan is done." if plan["steps"] else _NO_PLAN), {}
        return "Carrying out the plan.", {"prompt": RUN_PLAN_PROMPT, "plan_mode": False}
    if text == "clear":
        apply_user_edit(plan, [])
        save_plan(session, plan)
        return "Plan cleared.", {}
    words = text.split(None, 2)
    if words[0] == "comment" and len(words) > 1 and words[1].isdecimal():
        number = int(words[1])
        if not 1 <= number <= len(plan["steps"]):
            return f"The plan has no step {number}. Type /plan to see it.", {}
        try:
            add_comment(plan, str(plan["steps"][number - 1]["id"]), " ".join(words[2:]))
        except PlanError as exc:
            return str(exc), {}
        save_plan(session, plan)
        return f"Comment saved. The agent reads it before it starts step {number}.", {}
    return "Planning. Nothing will be changed.", {"prompt": text, "plan_mode": True}


def render_for_user(plan: dict[str, Any]) -> str:
    """The plan with each step's state, check result and unread comments."""
    steps = plan["steps"]
    if not steps:
        return _NO_PLAN
    done = sum(step["status"] == "completed" for step in steps)
    lines = [f"Plan ({done} of {len(steps)} done):"]
    for number, step in enumerate(steps, start=1):
        lines.append(f"  [{_STATUS[step['status']]}] {number}. {step['title']}")
        if step.get("check"):
            lines.append(f"         check: {step['check']} ({_check_state(step)})")
        lines.extend(
            f"         waiting for the agent: {comment['text']}"
            for comment in step.get("comments", [])
            if not comment.get("delivered")
        )
    if done < len(steps):
        lines.append("/plan go carries it out. /plan comment <step> <text> steers a step.")
    return "\n".join(lines)


def _check_state(step: dict[str, Any]) -> str:
    last = step.get("lastCheck")
    state = "not run yet" if not last else "passed" if last["result"] == CHECK_MET else "failed"
    if step["status"] == "completed" and state != "passed":
        state += "; marked done without proof"
    return state
