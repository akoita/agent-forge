"""Swarm records: groups of Super-Agent tickets that work on one goal together.

A swarm is a set of member tickets with one goal, one pattern, shared caps,
and one state (RFC-007, ADR-035). Each member is an ordinary ticket that runs
as an isolated worker thread. This module holds the durable data model and its
state machine; the runtime that starts and follows members lives with the
thread service.
"""

from __future__ import annotations

import uuid
from datetime import UTC, datetime
from enum import StrEnum
from typing import Any, Literal

from pydantic import BaseModel, ConfigDict, Field

SWARM_PATTERNS: tuple[str, ...] = ("best_of_n", "split", "review", "hypothesis")
"""Pattern names a swarm plan may name. Each pattern's fan-in ships separately."""

SWARM_SELECT_MODES: tuple[str, ...] = ("judge_then_user", "user", "auto")
"""How a pick-one swarm chooses its member: the judge recommends and the user
chooses (default), the user chooses without a judge, or the judge chooses alone
when confident enough (opt-in)."""

SWARM_HARD_MAX_MEMBERS = 16
"""Upper bound on members for any swarm, whatever the configuration says."""


class SwarmState(StrEnum):
    """Lifecycle state of a swarm."""

    AWAITING_APPROVAL = "awaiting_approval"
    RUNNING = "running"
    SELECTING = "selecting"
    READY = "ready"
    INTEGRATED = "integrated"
    CANCELLED = "cancelled"
    FAILED = "failed"


VALID_SWARM_TRANSITIONS: dict[SwarmState, frozenset[SwarmState]] = {
    SwarmState.AWAITING_APPROVAL: frozenset({SwarmState.RUNNING, SwarmState.CANCELLED}),
    SwarmState.RUNNING: frozenset({SwarmState.SELECTING, SwarmState.CANCELLED, SwarmState.FAILED}),
    SwarmState.SELECTING: frozenset({SwarmState.READY, SwarmState.CANCELLED, SwarmState.FAILED}),
    SwarmState.READY: frozenset({SwarmState.INTEGRATED, SwarmState.CANCELLED}),
    SwarmState.INTEGRATED: frozenset(),
    SwarmState.CANCELLED: frozenset(),
    SwarmState.FAILED: frozenset(),
}

TERMINAL_SWARM_STATES = frozenset({SwarmState.INTEGRATED, SwarmState.CANCELLED, SwarmState.FAILED})
ACTIVE_SWARM_STATES = frozenset({SwarmState.RUNNING, SwarmState.SELECTING})


class InvalidSwarmTransitionError(ValueError):
    """Raised for a swarm state change the state machine does not allow."""


class SwarmCaps(BaseModel):
    """Hard limits shared by every member of one swarm.

    Reaching any of them stops the swarm: running members are cancelled and no
    new member starts.
    """

    model_config = ConfigDict(extra="forbid")

    members: int = Field(default=3, ge=1, le=SWARM_HARD_MAX_MEMBERS)
    max_cost_usd: float = Field(default=1.0, gt=0.0)
    max_minutes: float = Field(default=30.0, gt=0.0)
    max_tokens: int | None = Field(default=None, ge=1_000)
    stop_after_ready: int | None = Field(default=None, ge=1)
    """Cancel the remaining members once this many are ready. ``None`` waits for all."""


class SwarmMember(BaseModel):
    """One planned member of a swarm, and the ticket that runs it once started."""

    model_config = ConfigDict(extra="forbid")

    title: str = Field(min_length=1)
    instructions: str = Field(min_length=1)
    role: str = "attempt"
    provider: str | None = None
    model: str | None = None
    scope_globs: list[str] = Field(default_factory=list)
    ticket_id: str = ""


class SwarmUsage(BaseModel):
    """Tokens, dollars, and time the swarm's members used."""

    model_config = ConfigDict(extra="forbid")

    tokens: int = 0
    cost_usd: float = 0.0
    elapsed_seconds: float = 0.0


class Swarm(BaseModel):
    """A group of member tickets with one goal, one pattern, and shared caps."""

    model_config = ConfigDict(extra="forbid")

    swarm_id: str = Field(default_factory=lambda: f"swm-{uuid.uuid4().hex[:10]}")
    title: str = Field(min_length=1)
    goal: str = Field(min_length=1)
    pattern: str = Field(min_length=1)
    state: SwarmState = SwarmState.AWAITING_APPROVAL
    caps: SwarmCaps = Field(default_factory=SwarmCaps)
    members: list[SwarmMember] = Field(default_factory=list)
    usage: SwarmUsage = Field(default_factory=SwarmUsage)
    detail: str = ""
    select: Literal["judge_then_user", "user", "auto"] = "judge_then_user"
    min_confidence: float | None = Field(default=None, ge=0.5, le=1.0)
    """Least judge confidence for ``select = "auto"``; ``None`` uses the configured one."""
    judgment: dict[str, Any] = Field(default_factory=dict)
    """The judge's selection record: comparisons, votes, recommendation, confidence."""
    selection: dict[str, Any] = Field(default_factory=dict)
    created_at: str = Field(default_factory=lambda: datetime.now(UTC).isoformat())
    updated_at: str = Field(default_factory=lambda: datetime.now(UTC).isoformat())
    started_at: str = ""
    finished_at: str = ""
    metadata: dict[str, Any] = Field(default_factory=dict)

    @property
    def member_ticket_ids(self) -> list[str]:
        """Ticket ids of the members that were started, in member order."""
        return [m.ticket_id for m in self.members if m.ticket_id]


def check_swarm_transition(current: SwarmState, next_state: SwarmState, swarm_id: str) -> None:
    """Raise :class:`InvalidSwarmTransitionError` unless *current* may move to *next_state*."""
    if next_state not in VALID_SWARM_TRANSITIONS[current]:
        msg = f"Illegal swarm transition for {swarm_id}: {current} -> {next_state}"
        raise InvalidSwarmTransitionError(msg)


__all__ = [
    "ACTIVE_SWARM_STATES",
    "SWARM_HARD_MAX_MEMBERS",
    "SWARM_PATTERNS",
    "SWARM_SELECT_MODES",
    "TERMINAL_SWARM_STATES",
    "VALID_SWARM_TRANSITIONS",
    "InvalidSwarmTransitionError",
    "Swarm",
    "SwarmCaps",
    "SwarmMember",
    "SwarmState",
    "SwarmUsage",
    "check_swarm_transition",
]
