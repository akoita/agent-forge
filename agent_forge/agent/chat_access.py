"""The terminal's ``/access``: arguments and wording only.

What a level allows is in :mod:`agent_forge.agent.access`, shared with Studio.
"""

from __future__ import annotations

from typing import TYPE_CHECKING

from agent_forge.agent.access import (
    AccessAnswer,
    AccessState,
    access_gate,
    load_access,
    save_access,
)
from agent_forge.agent.permission_levels import PERMISSION_LEVEL_INFO, normalize_level

if TYPE_CHECKING:
    from collections.abc import Awaitable, Callable

    from agent_forge.agent.approvals import ApprovalGate, ApprovalRequest
    from agent_forge.agent.permission_levels import AutoGrant
    from agent_forge.agent.session import DevSession


def access_command(
    session: DevSession, state: AccessState | None, args: list[str]
) -> tuple[str, AccessState | None]:
    """Run ``/access`` and return its text and the state that applies now."""
    if not args:
        return _describe(session, state), state
    try:
        level = normalize_level(args[0] if len(args) == 1 else " ".join(args))
    except ValueError as exc:
        return str(exc), state
    # A level left unused here (--approval-mode was given) still holds the person's answers.
    kept = state or load_access(session) or AccessState(level)
    state = AccessState(level, kept.categories, kept.patterns)
    save_access(session, state)
    name, text = PERMISSION_LEVEL_INFO[level]
    return f"Access: {name}. {text}", state


def chat_gate(
    session: DevSession,
    access: AccessState,
    ask: Callable[[ApprovalRequest], Awaitable[AccessAnswer]] | None,
    *,
    reversible: bool,
    notify: Callable[[str], None] | None,
    save: Callable[[], object],
) -> ApprovalGate:
    """The gate for one turn at *access*, printing what a level allowed by itself."""

    def _granted(request: ApprovalRequest, grant: AutoGrant) -> None:
        if notify is not None:
            note = f" ({grant.note})" if grant.note else ""
            notify(f"  [allowed] {request.tool_name}: {grant.rule}{note}")

    def _remembered() -> None:
        save_access(session, access)
        save()

    return access_gate(
        ask,
        level=lambda: access.level,
        work_dir=session.repo_path,
        reversible=reversible,
        categories=access.categories,
        patterns=access.patterns,
        on_grant=_granted,
        on_remember=_remembered,
    )


def _describe(session: DevSession, state: AccessState | None) -> str:
    lines = ["Access levels (/access <level> picks one; all stay in the sandbox):"]
    for level, (name, text) in PERMISSION_LEVEL_INFO.items():
        mark = "*" if state is not None and state.level == level else " "
        lines.append(f"  {mark} {level:<9} {name}: {text}")
    if state is None:
        lines.append(f"None picked yet: --approval-mode {session.approval_mode} applies.")
        return "\n".join(lines)
    allowed = [*sorted(state.categories), *state.patterns]
    if allowed:
        lines.append(f"Always allowed in this session: {', '.join(allowed)}")
    return "\n".join(lines)
