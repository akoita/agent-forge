"""Swarm runtime state, limits and helpers shared by the swarm service and its mixins."""

from __future__ import annotations

import logging
from dataclasses import dataclass
from datetime import UTC, datetime
from typing import TYPE_CHECKING, Any

from agent_forge.orchestration.super_agent import TicketKind, TicketState
from agent_forge.orchestration.super_swarm import (
    SWARM_SELECT_MODES,
    SplitPlanError,
    Swarm,
    SwarmCaps,
    SwarmMember,
    split_order,
)
from agent_forge.super_agent.super_threads import ThreadError, ThreadService

if TYPE_CHECKING:
    import asyncio
    from collections.abc import Awaitable, Callable
    from pathlib import Path

    from agent_forge.config import ForgeConfig
    from agent_forge.orchestration.decisions import DecisionPolicy
    from agent_forge.orchestration.events import EventBus
    from agent_forge.orchestration.super_agent import Ticket, TicketLedger
    from agent_forge.orchestration.worktree import WorktreeManager

_logger = logging.getLogger(__name__)


_STALE_DETAIL = "Stopped when Agent Forge closed."
_FINAL_TICKET_STATES = frozenset(
    {TicketState.INTEGRATED, TicketState.FAILED, TicketState.CANCELLED}
)
"""Member states a stopped swarm leaves alone; any other member is cancelled."""
_ENDED_TICKET_STATES = frozenset(
    {
        TicketState.READY_FOR_REVIEW,
        TicketState.CONFLICT,
        TicketState.INTEGRATED,
        TicketState.FAILED,
        TicketState.CANCELLED,
        TicketState.BLOCKED_ON_HUMAN,
    }
)
_READ_ONLY_ROLES = frozenset({"review", "refute"})
_PICK_ONE_PATTERNS = frozenset({"best_of_n"})
_REPORT_PATTERNS = frozenset({"review", "hypothesis"})
"""Patterns that end with a report, which can become one fix thread."""
"""Patterns whose fan-in picks one ready member and integrates only that one."""
_NOTE_CHARS = 600
_SPLIT_RESTARTS = 1
"""Times a split part is restarted on the swarm branch after a merge conflict."""
_MAX_CHECK_PATCH = 20_000_000
_ESTIMATE_OUTPUT_SHARE = 0.1
"""Share of a worker's tokens assumed to be output when estimating cost."""


class SwarmError(ThreadError):
    """A swarm action the current state or configuration does not allow."""


@dataclass
class _SwarmRuntime:
    """In-memory live state of one running swarm."""

    started: float
    task: asyncio.Task[None] | None = None


def _now() -> str:
    return datetime.now(UTC).isoformat()


def _with_role(pattern: str, member: SwarmMember) -> SwarmMember:
    """Set the role a read-only pattern's members play, with its defaults."""
    if pattern == "review":
        lens = member.lens.strip() or "correctness"
        return member.model_copy(update={"role": "review", "lens": lens})
    if pattern == "hypothesis":
        hypothesis = member.hypothesis.strip() or member.title
        return member.model_copy(update={"role": "investigate", "hypothesis": hypothesis})
    return member


def _member_kind(role: str) -> str:
    """The ticket kind a member runs as: read-only, investigator, or a normal thread."""
    if role in _READ_ONLY_ROLES:
        return TicketKind.REVIEW.value
    if role == "investigate":
        return TicketKind.INVESTIGATE.value
    return TicketKind.IMPLEMENT.value


def _check_pattern_plan(pattern: str, planned: list[SwarmMember], caps: SwarmCaps) -> None:
    """Refuse members or caps the pattern cannot run."""
    if pattern == "split":
        if caps.stop_after_ready is not None:
            raise SwarmError(
                "A split swarm needs every part; drop stop_after_ready.", status_code=400
            )
        try:
            split_order(planned)
        except SplitPlanError as exc:
            raise SwarmError(str(exc), status_code=400) from exc
    elif any(m.depends_on for m in planned):
        raise SwarmError("Only split members can depend on other members.", status_code=400)
    if pattern != "split" and any(m.check_command.strip() for m in planned):
        raise SwarmError("Only split members can have their own check_command.", status_code=400)
    if caps.stop_after_ready is not None and caps.stop_after_ready > len(planned):
        raise SwarmError("stop_after_ready is larger than the number of members.", status_code=400)


def _check_select(select: str, pattern: str, min_confidence: float | None) -> None:
    """Refuse a select mode the pattern cannot use, or a confidence out of range."""
    if select not in SWARM_SELECT_MODES:
        raise SwarmError(
            f"Unknown select mode {select!r}. Use one of: {', '.join(SWARM_SELECT_MODES)}.",
            status_code=400,
        )
    if select != "judge_then_user" and pattern not in _PICK_ONE_PATTERNS:
        raise SwarmError(
            f"select = {select} only applies to patterns that pick one member, not {pattern}.",
            status_code=400,
        )
    if min_confidence is not None and not 0.5 <= min_confidence <= 1.0:
        raise SwarmError("min_confidence must be between 0.5 and 1.", status_code=400)


def _no_ready_detail(swarm: Swarm, tickets: list[Ticket]) -> str:
    """Say that no member is ready, with each member's own outcome."""
    by_id = {t.ticket_id: t for t in tickets}
    lines = ["No member finished with a ready change."]
    for member in swarm.members:
        ticket = by_id.get(member.ticket_id)
        if ticket is None:
            continue
        why = " ".join((ticket.blocked_reason or ticket.verification_summary or "").split())
        why = why if len(why) <= 200 else why[:199] + "…"
        lines.append(f"{member.title}: {ticket.state.value}" + (f" ({why})" if why else ""))
    return "\n".join(lines)


def _count(members: list[dict[str, Any]]) -> dict[str, int]:
    out: dict[str, int] = {}
    for member in members:
        out[member["status"]] = out.get(member["status"], 0) + 1
    return out


class _SwarmServiceState:
    """State the swarm service's mixins share (see ``SwarmService.__init__``)."""

    _threads: ThreadService
    _config_loader: Callable[[], ForgeConfig]
    _event_bus: EventBus | None
    _poll: float
    _clock: Callable[[], float]
    _runtime: dict[str, _SwarmRuntime]
    _lock: asyncio.Lock
    _publishing: set[asyncio.Task[None]]
    _judge_policy: Callable[[ForgeConfig], DecisionPolicy | None]
    _judging: dict[str, asyncio.Task[None]]
    _goal_check: Callable[[Path, str, str], Awaitable[dict[str, Any]]]

    if TYPE_CHECKING:

        def _config(self) -> ForgeConfig: ...

        def _load(self, root: Path) -> TicketLedger: ...

        def _get(self, ledger: TicketLedger, swarm_id: str) -> Swarm: ...

        def _member_tickets(self, ledger: TicketLedger, swarm: Swarm) -> list[Ticket]: ...

        def _summary(self, ledger: TicketLedger, swarm: Swarm) -> dict[str, Any]: ...

        def detail(self, root: Path, swarm_id: str) -> dict[str, Any]: ...

        async def start_fix_thread(self, root: Path, swarm_id: str) -> dict[str, Any]: ...

        async def _cleanup(self, root: Path, ledger: TicketLedger, swarm: Swarm) -> None: ...

        def _worktrees(self, root: Path) -> WorktreeManager: ...

        def _changed(self, swarm: Swarm) -> None: ...
