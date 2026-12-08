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
    SwarmState.RUNNING: frozenset(
        {SwarmState.SELECTING, SwarmState.READY, SwarmState.CANCELLED, SwarmState.FAILED}
    ),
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
    lens: str = ""
    """``review`` only: what this reviewer looks for, such as correctness or tests."""
    hypothesis: str = ""
    """``hypothesis`` only: the explanation this investigator tests."""
    provider: str | None = None
    model: str | None = None
    scope_globs: list[str] = Field(default_factory=list)
    depends_on: list[str] = Field(default_factory=list)
    """Titles of members whose change this one builds on (``split`` only)."""
    check_command: str = ""
    """``split`` only: the command that checks this part alone, such as its own test
    file. Empty skips the part's own check; the whole-goal check still gates the swarm."""
    ticket_id: str = ""
    restarts: int = 0
    """Times this member was restarted on the swarm branch after a merge conflict."""
    merged_revision: str = ""
    """Swarm-branch commit that merged this member (``split`` only)."""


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
    branch: str = ""
    """The swarm branch that collects every member's change (``split`` only)."""
    check: dict[str, Any] = Field(default_factory=dict)
    """The whole-goal check on the swarm branch (``split`` only)."""
    refute: bool = True
    """``review`` only: send each claim to a refuter and report only those that hold."""
    report: dict[str, Any] = Field(default_factory=dict)
    """The result of a read-only swarm (``review``, ``hypothesis``): claims and verdicts."""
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


class SplitPlanError(ValueError):
    """A ``split`` plan whose parts are not disjoint, or that is really sequential."""


def _split_deps(members: list[SwarmMember]) -> list[set[int]]:
    """Each member's dependencies as member indices, checking names and scopes."""
    titles = [m.title for m in members]
    if len(set(titles)) != len(titles):
        raise SplitPlanError("Each split member needs a different title.")
    index = {t: i for i, t in enumerate(titles)}
    deps: list[set[int]] = []
    for i, member in enumerate(members):
        if not member.scope_globs:
            raise SplitPlanError(f"{member.title} has no scope; list the files it may change.")
        unknown = [d for d in member.depends_on if d not in index]
        if unknown:
            raise SplitPlanError(f"{member.title} depends on an unknown member {unknown[0]!r}.")
        found = {index[d] for d in member.depends_on}
        if i in found:
            raise SplitPlanError(f"{member.title} depends on itself.")
        deps.append(found)
    return deps


def _topological(titles: list[str], deps: list[set[int]]) -> tuple[list[int], bool]:
    """Dependency order, and whether it is a single chain (one member free at a time)."""
    order: list[int] = []
    waiting = {i: set(d) for i, d in enumerate(deps)}
    single_chain = len(titles) > 1
    while waiting:
        free = sorted(i for i, d in waiting.items() if not d)
        if not free:
            names = ", ".join(titles[i] for i in sorted(waiting))
            raise SplitPlanError(f"These members depend on each other in a cycle: {names}.")
        single_chain = single_chain and len(free) == 1
        for i in free:
            order.append(i)
            del waiting[i]
        for d in waiting.values():
            d.difference_update(free)
    return order, single_chain


def _reaches(deps: list[set[int]], a: int, b: int) -> bool:
    seen: set[int] = set()
    stack = [a]
    while stack:
        node = stack.pop()
        if node == b:
            return True
        if node not in seen:
            seen.add(node)
            stack.extend(deps[node])
    return False


def split_order(members: list[SwarmMember]) -> list[int]:
    """Check a ``split`` plan and return its member indices in dependency order.

    Every member needs scope globs. Two members whose scopes can touch the
    same files must be ordered by a dependency, directly or through others.
    A plan whose dependency order is a single chain (each part builds on the
    previous one) is sequential: it should run as one thread.

    Raises:
        SplitPlanError: The plan breaks one of these rules.
    """
    # Imported here: super_agent imports this module.
    from agent_forge.orchestration.super_agent import scopes_overlap

    titles = [m.title for m in members]
    deps = _split_deps(members)
    order, single_chain = _topological(titles, deps)
    if single_chain:
        raise SplitPlanError(
            "Every part depends on the previous one, so nothing runs in parallel. "
            "Run this goal as one thread instead."
        )
    for a in range(len(members)):
        for b in range(a + 1, len(members)):
            if not scopes_overlap(members[a].scope_globs, members[b].scope_globs):
                continue
            if _reaches(deps, a, b) or _reaches(deps, b, a):
                continue
            raise SplitPlanError(
                f"{titles[a]} and {titles[b]} can change the same files. Give them "
                "disjoint scopes, or make one depend on the other."
            )
    return order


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
    "SplitPlanError",
    "Swarm",
    "SwarmCaps",
    "SwarmMember",
    "SwarmState",
    "SwarmUsage",
    "check_swarm_transition",
    "split_order",
]
