"""A session's access level and answers, and the gate they make (RFC-008).

Every interface builds its gate here. It only supplies *ask*: how to put a
question to the person and read the answer.
"""

from __future__ import annotations

from dataclasses import dataclass, field
from typing import TYPE_CHECKING

from agent_forge.agent.approvals import (
    UNREADABLE_COMMAND_CATEGORY,
    ApprovalGate,
    ApprovalRequest,
    asks_after_outside_text,
    command_matches_pattern,
    note_allowed_without_asking,
)
from agent_forge.agent.permission_levels import (
    LEVEL_APPROVAL_MODE,
    REVIEW_STEP_CATEGORY,
    WORKSPACE_REVERSIBLE_CATEGORIES,
    AutoGrant,
    decide_by_level,
    normalize_level,
)
from agent_forge.outside_text import outside_text_was_read
from agent_forge.tools.sandbox_permission import is_session_grantable, network_category

if TYPE_CHECKING:
    from collections.abc import Awaitable, Callable

    from agent_forge.agent.session import DevSession

#: Session metadata that holds the level and the answers. Named after its first writer.
_SESSION_KEY = "acp"

#: Categories a level can allow by rule, for a gate with nobody to ask.
_RULE_CATEGORIES = WORKSPACE_REVERSIBLE_CATEGORIES | {
    network_category(mode) for mode in ("registries", "allowlist", "open", "off")
}


@dataclass(frozen=True)
class AccessAnswer:
    """What the person said to one request."""

    approved: bool
    #: Also allow later requests of this kind in the session.
    remember: bool = False
    #: Also allow later commands that match this glob.
    pattern: str = ""


@dataclass
class AccessState:
    """The level and the "always allow" answers of one session."""

    level: str
    categories: set[str] = field(default_factory=set)
    patterns: list[str] = field(default_factory=list)

    @property
    def approval_mode(self) -> str:
        """The approval mode behind the level."""
        return LEVEL_APPROVAL_MODE[self.level]


def load_access(dev: DevSession) -> AccessState | None:
    """The access picked for *dev* in any interface, or ``None`` when none was."""
    raw = dev.metadata.get(_SESSION_KEY)
    if not isinstance(raw, dict):
        return None
    try:
        level = normalize_level(raw.get("permission_level"))
    except ValueError:
        return None
    return AccessState(
        level,
        {str(item) for item in raw.get("allowed_categories") or [] if str(item)},
        [str(item) for item in raw.get("allowed_command_patterns") or [] if str(item).strip()],
    )


def save_access(dev: DevSession, state: AccessState) -> None:
    """Keep *state* on *dev* (the caller saves the session)."""
    raw = dev.metadata.get(_SESSION_KEY)
    dev.metadata[_SESSION_KEY] = {
        **(raw if isinstance(raw, dict) else {}),
        "permission_level": state.level,
        "allowed_categories": sorted(state.categories),
        "allowed_command_patterns": list(state.patterns),
    }
    dev.approval_mode = state.approval_mode


def shell_command(request: ApprovalRequest) -> str:
    """The shell command *request* wants to run, or ``""``."""
    if request.tool_name not in ("run_shell", "shell_start"):
        return ""
    command = request.arguments.get("command")
    return command if isinstance(command, str) else ""


def can_remember(category: str) -> bool:
    """Whether the person may allow *category* for the rest of the session."""
    return is_session_grantable(category) and category != REVIEW_STEP_CATEGORY


def _already_allowed(request: ApprovalRequest, categories: set[str], patterns: list[str]) -> bool:
    # No earlier answer covers a command nobody can read.
    if UNREADABLE_COMMAND_CATEGORY in request.categories:
        return False
    if request.categories <= categories:
        return True
    command = shell_command(request)
    return bool(command) and any(command_matches_pattern(command, item) for item in patterns)


def _asking_first(
    always_ask: Callable[[str], bool] | None,
    ask: Callable[[ApprovalRequest], Awaitable[AccessAnswer]],
    confirm: Callable[[ApprovalRequest], Awaitable[bool]],
) -> Callable[[ApprovalRequest], Awaitable[bool]]:
    """Return *confirm*, with the kinds *always_ask* names put to the person each time."""
    if always_ask is None:
        return confirm

    async def _confirm(request: ApprovalRequest) -> bool:
        if any(map(always_ask, request.categories)):
            return (await ask(request)).approved
        return await confirm(request)

    return _confirm


def access_gate(
    ask: Callable[[ApprovalRequest], Awaitable[AccessAnswer]] | None,
    *,
    level: Callable[[], str],
    work_dir: str,
    reversible: bool,
    categories: set[str],
    patterns: list[str],
    mode: str = "",
    read_only: bool = False,
    always_ask: Callable[[str], bool] | None = None,
    on_grant: Callable[[ApprovalRequest, AutoGrant], None] | None = None,
    on_remember: Callable[[], None] | None = None,
) -> ApprovalGate:
    """Build the gate for one turn.

    Args:
        ask: Puts a request to the person. ``None`` when nobody can answer:
            then only the level's rules and the remembered kinds allow a call.
        level: The access level, read at each request because it can change mid-turn.
        work_dir: The folder the session works in.
        reversible: Whether checkpoints can undo a change in *work_dir*.
        categories: Kinds the person always allows; new answers are added to it.
        patterns: Command globs the person allows; new answers are added to it.
        mode: Approval mode, when it is not the level's own.
        read_only: Refuse every tool not marked read-only.
        always_ask: Kinds that are put to the person every time: no rule, no
            remembered answer and no ``auto`` mode allows them.
        on_grant: Told what a rule allowed without asking.
        on_remember: Called when *categories* or *patterns* grew.
    """
    start = level()
    mode = mode or LEVEL_APPROVAL_MODE[start]
    review = start == "review"
    if ask is None:
        by_rule = {
            category
            for category in _RULE_CATEGORIES
            if decide_by_level(start, category, work_dir, reversible=reversible)
        }
        return ApprovalGate(
            mode=mode,
            review_every_step=review,
            read_only=read_only,
            allowed_categories=frozenset(by_rule | categories),
        )

    async def _confirm(request: ApprovalRequest) -> bool:
        # A call that does several things runs only when the level allows each.
        grants = [
            decide_by_level(level(), category, work_dir, reversible=reversible)
            for category in (request.category, *request.also_categories)
        ]
        if grants[0] is not None and all(grants):
            if on_grant is not None:
                on_grant(request, grants[0])
            note_allowed_without_asking()
            return True
        if _already_allowed(request, categories, patterns):
            note_allowed_without_asking()
            return True
        answer = await ask(request)
        if not answer.approved:
            return False
        remember = answer.remember and can_remember(request.category)
        if remember:
            categories.add(request.category)
        new_pattern = answer.pattern if answer.pattern not in patterns else ""
        if new_pattern:
            patterns.append(new_pattern)
        if (remember or new_pattern) and on_remember is not None:
            on_remember()
        return True

    return ApprovalGate(
        mode=mode,
        callback=_asking_first(always_ask, ask, _after_outside_text(ask, _confirm)),
        review_every_step=review,
        read_only=read_only,
        always_ask=always_ask,
    )


def _after_outside_text(
    ask: Callable[[ApprovalRequest], Awaitable[AccessAnswer]],
    confirm: Callable[[ApprovalRequest], Awaitable[bool]],
) -> Callable[[ApprovalRequest], Awaitable[bool]]:
    """Once outside text was read, no level and no earlier answer sends data out."""

    async def _judge(request: ApprovalRequest) -> bool:
        if outside_text_was_read() and any(map(asks_after_outside_text, request.categories)):
            return (await ask(request)).approved
        return await confirm(request)

    return _judge
