"""Plan documents for interactive sessions (#346).

The agent writes the plan with the ``update_plan`` tool. The user edits steps
and comments on them from any interface. A comment reaches the agent before the
step runs: in the ``update_plan`` result that starts the step, or at the top of
the next turn. Each step may carry a check command; the turn receipt marks it
met when that command passed during the turn.

The plan lives in the session's metadata under ``plan``:

``{"steps": [...], "revision": int, "agentRevision": int, "nextId": int}``

``revision`` grows on every change. ``agentRevision`` is the revision the agent
last saw, so a user edit made after it is sent with the next turn.
"""

from __future__ import annotations

import copy
import re
from datetime import UTC, datetime
from typing import TYPE_CHECKING, Any

if TYPE_CHECKING:
    from collections.abc import Awaitable, Callable, Iterable

    from agent_forge.agent.journal import JournalEntry
    from agent_forge.agent.session import DevSession

PLAN_KEY = "plan"

STATUSES = ("pending", "in_progress", "completed")
CHECK_MET = "met"
CHECK_FAILED = "failed"
CHECK_NOT_RUN = "not_run"

MAX_STEPS = 30
MAX_TITLE = 300
MAX_CHECK = 300
MAX_COMMENT = 2000
MAX_COMMENTS_PER_STEP = 20

_COMMAND_TOOLS = frozenset({"run_shell", "shell_start"})
#: Shell text that can turn a check standing next to it into words that never run.
_NOT_PLAIN_RE = re.compile(r"[#\"'`\\]|\|\||<<|\b(?:exit|exec|if|while|for|case|function)\b|\(\)")

PLAN_MODE_INSTRUCTIONS = (
    "[Plan mode] Do not change files: edits and shell commands are refused. "
    "Read what you need, then write the plan with update_plan: short, ordered steps, "
    "each with a check command that proves it is done. End your answer with "
    "a two-line summary of the plan. The user will review, "
    "edit and comment on it before you carry it out."
)

FOLLOW_PLAN_INSTRUCTIONS = (
    "[Plan] Follow the plan below. Before each step, call update_plan with that step "
    "in_progress and read the user's comments in the result. Before you mark a step "
    "completed, run its check exactly as written, as a command of its own: only that "
    "run counts as proof."
)


#: What an interface sends when the user asks to start the plan.
RUN_PLAN_PROMPT = "Carry out the plan, one step at a time."


class PlanError(ValueError):
    """A plan change that is refused; the message is shown to the user."""


def _now() -> str:
    return datetime.now(UTC).isoformat(timespec="seconds")


def _text(value: Any, limit: int) -> str:
    return " ".join(str(value or "").split())[:limit]


def empty_plan() -> dict[str, Any]:
    """Return a plan with no steps."""
    return {"steps": [], "revision": 0, "agentRevision": 0, "nextId": 1}


def load_plan(dev: DevSession) -> dict[str, Any]:
    """Return a copy of the session's plan, or an empty plan."""
    raw = dev.metadata.get(PLAN_KEY)
    if not isinstance(raw, dict) or not isinstance(raw.get("steps"), list):
        return empty_plan()
    plan = copy.deepcopy(raw)
    plan.setdefault("revision", 0)
    plan.setdefault("agentRevision", 0)
    plan.setdefault("nextId", len(plan["steps"]) + 1)
    return plan


def save_plan(dev: DevSession, plan: dict[str, Any]) -> None:
    """Store *plan* on the session (the caller persists the session)."""
    dev.metadata[PLAN_KEY] = plan


def _new_id(plan: dict[str, Any], prefix: str) -> str:
    number = int(plan.get("nextId") or 1)
    plan["nextId"] = number + 1
    return f"{prefix}{number}"


def _step_index(plan: dict[str, Any]) -> dict[str, dict[str, Any]]:
    return {str(step.get("id")): step for step in plan["steps"]}


def _merge_steps(
    plan: dict[str, Any], incoming: list[dict[str, Any]], *, by_agent: bool
) -> list[dict[str, Any]]:
    """Return the new step list; known ids keep their comments and check results."""
    known = _step_index(plan)
    steps: list[dict[str, Any]] = []
    seen: set[str] = set()
    for item in incoming[:MAX_STEPS]:
        title = _text(item.get("title"), MAX_TITLE)
        if not title:
            continue
        step_id = str(item.get("id") or "")
        old = known.get(step_id) if step_id not in seen else None
        step = copy.deepcopy(old) if old else {"id": _new_id(plan, "s"), "comments": []}
        seen.add(str(step["id"]))
        step["title"] = title
        if "check" in item or old is None:
            step["check"] = _text(item.get("check"), MAX_CHECK)
        status = str(item.get("status") or "").lower()
        if by_agent and status in STATUSES:
            step["status"] = status
        step.setdefault("status", "pending")
        steps.append(step)
    return steps


def _undelivered(step: dict[str, Any]) -> list[dict[str, Any]]:
    return [c for c in step.get("comments", []) if not c.get("delivered")]


def _deliver(steps: Iterable[dict[str, Any]]) -> list[tuple[dict[str, Any], str]]:
    """Mark each undelivered comment of *steps* delivered and return them."""
    out: list[tuple[dict[str, Any], str]] = []
    for step in steps:
        for comment in _undelivered(step):
            comment["delivered"] = True
            comment["deliveredAt"] = _now()
            out.append((step, str(comment.get("text", ""))))
    return out


def render_plan(plan: dict[str, Any]) -> str:
    """Render the plan as the agent reads it."""
    lines = []
    for number, step in enumerate(plan["steps"], start=1):
        check = f" (check: {step['check']})" if step.get("check") else ""
        lines.append(f"{number}. [{step['status']}] {step['id']}: {step['title']}{check}")
    return "\n".join(lines) if lines else "(no steps)"


def _render_comments(delivered: list[tuple[dict[str, Any], str]]) -> str:
    if not delivered:
        return ""
    lines = ["User comments (follow them; they override your earlier idea of the step):"]
    lines.extend(f"- on {step['id']} ({step['title']}): {text}" for step, text in delivered)
    return "\n".join(lines)


def apply_agent_update(plan: dict[str, Any], incoming: list[dict[str, Any]]) -> str:
    """Apply the agent's ``update_plan`` call and return its result text.

    Comments on a step that is in progress after the call are delivered now.
    """
    plan["steps"] = _merge_steps(plan, incoming, by_agent=True)
    plan["revision"] = int(plan.get("revision") or 0) + 1
    plan["agentRevision"] = plan["revision"]
    started = [step for step in plan["steps"] if step["status"] == "in_progress"]
    delivered = _deliver(started)
    parts = ["Plan saved.", render_plan(plan)]
    note = _render_comments(delivered)
    if note:
        parts.append(note)
    return "\n\n".join(parts)


def apply_user_edit(plan: dict[str, Any], incoming: Any) -> None:
    """Apply the user's edit: titles, checks, order, added and removed steps."""
    if not isinstance(incoming, list):
        raise PlanError("steps must be a list")
    rows = [item for item in incoming if isinstance(item, dict)]
    plan["steps"] = _merge_steps(plan, rows, by_agent=False)
    plan["revision"] = int(plan.get("revision") or 0) + 1


def add_comment(plan: dict[str, Any], step_id: str, text: str) -> dict[str, Any]:
    """Add the user's comment to a step and return it."""
    body = str(text or "").strip()[:MAX_COMMENT]
    if not body:
        raise PlanError("A comment needs some text.")
    step = _step_index(plan).get(step_id)
    if step is None:
        raise PlanError("That step is no longer in the plan.")
    comments = step.setdefault("comments", [])
    if len(comments) >= MAX_COMMENTS_PER_STEP:
        raise PlanError("This step has too many comments; edit the step instead.")
    comment = {"id": _new_id(plan, "c"), "text": body, "at": _now(), "delivered": False}
    comments.append(comment)
    plan["revision"] = int(plan.get("revision") or 0) + 1
    return comment


def remove_comment(plan: dict[str, Any], step_id: str, comment_id: str) -> None:
    """Remove a comment the agent has not read yet."""
    step = _step_index(plan).get(step_id)
    comments = step.get("comments", []) if step else []
    for comment in comments:
        if comment.get("id") == comment_id:
            if comment.get("delivered"):
                raise PlanError("The agent has already read this comment.")
            comments.remove(comment)
            plan["revision"] = int(plan.get("revision") or 0) + 1
            return
    raise PlanError("That comment is gone.")


def turn_task(prompt: str, plan: dict[str, Any], *, plan_mode: bool) -> str:
    """Return the task the model reads for this turn; marks sent comments delivered.

    The user's prompt stays first. In plan mode the plan-mode rules follow. With
    a plan that has open steps, the plan follows when the user changed it since
    the agent last saw it or left comments the agent has not read.
    """
    blocks = [prompt]
    if plan_mode:
        blocks.append(PLAN_MODE_INSTRUCTIONS)
    open_steps = [step for step in plan["steps"] if step["status"] != "completed"]
    changed = int(plan.get("revision") or 0) > int(plan.get("agentRevision") or 0)
    if open_steps and (changed or any(_undelivered(step) for step in plan["steps"])):
        if not plan_mode:
            blocks.append(FOLLOW_PLAN_INSTRUCTIONS)
        blocks.append("Current plan (the user may have edited it):\n" + render_plan(plan))
        # Comments on finished steps are sent too: the user may want them redone.
        note = _render_comments(_deliver(plan["steps"]))
        if note:
            blocks.append(note)
        plan["agentRevision"] = plan["revision"]
    return "\n\n".join(blocks)


def _same_command(ran: str, check: str) -> bool:
    """Whether the command *ran* is the check.

    It may stand alone, end a chain (``cd x && check``), or start an ``&&``
    chain (``check && echo ok``), where the chain only succeeds if the check did.
    What stands around it must be plain commands: a comment, a quote or ``||``
    could keep the check from running.
    """
    ran_n = " ".join(ran.split())
    check_n = " ".join(check.split())
    if not check_n:
        return False
    if ran_n == check_n:
        return "\n" not in ran.strip() or ran.strip() == check.strip()
    around = ""
    if ran_n.endswith(("&& " + check_n, "; " + check_n)):
        around = ran_n[: -len(check_n)]
    elif ran_n.startswith(check_n + " && "):
        around = ran_n[len(check_n) :]
    return bool(around) and not _NOT_PLAIN_RE.search(around)


def record_checks(
    plan: dict[str, Any], entries: Iterable[JournalEntry], turn: int
) -> list[dict[str, Any]]:
    """Mark each step's check met, failed or not run in this turn.

    Updates ``lastCheck`` on steps whose check ran, and returns one receipt row
    per step that has a check. A step marked completed whose check has not
    passed is flagged ``unproven``.
    """
    runs: list[tuple[str, int]] = []
    for entry in entries:
        if entry.kind != "action_result":
            continue
        data = entry.data
        name = data.get("tool_name")
        command = (data.get("arguments") or {}).get("command")
        if name in _COMMAND_TOOLS and isinstance(command, str):
            result = data.get("result") or {}
            # "error" is not a failure: it also holds what a passing command wrote to
            # stderr, where many test runners print their results.
            code = result.get("exit_code")
            runs.append((command, int(code) if code is not None else int("error" in result)))
    rows: list[dict[str, Any]] = []
    for step in plan["steps"]:
        check = str(step.get("check") or "")
        if not check:
            continue
        exits = [code for command, code in runs if _same_command(command, check)]
        if exits:
            result = CHECK_MET if exits[-1] == 0 else CHECK_FAILED
            step["lastCheck"] = {"result": result, "turn": turn, "exitCode": exits[-1]}
        else:
            result = CHECK_NOT_RUN
        proven = (step.get("lastCheck") or {}).get("result") == CHECK_MET
        rows.append(
            {
                "id": step["id"],
                "title": step["title"],
                "check": check,
                "status": step["status"],
                "result": result,
                "unproven": step["status"] == "completed" and not proven,
            }
        )
    if any(step.get("lastCheck", {}).get("turn") == turn for step in plan["steps"]):
        # A check result is news to the user, not to the agent: keep "seen" as it was.
        seen = plan.get("revision") == plan.get("agentRevision")
        plan["revision"] = int(plan.get("revision") or 0) + 1
        if seen:
            plan["agentRevision"] = plan["revision"]
    return rows


class SessionPlanBoard:
    """The ``update_plan`` tool's view of one session's plan document."""

    def __init__(
        self, dev: DevSession, on_change: Callable[[dict[str, Any]], Awaitable[None]]
    ) -> None:
        """Bind to *dev*; *on_change* saves the session and shows the new plan."""
        self._dev = dev
        self._on_change = on_change

    async def update_from_agent(self, steps: list[dict[str, Any]]) -> str:
        """Store the agent's steps and return the text it reads back."""
        plan = load_plan(self._dev)
        text = apply_agent_update(plan, steps)
        save_plan(self._dev, plan)
        await self._on_change(plan)
        return text


def begin_plan_turn(dev: DevSession, prompt: str, *, plan_mode: bool) -> tuple[str, bool]:
    """Return the turn's task, and whether the stored plan changed (the caller saves)."""
    plan = load_plan(dev)
    before = (plan["revision"], plan["agentRevision"])
    task = turn_task(prompt, plan, plan_mode=plan_mode)
    changed = (plan["revision"], plan["agentRevision"]) != before or task != prompt
    if changed:
        save_plan(dev, plan)
    return task, changed


def finish_plan_turn(
    dev: DevSession, entries: Iterable[JournalEntry], turn: int
) -> list[dict[str, Any]]:
    """Store the turn's check results; returns one row per step that has a check."""
    plan = load_plan(dev)
    if not plan["steps"]:
        return []
    rows = record_checks(plan, entries, turn)
    save_plan(dev, plan)
    return rows
