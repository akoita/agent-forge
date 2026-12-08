"""Super-Agent swarms: several worker threads on one goal, run and capped as a unit.

A swarm groups member threads under one goal and one pattern (RFC-007,
ADR-035). This module is the runtime: it validates a swarm, starts its members
once the user approves, follows them, enforces the shared caps, and cancels and
cleans up the group. Each pattern's fan-in (picking a winner, merging parts)
builds on the ``selecting`` state this runtime ends in.

Members are ordinary threads from :class:`ThreadService`, so each one keeps its
own worktree, sandbox, and check. Members never message each other.
"""

from __future__ import annotations

import asyncio
import contextlib
import logging
import time
from dataclasses import dataclass
from datetime import UTC, datetime
from typing import TYPE_CHECKING, Any, Literal

from pydantic import ValidationError

from agent_forge.acp.super_threads import ThreadError, ThreadService
from agent_forge.acp.swarm_hypothesis import (
    hypothesis_detail,
    hypothesis_fix_instructions,
    investigator_instructions,
    parse_hypothesis_verdict,
)
from agent_forge.acp.swarm_judge import JudgeCandidate, build_judge_policy, run_tournament
from agent_forge.acp.swarm_review import (
    dedupe_claims,
    fix_instructions,
    parse_claims,
    parse_verdict,
    refuter_instructions,
    reviewer_instructions,
)
from agent_forge.config import load_config
from agent_forge.observability.cost import lookup_model_pricing
from agent_forge.orchestration.events import Event, EventType
from agent_forge.orchestration.super_agent import TicketKind, TicketState
from agent_forge.orchestration.super_agent_dispatcher import CHECK_COMMAND_KEY
from agent_forge.orchestration.super_swarm import (
    SWARM_PATTERNS,
    SWARM_SELECT_MODES,
    TERMINAL_SWARM_STATES,
    InvalidSwarmTransitionError,
    SplitPlanError,
    Swarm,
    SwarmCaps,
    SwarmMember,
    SwarmState,
    SwarmUsage,
    split_order,
)
from agent_forge.orchestration.worktree import WorktreeError, WorktreeManager

if TYPE_CHECKING:
    from collections.abc import Awaitable, Callable
    from pathlib import Path

    from agent_forge.config import ForgeConfig
    from agent_forge.orchestration.decisions import DecisionPolicy
    from agent_forge.orchestration.events import EventBus
    from agent_forge.orchestration.super_agent import Ticket, TicketLedger

_logger = logging.getLogger(__name__)

_STALE_DETAIL = "Stopped when Studio closed."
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


class SwarmService:
    """Create, approve, follow, cap, and cancel Super-Agent swarms.

    Args:
        threads: The thread service that runs each member.
        config_loader: Loads :class:`ForgeConfig` for the swarm limits.
        event_bus: Receives a ``super.swarm.updated`` event on every state change.
        poll_seconds: How often a running swarm checks its members and caps.
        clock: Monotonic clock, replaceable in tests.
        judge_policy: Builds the judge's decision policy from the configuration.
            Returns ``None`` when no model can judge; the user then chooses alone.
        goal_check: Checks a split swarm's whole change: ``(root, base, patch)`` to
            ``{"status": "passed" | "failed" | "unchecked", "summary", ...}``.
            Defaults to the folder's check command in a sandbox.
    """

    def __init__(
        self,
        threads: ThreadService,
        *,
        config_loader: Callable[[], ForgeConfig] | None = None,
        event_bus: EventBus | None = None,
        poll_seconds: float = 1.0,
        clock: Callable[[], float] = time.monotonic,
        judge_policy: Callable[[ForgeConfig], DecisionPolicy | None] | None = None,
        goal_check: Callable[[Path, str, str], Awaitable[dict[str, Any]]] | None = None,
    ) -> None:
        self._threads = threads
        self._config_loader = config_loader or load_config
        self._event_bus = event_bus
        self._poll = max(0.01, poll_seconds)
        self._clock = clock
        self._runtime: dict[str, _SwarmRuntime] = {}
        self._lock = asyncio.Lock()
        self._publishing: set[asyncio.Task[None]] = set()
        self._judge_policy = judge_policy or build_judge_policy
        self._judging: dict[str, asyncio.Task[None]] = {}
        self._goal_check = goal_check or self._default_goal_check

    # -- configuration -------------------------------------------------

    def _config(self) -> ForgeConfig:
        return self._config_loader()

    def defaults(self) -> dict[str, Any]:
        """Return the configured swarm limits and defaults."""
        sa = self._config().super_agent
        return {
            "enabled": sa.swarms_enabled,
            "members": sa.swarm_default_members,
            "max_members": sa.swarm_max_members,
            "max_cost_usd": sa.swarm_default_max_cost_usd,
            "max_minutes": sa.swarm_default_max_minutes,
            "patterns": list(SWARM_PATTERNS),
            "select_modes": list(SWARM_SELECT_MODES),
            "auto_min_confidence": sa.swarm_auto_min_confidence,
        }

    def estimate(
        self, members: list[dict[str, Any]], *, default_model: str | None = None
    ) -> dict[str, Any]:
        """Estimate the most a swarm plan can spend before it runs.

        Each member may use up to ``super_agent.default_ticket_max_tokens``. The
        estimate prices those tokens at the member's model rate, assuming
        :data:`_ESTIMATE_OUTPUT_SHARE` of them are output. A member whose model
        has no known price makes the cost unknown (``cost_usd`` is ``None``).

        Returns:
            ``tokens``, ``cost_usd`` and ``per_member_tokens``.
        """
        sa = self._config().super_agent
        per_member = sa.default_ticket_max_tokens
        total_cost: float | None = 0.0
        for member in members:
            model = str(member.get("model") or default_model or "")
            pricing = lookup_model_pricing(model) if model else None
            if pricing is None or total_cost is None:
                total_cost = None
                continue
            out_tokens = per_member * _ESTIMATE_OUTPUT_SHARE
            total_cost += (per_member - out_tokens) * pricing["input_cost_per_token"]
            total_cost += out_tokens * pricing["output_cost_per_token"]
        return {
            "tokens": per_member * len(members),
            "per_member_tokens": per_member,
            "cost_usd": round(total_cost, 4) if total_cost is not None else None,
        }

    # -- reading ---------------------------------------------------------

    def _load(self, root: Path) -> TicketLedger:
        return self._threads.ledger(root)

    def _get(self, ledger: TicketLedger, swarm_id: str) -> Swarm:
        try:
            return ledger.get_swarm(swarm_id.strip())
        except KeyError as exc:
            raise SwarmError(f"No swarm with id {swarm_id}.", status_code=404) from exc

    def _member_tickets(self, ledger: TicketLedger, swarm: Swarm) -> list[Ticket]:
        tickets = []
        for tid in swarm.member_ticket_ids:
            with contextlib.suppress(KeyError):
                tickets.append(ledger.get_ticket(tid))
        return tickets

    def _live_usage(self, swarm: Swarm) -> SwarmUsage:
        if swarm.swarm_id not in self._runtime:
            return swarm.usage
        tokens = 0
        cost = 0.0
        for tid in swarm.member_ticket_ids:
            t, c = self._threads.usage(tid)
            tokens += t
            cost += c
        elapsed = self._clock() - self._runtime[swarm.swarm_id].started
        return SwarmUsage(tokens=tokens, cost_usd=round(cost, 6), elapsed_seconds=round(elapsed, 1))

    def _summary(self, ledger: TicketLedger, swarm: Swarm) -> dict[str, Any]:
        members = []
        tickets = {t.ticket_id: t for t in self._member_tickets(ledger, swarm)}
        for member in swarm.members:
            ticket = tickets.get(member.ticket_id)
            thread = self._threads.summary(ticket) if ticket is not None else None
            members.append(
                {
                    "title": member.title,
                    "role": member.role,
                    "provider": member.provider or "",
                    "model": member.model or "",
                    "thread_id": member.ticket_id,
                    "status": thread["status"] if thread else "planned",
                    "detail": thread["detail"] if thread else "",
                    "tokens": thread["tokens"] if thread else 0,
                    "cost_usd": thread["cost_usd"] if thread else 0.0,
                    "depends_on": list(member.depends_on),
                    "check_command": member.check_command,
                    "lens": member.lens,
                    "hypothesis": member.hypothesis,
                    "merged": bool(member.merged_revision),
                    "restarts": member.restarts,
                }
            )
        usage = self._live_usage(swarm)
        return {
            "id": swarm.swarm_id,
            "title": swarm.title,
            "goal": swarm.goal,
            "pattern": swarm.pattern,
            "state": swarm.state.value,
            "detail": swarm.detail,
            "caps": swarm.caps.model_dump(mode="json"),
            "usage": usage.model_dump(mode="json"),
            "members": members,
            "counts": _count(members),
            "selection": dict(swarm.selection),
            "select": swarm.select,
            "branch": swarm.branch,
            "check": dict(swarm.check),
            "refute": swarm.refute,
            "report": dict(swarm.report),
            "judgment": dict(swarm.judgment),
            "judging": self._is_judging(swarm.swarm_id),
            "created_at": swarm.created_at,
            "started_at": swarm.started_at,
            "finished_at": swarm.finished_at,
            "live": swarm.swarm_id in self._runtime,
        }

    def list_swarms(self, root: Path) -> list[dict[str, Any]]:
        """Return every swarm of *root*, newest first.

        A swarm that was running when the server stopped is marked failed.
        """
        ledger = self._load(root)
        self._recover_stale(ledger)
        swarms = sorted(ledger.list_swarms(), key=lambda s: s.created_at, reverse=True)
        return [self._summary(ledger, s) for s in swarms]

    def detail(self, root: Path, swarm_id: str) -> dict[str, Any]:
        """Return one swarm with its members."""
        ledger = self._load(root)
        self._recover_stale(ledger)
        return self._summary(ledger, self._get(ledger, swarm_id))

    def _recover_stale(self, ledger: TicketLedger) -> None:
        for swarm in ledger.list_swarms():
            if swarm.state == SwarmState.RUNNING and swarm.swarm_id not in self._runtime:
                with contextlib.suppress(InvalidSwarmTransitionError):
                    ledger.update_swarm(
                        swarm.swarm_id,
                        state=SwarmState.FAILED,
                        detail=_STALE_DETAIL,
                        finished_at=_now(),
                    )

    # -- creating --------------------------------------------------------

    def create(
        self,
        root: Path,
        *,
        title: str,
        goal: str,
        pattern: str,
        members: list[dict[str, Any]],
        caps: dict[str, Any] | None = None,
        select: str = "judge_then_user",
        min_confidence: float | None = None,
        refute: bool = True,
    ) -> dict[str, Any]:
        """Validate a swarm plan and store it, waiting for the user's approval.

        Limits are checked, never trimmed: a plan over a limit is refused.
        ``select = "auto"`` lets the judge choose a best-of-N member alone when
        its confidence reaches *min_confidence* (default
        ``super_agent.swarm_auto_min_confidence``); merging still needs the user.

        Raises:
            SwarmError: Swarms are off, or the plan is invalid or over a limit.
        """
        cfg = self._config()
        sa = cfg.super_agent
        if not sa.swarms_enabled:
            raise SwarmError(
                "Swarms are off. Set super_agent.swarms_enabled = true to use them.",
                status_code=403,
            )
        clean_title = " ".join(title.split())[:120]
        clean_goal = goal.strip()
        if not clean_title or not clean_goal:
            raise SwarmError("A swarm needs a title and a goal.", status_code=400)
        if pattern not in SWARM_PATTERNS:
            raise SwarmError(
                f"Unknown pattern {pattern!r}. Use one of: {', '.join(SWARM_PATTERNS)}.",
                status_code=400,
            )
        _check_select(select, pattern, min_confidence)
        if not members:
            raise SwarmError("A swarm needs at least one member.", status_code=400)
        if len(members) > sa.swarm_max_members:
            raise SwarmError(
                f"This swarm has {len(members)} members; the limit is {sa.swarm_max_members}.",
                status_code=400,
            )
        try:
            planned = [SwarmMember.model_validate(m) for m in members]
            cap_values = {
                "members": len(planned),
                "max_cost_usd": sa.swarm_default_max_cost_usd,
                "max_minutes": sa.swarm_default_max_minutes,
                **(caps or {}),
            }
            swarm_caps = SwarmCaps.model_validate(cap_values)
        except ValidationError as exc:
            raise SwarmError(
                f"Invalid swarm plan: {exc.errors()[0]['msg']}", status_code=400
            ) from exc
        if swarm_caps.members != len(planned):
            raise SwarmError(
                f"caps.members is {swarm_caps.members} but the plan lists {len(planned)} members.",
                status_code=400,
            )
        if sa.max_total_cost_usd is not None and swarm_caps.max_cost_usd > sa.max_total_cost_usd:
            raise SwarmError(
                f"The cost cap ${swarm_caps.max_cost_usd:.2f} is above the configured "
                f"limit ${sa.max_total_cost_usd:.2f}.",
                status_code=400,
            )
        planned = [_with_role(pattern, m) for m in planned]
        _check_pattern_plan(pattern, planned, swarm_caps)
        swarm = Swarm(
            title=clean_title,
            goal=clean_goal,
            pattern=pattern,
            caps=swarm_caps,
            members=planned,
            select=select,  # type: ignore[arg-type]  # checked against SWARM_SELECT_MODES
            min_confidence=min_confidence,
            refute=refute,
        )
        ledger = self._load(root)
        swarm = ledger.add_swarm(swarm)
        self._changed(swarm)
        return self._summary(ledger, swarm)

    # -- running ---------------------------------------------------------

    async def approve(self, root: Path, swarm_id: str) -> dict[str, Any]:
        """Start the members of a swarm that waits for approval.

        Every member starts at once, except ``split`` members that build on
        another member: they start once that member is merged onto the swarm
        branch, from that branch.

        Raises:
            SwarmError: The swarm is not waiting for approval.
        """
        async with self._lock:
            ledger = await asyncio.to_thread(self._load, root)
            swarm = self._get(ledger, swarm_id)
            if swarm.state != SwarmState.AWAITING_APPROVAL:
                raise SwarmError(f"This swarm is {swarm.state.value}, not waiting for approval.")
            if swarm.pattern == "split":
                try:
                    manager = self._worktrees(root)
                    branch = f"{manager.branch_prefix}/{swarm.swarm_id}"
                    await manager.create_branch(branch)
                except WorktreeError as exc:
                    raise SwarmError(f"Could not create the swarm branch: {exc}") from exc
                swarm = ledger.update_swarm(swarm.swarm_id, branch=branch)
            swarm = ledger.update_swarm(swarm.swarm_id, state=SwarmState.RUNNING, started_at=_now())
            self._runtime[swarm.swarm_id] = _SwarmRuntime(started=self._clock())
            for index, member in enumerate(swarm.members):
                if member.depends_on:
                    continue
                try:
                    swarm = await self._start_member(root, ledger, swarm, index)
                except ThreadError as exc:
                    await self._stop(
                        root, swarm.swarm_id, SwarmState.FAILED, f"A member could not start: {exc}"
                    )
                    return self.detail(root, swarm.swarm_id)
            rt = self._runtime[swarm.swarm_id]
            rt.task = asyncio.create_task(self._watch(root, swarm.swarm_id))
            self._changed(swarm)
            return self._summary(ledger, swarm)

    async def _start_member(
        self,
        root: Path,
        ledger: TicketLedger,
        swarm: Swarm,
        index: int,
        *,
        start_from: str = "",
        note: str = "",
    ) -> Swarm:
        """Start member *index* as a thread and record its thread id on the swarm.

        Args:
            start_from: Commit the member's worktree starts from, instead of the
                user's branch.
            note: Added to the member's instructions, for example why it restarted.

        Raises:
            ThreadError: The thread could not start.
        """
        member = swarm.members[index]
        metadata: dict[str, Any] = {
            "swarm_id": swarm.swarm_id,
            "swarm_role": member.role,
            "swarm_member": index + 1,
        }
        if start_from:
            metadata["resume_from"] = start_from
        if swarm.pattern == "split":
            # A part checks only itself: the folder's whole check would also run other
            # parts' tests, which fail until those parts land. The whole-goal check on
            # the swarm branch is the gate.
            metadata[CHECK_COMMAND_KEY] = member.check_command.strip()
        instructions = member.instructions
        if member.role == "review":
            instructions = reviewer_instructions(swarm.goal, member.lens, member.instructions)
        elif member.role == "investigate":
            instructions = investigator_instructions(
                swarm.goal, member.hypothesis, member.instructions
            )
        if member.scope_globs and swarm.pattern == "split":
            instructions += (
                "\n\nThis is one part of a larger goal; other parts run in parallel. "
                f"Change only files matching: {', '.join(member.scope_globs)}."
            )
        if swarm.pattern == "split":
            instructions += (
                f"\n\nYour part is checked with `{member.check_command.strip()}`. Tests of "
                "other parts may fail until those parts land; leave them alone."
                if member.check_command.strip()
                else "\n\nTests of other parts may fail until those parts land; leave them "
                "alone. The whole goal is checked once every part is merged."
            )
        if note:
            instructions += f"\n\n{note}"
        thread = await self._threads.start_thread(
            root,
            title=member.title,
            instructions=instructions,
            kind=_member_kind(member.role),
            scope=list(member.scope_globs),
            provider=member.provider,
            model=member.model,
            source="swarm",
            metadata=metadata,
        )
        # The caller's ledger keeps every swarm write in one place.
        current = ledger.get_swarm(swarm.swarm_id)
        members = list(current.members)
        members[index] = members[index].model_copy(update={"ticket_id": thread["id"]})
        return ledger.update_swarm(swarm.swarm_id, members=members)

    async def _watch(self, root: Path, swarm_id: str) -> None:
        """Follow a running swarm until its members end or a cap stops it."""
        try:
            while True:
                ledger = await asyncio.to_thread(self._load, root)
                swarm = ledger.get_swarm(swarm_id)
                if swarm.state != SwarmState.RUNNING:
                    return
                if await self._step(root, ledger, swarm):
                    return
                await asyncio.sleep(self._poll)
        except asyncio.CancelledError:
            raise
        except Exception as exc:  # noqa: BLE001 — a broken watcher must not leave members running
            _logger.warning("Swarm %s watcher failed: %s", swarm_id, exc)
            with contextlib.suppress(Exception):
                await self._stop(root, swarm_id, SwarmState.FAILED, f"Swarm runtime error: {exc}")
        finally:
            rt = self._runtime.get(swarm_id)
            if rt is not None and rt.task is asyncio.current_task():
                rt.task = None

    def _over_cap(self, swarm: Swarm) -> str:
        """Say which cap the swarm reached, or return ``""``."""
        usage = self._live_usage(swarm)
        caps = swarm.caps
        if usage.cost_usd >= caps.max_cost_usd:
            return f"Reached the cost cap of ${caps.max_cost_usd:.2f}."
        if caps.max_tokens is not None and usage.tokens >= caps.max_tokens:
            return f"Reached the token cap of {caps.max_tokens:,}."
        if usage.elapsed_seconds >= caps.max_minutes * 60:
            return f"Reached the time cap of {caps.max_minutes:g} minutes."
        return ""

    async def _step(self, root: Path, ledger: TicketLedger, swarm: Swarm) -> bool:
        """Check caps and member states once. Returns True when the swarm left ``running``."""
        over = self._over_cap(swarm)
        if over:
            await self._stop(root, swarm.swarm_id, SwarmState.FAILED, over)
            return True
        if swarm.pattern == "split":
            return await self._step_split(root, ledger, swarm)
        if swarm.pattern == "review":
            return await self._step_review(root, ledger, swarm)
        if swarm.pattern == "hypothesis":
            return await self._step_hypothesis(root, ledger, swarm)

        tickets = self._member_tickets(ledger, swarm)
        ready = [t for t in tickets if t.state == TicketState.READY_FOR_REVIEW]
        active = [
            t
            for t in tickets
            if t.state not in _ENDED_TICKET_STATES or self._threads.is_live(t.ticket_id)
        ]
        stop_at = swarm.caps.stop_after_ready
        if stop_at is not None and len(ready) >= stop_at and active:
            for ticket in active:
                with contextlib.suppress(ThreadError):
                    await self._threads.cancel_thread(root, ticket.ticket_id)
            await self._settle(
                root, swarm.swarm_id, f"{len(ready)} members ready; stopped the rest."
            )
            return True
        if not active:
            if ready:
                await self._settle(
                    root, swarm.swarm_id, f"{len(ready)} of {len(tickets)} members ready."
                )
            else:
                await self._stop(
                    root,
                    swarm.swarm_id,
                    SwarmState.FAILED,
                    _no_ready_detail(swarm, tickets),
                )
            return True
        return False

    # -- review: reviewers, then one refuter per claim -----------------------

    def _worker_text(self, root: Path, ticket_id: str) -> str:
        """The worker's final answer: kept on the ticket, else its last stored message."""
        with contextlib.suppress(KeyError):
            answer = self._load(root).get_ticket(ticket_id).metadata.get("worker_answer")
            if isinstance(answer, str) and answer.strip():
                return answer
        try:
            rows = self._threads.detail(root, ticket_id).get("conversation") or []
        except ThreadError:
            return ""
        for row in reversed(rows):
            if row.get("role") == "assistant" and row.get("text"):
                return str(row["text"])
        return ""

    async def _step_review(self, root: Path, ledger: TicketLedger, swarm: Swarm) -> bool:
        """Wait for a phase to end, then start refuters or write the report.

        Returns True when the swarm left ``running``.
        """
        tickets = {t.ticket_id: t for t in self._member_tickets(ledger, swarm)}
        for member in swarm.members:
            ticket = tickets.get(member.ticket_id)
            if ticket is None or self._threads.is_live(ticket.ticket_id):
                return False
            if ticket.state not in _ENDED_TICKET_STATES:
                return False
        if not any(m.role == "refute" for m in swarm.members):
            return await self._after_reviewers(root, ledger, swarm, tickets)
        await self._finish_review(root, ledger, swarm, tickets)
        return True

    async def _after_reviewers(
        self, root: Path, ledger: TicketLedger, swarm: Swarm, tickets: dict[str, Ticket]
    ) -> bool:
        """Collect the reviewers' claims, then start refuters or finish the report."""
        claims: list[dict[str, Any]] = []
        reviewers: list[dict[str, Any]] = []
        for member in swarm.members:
            ticket = tickets[member.ticket_id]
            row = {"title": member.title, "lens": member.lens, "thread_id": member.ticket_id}
            if ticket.state != TicketState.READY_FOR_REVIEW:
                reviewers.append({**row, "status": "failed", "claims": 0})
                continue
            found = parse_claims(
                self._worker_text(root, member.ticket_id), lens=member.lens, reviewer=member.title
            )
            status = "ok" if found is not None else "unreadable"
            reviewers.append({**row, "status": status, "claims": len(found or [])})
            claims.extend(found or [])
        if not any(r["status"] == "ok" for r in reviewers):
            await self._stop(
                root,
                swarm.swarm_id,
                SwarmState.FAILED,
                "No reviewer finished with a readable list of claims.",
            )
            return True
        claims = dedupe_claims(claims)
        limit = self._config().super_agent.swarm_review_max_claims
        for i, claim in enumerate(claims):
            claim["id"] = i + 1
            claim["verdict"] = "pending" if swarm.refute and i < limit else "unchecked"
        report: dict[str, Any] = {"reviewers": reviewers, "claims": claims}
        to_check = [c for c in claims if c["verdict"] == "pending"]
        if not to_check:
            swarm = ledger.update_swarm(swarm.swarm_id, report=report)
            await self._finish_review(root, ledger, swarm, {})
            return True
        members = list(swarm.members)
        for claim in to_check:
            members.append(
                SwarmMember(
                    title=f"Check {claim['id']}: {claim['title']}"[:120],
                    instructions=refuter_instructions(swarm.goal, claim),
                    role="refute",
                    provider=swarm.members[0].provider,
                    model=swarm.members[0].model,
                )
            )
        swarm = ledger.update_swarm(
            swarm.swarm_id,
            members=members,
            report=report,
            detail=f"{len(claims)} claims; checking {len(to_check)} of them.",
        )
        first_new = len(members) - len(to_check)
        for index in range(first_new, len(members)):
            try:
                swarm = await self._start_member(root, ledger, swarm, index)
            except ThreadError as exc:
                await self._stop(
                    root, swarm.swarm_id, SwarmState.FAILED, f"A checker could not start: {exc}"
                )
                return True
        self._changed(swarm)
        return False

    async def _finish_review(
        self, root: Path, ledger: TicketLedger, swarm: Swarm, tickets: dict[str, Ticket]
    ) -> None:
        """Apply the refuters' verdicts and end ``ready`` with the report."""
        report = dict(swarm.report)
        claims = [dict(c) for c in report.get("claims", [])]
        by_title = {m.title: m for m in swarm.members if m.role == "refute"}
        for claim in claims:
            if claim["verdict"] != "pending":
                continue
            member = by_title.get(f"Check {claim['id']}: {claim['title']}"[:120])
            ticket = tickets.get(member.ticket_id) if member else None
            if ticket is None or ticket.state != TicketState.READY_FOR_REVIEW:
                claim["verdict"], claim["reason"] = "unclear", "The checker did not finish."
                continue
            claim["verdict"], claim["reason"] = parse_verdict(
                self._worker_text(root, ticket.ticket_id)
            )
        kept = [c for c in claims if c["verdict"] != "refuted"]
        dropped = len(claims) - len(kept)
        report["claims"] = claims
        report["kept"] = len(kept)
        report["refuted"] = dropped
        detail = (
            f"{len(kept)} of {len(claims)} claims hold"
            + (f"; {dropped} refuted." if dropped else ".")
            if claims
            else "The reviewers found nothing to report."
        )
        usage = self._live_usage(swarm)
        swarm = ledger.update_swarm(
            swarm.swarm_id, state=SwarmState.READY, report=report, detail=detail, usage=usage
        )
        self._runtime.pop(swarm.swarm_id, None)
        self._changed(swarm)

    async def start_fix_thread(self, root: Path, swarm_id: str) -> dict[str, Any]:
        """Turn a finished read-only swarm's report into one fix thread.

        Raises:
            SwarmError: The swarm is not a finished review, or nothing needs fixing.
        """
        async with self._lock:
            ledger = await asyncio.to_thread(self._load, root)
            swarm = self._get(ledger, swarm_id)
            if swarm.pattern not in _REPORT_PATTERNS:
                raise SwarmError(f"A {swarm.pattern} swarm has no report to fix.", status_code=400)
            if swarm.state != SwarmState.READY:
                raise SwarmError(f"This swarm is {swarm.state.value}; its report is not ready.")
            if swarm.pattern == "review":
                kept = [c for c in swarm.report.get("claims", []) if c.get("verdict") != "refuted"]
                if not kept:
                    raise SwarmError("The review has no claims left to fix.", status_code=400)
                instructions = fix_instructions(swarm.goal, kept)
                what = f"{len(kept)} claims"
            else:
                kept = [
                    h for h in swarm.report.get("hypotheses", []) if h.get("verdict") == "supported"
                ]
                if not kept:
                    raise SwarmError(
                        "No hypothesis held up, so there is no cause to fix.", status_code=400
                    )
                instructions = hypothesis_fix_instructions(swarm.goal, kept)
                what = "the cause found" if len(kept) == 1 else f"{len(kept)} causes found"
            first = swarm.members[0]
            thread = await self._threads.start_thread(
                root,
                title=f"Fix: {swarm.title}"[:120],
                instructions=instructions,
                provider=first.provider,
                model=first.model,
                source="swarm",
                metadata={"swarm_fix_of": swarm.swarm_id},
            )
            ledger = await asyncio.to_thread(self._load, root)
            swarm = ledger.update_swarm(
                swarm.swarm_id,
                state=SwarmState.INTEGRATED,
                selection={"thread_id": thread["id"], "title": thread["title"], "by": "user"},
                detail=f"Started a fix thread for {what}.",
                finished_at=_now(),
            )
            self._changed(swarm)
            return self._summary(ledger, swarm)

    # -- hypothesis: investigators, then one fix thread ------------------------

    async def _step_hypothesis(self, root: Path, ledger: TicketLedger, swarm: Swarm) -> bool:
        """Wait for every investigator, then write the report.

        Returns True when the swarm left ``running``.
        """
        tickets = {t.ticket_id: t for t in self._member_tickets(ledger, swarm)}
        for member in swarm.members:
            ticket = tickets.get(member.ticket_id)
            if ticket is None or self._threads.is_live(ticket.ticket_id):
                return False
            if ticket.state not in _ENDED_TICKET_STATES:
                return False
        rows: list[dict[str, Any]] = []
        for member in swarm.members:
            ticket = tickets[member.ticket_id]
            row: dict[str, Any] = {
                "title": member.title,
                "hypothesis": member.hypothesis,
                "thread_id": member.ticket_id,
            }
            parsed = (
                parse_hypothesis_verdict(self._worker_text(root, member.ticket_id))
                if ticket.state == TicketState.READY_FOR_REVIEW
                else None
            )
            if parsed is None:
                status = "failed" if ticket.state != TicketState.READY_FOR_REVIEW else "unreadable"
                row.update(status=status, verdict="inconclusive", evidence="", fix="")
            else:
                row.update(status="ok", **parsed)
            rows.append(row)
        if not any(r["status"] == "ok" for r in rows):
            await self._stop(
                root,
                swarm.swarm_id,
                SwarmState.FAILED,
                "No investigator finished with a readable verdict.",
            )
            return True
        supported = sum(1 for r in rows if r["verdict"] == "supported")
        report = {"hypotheses": rows, "supported": supported}
        usage = self._live_usage(swarm)
        swarm = ledger.update_swarm(
            swarm.swarm_id,
            state=SwarmState.READY,
            report=report,
            detail=hypothesis_detail(rows),
            usage=usage,
        )
        self._runtime.pop(swarm.swarm_id, None)
        self._changed(swarm)
        return True

    # -- split: merge parts onto the swarm branch ---------------------------

    async def _step_split(self, root: Path, ledger: TicketLedger, swarm: Swarm) -> bool:
        """Merge ready parts, start waiting ones, and check the whole goal at the end.

        Returns True when the swarm left ``running``.
        """
        tickets = {t.ticket_id: t for t in self._member_tickets(ledger, swarm)}
        failed = self._failed_part(swarm, tickets)
        if failed:
            await self._stop(
                root,
                swarm.swarm_id,
                SwarmState.FAILED,
                f"{failed}\nA split swarm needs every part, so it stopped.",
            )
            return True
        manager = self._worktrees(root)
        for index in split_order(swarm.members):
            swarm = ledger.get_swarm(swarm.swarm_id)
            member = swarm.members[index]
            ticket = tickets.get(member.ticket_id)
            if (
                member.merged_revision
                or ticket is None
                or ticket.state != TicketState.READY_FOR_REVIEW
                or self._threads.is_live(ticket.ticket_id)
                or not ticket.branch
                or not self._deps_merged(swarm, member)
            ):
                continue
            if not await self._merge_part(root, ledger, manager, swarm, index, ticket):
                return True
        swarm = ledger.get_swarm(swarm.swarm_id)
        if not await self._start_waiting(root, ledger, swarm, manager):
            return True
        swarm = ledger.get_swarm(swarm.swarm_id)
        if all(m.merged_revision for m in swarm.members):
            await self._finish_split(root, swarm.swarm_id, manager)
            return True
        return False

    def _failed_part(self, swarm: Swarm, tickets: dict[str, Ticket]) -> str:
        """Say which part ended without a ready change, or return ``""``."""
        for member in swarm.members:
            ticket = tickets.get(member.ticket_id)
            if ticket is None or member.merged_revision or self._threads.is_live(ticket.ticket_id):
                continue
            if ticket.state in _ENDED_TICKET_STATES - {TicketState.READY_FOR_REVIEW}:
                why = " ".join((ticket.blocked_reason or ticket.verification_summary or "").split())
                return f"{member.title} ended {ticket.state.value}" + (
                    f": {why[:200]}" if why else "."
                )
        return ""

    async def _start_waiting(
        self, root: Path, ledger: TicketLedger, swarm: Swarm, manager: WorktreeManager
    ) -> bool:
        """Start parts whose dependencies are merged, from the swarm branch.

        Returns False when a part could not start and the swarm stopped.
        """
        for index, member in enumerate(swarm.members):
            if member.ticket_id or not self._deps_merged(swarm, member):
                continue
            tip = await manager.revision(swarm.branch)
            try:
                swarm = await self._start_member(root, ledger, swarm, index, start_from=tip)
            except ThreadError as exc:
                await self._stop(
                    root,
                    swarm.swarm_id,
                    SwarmState.FAILED,
                    f"{member.title} could not start: {exc}",
                )
                return False
            self._changed(swarm)
        return True

    @staticmethod
    def _deps_merged(swarm: Swarm, member: SwarmMember) -> bool:
        merged = {m.title for m in swarm.members if m.merged_revision}
        return all(dep in merged for dep in member.depends_on)

    async def _merge_part(
        self,
        root: Path,
        ledger: TicketLedger,
        manager: WorktreeManager,
        swarm: Swarm,
        index: int,
        ticket: Ticket,
    ) -> bool:
        """Merge one ready part onto the swarm branch; restart it once on a conflict.

        Returns False when the swarm stopped.
        """
        member = swarm.members[index]
        result = await manager.merge_into(
            ticket.branch, swarm.branch, message=f"Swarm {swarm.swarm_id}: merge {member.title}"
        )
        if result.status == "merged":
            members = list(swarm.members)
            members[index] = member.model_copy(
                update={"merged_revision": result.merged_revision or ""}
            )
            swarm = ledger.update_swarm(
                swarm.swarm_id,
                members=members,
                detail=f"Merged {member.title} onto the swarm branch.",
            )
            self._changed(swarm)
            return True
        files = ", ".join(result.conflicted_files[:6]) or "unknown files"
        if result.status != "conflict" or member.restarts >= _SPLIT_RESTARTS:
            why = (
                f"{member.title} conflicts with the merged parts in {files}"
                if result.status == "conflict"
                else f"Merging {member.title} failed: {result.detail}"
            )
            await self._stop(root, swarm.swarm_id, SwarmState.FAILED, why + ".")
            return False
        # One bounded conflict fix: redo this part on top of the parts already merged.
        with contextlib.suppress(ThreadError):
            await self._threads.cancel_thread(root, ticket.ticket_id)
        with contextlib.suppress(WorktreeError):
            await manager.remove_branch(ticket.branch)
        members = list(swarm.members)
        members[index] = member.model_copy(
            update={"ticket_id": "", "restarts": member.restarts + 1}
        )
        swarm = ledger.update_swarm(
            swarm.swarm_id,
            members=members,
            detail=f"{member.title} conflicted in {files}; restarted it on the swarm branch.",
        )
        tip = await manager.revision(swarm.branch)
        note = (
            f"Your first attempt conflicted with other parts of this goal in {files}. "
            "You now start from their merged result. Redo your part on top of it and keep "
            "their changes."
        )
        try:
            swarm = await self._start_member(root, ledger, swarm, index, start_from=tip, note=note)
        except ThreadError as exc:
            await self._stop(
                root, swarm.swarm_id, SwarmState.FAILED, f"{member.title} could not restart: {exc}"
            )
            return False
        self._changed(swarm)
        return True

    async def _finish_split(self, root: Path, swarm_id: str, manager: WorktreeManager) -> None:
        """Run the whole-goal check on the swarm branch and end ``ready`` or ``failed``."""
        ledger = await asyncio.to_thread(self._load, root)
        swarm = ledger.get_swarm(swarm_id)
        try:
            base = await manager.merge_base(swarm.branch)
            patch = await manager.branch_diff(swarm.branch, max_chars=_MAX_CHECK_PATCH)
            outcome = await self._goal_check(root, base, patch)
        except Exception as exc:  # noqa: BLE001 — a broken check fails closed
            outcome = {"status": "failed", "summary": f"The whole-goal check could not run: {exc}"}
        usage = self._live_usage(swarm)
        ledger = await asyncio.to_thread(self._load, root)
        parts = len(swarm.members)
        if outcome["status"] == "failed":
            swarm = ledger.update_swarm(swarm_id, check=outcome)
            await self._stop(
                root,
                swarm_id,
                SwarmState.FAILED,
                f"All {parts} parts merged, but the whole-goal check failed on {swarm.branch}; "
                f"the branch is kept for review.\n{outcome['summary']}",
            )
            return
        detail = (
            f"All {parts} parts merged and the whole-goal check passed."
            if outcome["status"] == "passed"
            else f"All {parts} parts merged. No check command is set; review before merging."
        )
        swarm = ledger.update_swarm(
            swarm_id, state=SwarmState.READY, check=outcome, detail=detail, usage=usage
        )
        self._runtime.pop(swarm_id, None)
        self._changed(swarm)

    async def _default_goal_check(self, root: Path, base: str, patch: str) -> dict[str, Any]:
        """Run the folder's check command on the swarm branch's change, in a sandbox."""
        from agent_forge.agent.runner import build_sandbox_config
        from agent_forge.orchestration.super_agent import Ticket
        from agent_forge.orchestration.super_agent_dispatcher import verify_patch_independently

        command = str(self._threads.settings(root).get("effective_verify_command") or "")
        if not command.strip():
            return {"status": "unchecked", "summary": "No check command is set.", "command": ""}
        cfg = self._config()
        result = await verify_patch_independently(
            repo_root=root,
            base_revision=base,
            patch=patch,
            ticket=Ticket(
                parent_input_id="swarm", title="Whole-goal check", goal="Whole-goal check"
            ),
            verify_command=command,
            sandbox_config=build_sandbox_config(cfg, repo_path=str(root)),
        )
        return {
            "status": "passed" if result.passed else "failed",
            "summary": result.summary,
            "command": result.command or command,
            "output": (result.stdout + "\n" + result.stderr).strip()[-2_000:],
        }

    async def _settle(self, root: Path, swarm_id: str, detail: str) -> None:
        ledger = await asyncio.to_thread(self._load, root)
        swarm = ledger.get_swarm(swarm_id)
        usage = self._live_usage(swarm)
        swarm = ledger.update_swarm(
            swarm_id, state=SwarmState.SELECTING, detail=detail, usage=usage
        )
        self._runtime.pop(swarm_id, None)
        if swarm.pattern in _PICK_ONE_PATTERNS and swarm.select != "user":
            task = asyncio.create_task(self._judge_in_background(root, swarm_id))
            self._judging[swarm_id] = task
            task.add_done_callback(lambda _t: self._judging.pop(swarm_id, None))
        self._changed(swarm)

    async def _stop(self, root: Path, swarm_id: str, state: SwarmState, detail: str) -> None:
        """Cancel running members, remove member branches, and end the swarm in *state*."""
        ledger = await asyncio.to_thread(self._load, root)
        swarm = ledger.get_swarm(swarm_id)
        for ticket in self._member_tickets(ledger, swarm):
            if ticket.state not in _FINAL_TICKET_STATES or self._threads.is_live(ticket.ticket_id):
                with contextlib.suppress(ThreadError):
                    await self._threads.cancel_thread(root, ticket.ticket_id)
        usage = self._live_usage(swarm)
        ledger = await asyncio.to_thread(self._load, root)
        # Clean up before the state changes, so a caller waiting for the end sees it done.
        await self._cleanup(root, ledger, ledger.get_swarm(swarm_id))
        swarm = ledger.update_swarm(
            swarm_id, state=state, detail=detail, usage=usage, finished_at=_now()
        )
        self._runtime.pop(swarm_id, None)
        self._changed(swarm)

    async def _cleanup(self, root: Path, ledger: TicketLedger, swarm: Swarm) -> None:
        """Delete member branches that will never be merged, and an unused swarm branch."""
        # A split swarm's parts live on in the swarm branch, so their own branches go too.
        branches = [
            t.branch
            for t in self._member_tickets(ledger, swarm)
            if t.branch and (t.state != TicketState.INTEGRATED or swarm.pattern == "split")
        ]
        keep_swarm_branch = swarm.check.get("status") == "failed"
        if swarm.branch and swarm.state != SwarmState.INTEGRATED and not keep_swarm_branch:
            branches.append(swarm.branch)
        if not branches:
            return
        try:
            manager = self._worktrees(root)
        except WorktreeError as exc:
            _logger.warning("Swarm %s cleanup skipped: %s", swarm.swarm_id, exc)
            return
        for branch in branches:
            try:
                await manager.remove_branch(branch)
            except Exception as exc:  # noqa: BLE001 — cleanup is best effort, logged
                _logger.warning("Swarm %s could not remove %s: %s", swarm.swarm_id, branch, exc)

    def _worktrees(self, root: Path) -> WorktreeManager:
        sa = self._config().super_agent
        return WorktreeManager(
            root,
            worktrees_root=sa.worktree_root or None,
            branch_prefix=sa.worktree_branch_prefix,
        )

    async def wait(self, root: Path, swarm_id: str, *, timeout_seconds: float) -> dict[str, Any]:
        """Wait until a running swarm stops running, or *timeout_seconds* pass.

        Returns:
            The swarm as :meth:`detail` returns it.
        """
        loop = asyncio.get_running_loop()
        deadline = loop.time() + max(0.0, timeout_seconds)
        while True:
            item = self.detail(root, swarm_id)
            settled = item["state"] != SwarmState.RUNNING.value and not item["judging"]
            if settled or loop.time() >= deadline:
                return item
            await asyncio.sleep(min(self._poll, max(0.0, deadline - loop.time())))

    # -- fan-in: pick one ------------------------------------------------

    async def candidates(self, root: Path, swarm_id: str) -> list[dict[str, Any]]:
        """List the members a user can pick from, with what each one changed.

        Each candidate is a ready member with its diff stats, its check result,
        and the worker's last message as a short note.

        Raises:
            SwarmError: The swarm does not pick one member, or is not selecting.
        """
        ledger = await asyncio.to_thread(self._load, root)
        swarm = self._get(ledger, swarm_id)
        self._require_pick_one(swarm)
        if swarm.state not in (SwarmState.SELECTING, SwarmState.READY):
            raise SwarmError(f"This swarm is {swarm.state.value}; it has no candidates yet.")
        try:
            manager: WorktreeManager | None = self._worktrees(root)
        except WorktreeError:
            manager = None
        out: list[dict[str, Any]] = []
        tickets = {t.ticket_id: t for t in self._member_tickets(ledger, swarm)}
        for member in swarm.members:
            ticket = tickets.get(member.ticket_id)
            if ticket is None or ticket.state != TicketState.READY_FOR_REVIEW:
                continue
            diff: dict[str, int] | None = None
            if manager is not None and ticket.branch:
                with contextlib.suppress(WorktreeError):
                    diff = await manager.branch_diff_stat(ticket.branch)
            thread = self._threads.summary(ticket)
            out.append(
                {
                    "thread_id": ticket.ticket_id,
                    "title": member.title,
                    "provider": member.provider or "",
                    "model": member.model or "",
                    "branch": ticket.branch,
                    "checked": thread["checked"],
                    "check_summary": ticket.verification_summary,
                    "diff": diff,
                    "note": self._worker_note(root, ticket.ticket_id),
                    "tokens": thread["tokens"],
                    "cost_usd": thread["cost_usd"],
                    "chosen": swarm.selection.get("thread_id") == ticket.ticket_id,
                    "recommended": swarm.judgment.get("recommended") == ticket.ticket_id,
                }
            )
        return out

    def _worker_note(self, root: Path, ticket_id: str) -> str:
        try:
            rows = self._threads.detail(root, ticket_id).get("conversation") or []
        except ThreadError:
            return ""
        for row in reversed(rows):
            if row.get("role") == "assistant" and row.get("text"):
                text = " ".join(str(row["text"]).split())
                return text if len(text) <= _NOTE_CHARS else text[: _NOTE_CHARS - 1] + "…"
        return ""

    def _require_pick_one(self, swarm: Swarm) -> None:
        if swarm.pattern not in _PICK_ONE_PATTERNS:
            raise SwarmError(f"A {swarm.pattern} swarm does not pick one member.", status_code=400)

    async def select(
        self,
        root: Path,
        swarm_id: str,
        thread_id: str,
        *,
        by: str = "user",
        reason: str = "",
    ) -> dict[str, Any]:
        """Choose the member whose change the swarm integrates.

        The choice can change until the swarm is integrated.

        Raises:
            SwarmError: The swarm is not selecting, or the member is not ready.
        """
        async with self._lock:
            ledger = await asyncio.to_thread(self._load, root)
            swarm = self._get(ledger, swarm_id)
            self._require_pick_one(swarm)
            if swarm.state not in (SwarmState.SELECTING, SwarmState.READY):
                raise SwarmError(f"This swarm is {swarm.state.value}; nothing to choose yet.")
            member = next((m for m in swarm.members if m.ticket_id == thread_id.strip()), None)
            if member is None:
                raise SwarmError(
                    f"Thread {thread_id} is not a member of this swarm.", status_code=404
                )
            ticket = ledger.get_ticket(member.ticket_id)
            if ticket.state != TicketState.READY_FOR_REVIEW:
                raise SwarmError(f"{member.title} has no ready change to choose.")
            selection = {
                "thread_id": member.ticket_id,
                "title": member.title,
                "by": by,
                "reason": " ".join(reason.split())[:500],
                "at": _now(),
            }
            updates: dict[str, Any] = {
                "selection": selection,
                "detail": f"Chose {member.title}.",
            }
            if swarm.state == SwarmState.SELECTING:
                updates["state"] = SwarmState.READY
            swarm = ledger.update_swarm(swarm.swarm_id, **updates)
            self._changed(swarm)
            return self._summary(ledger, swarm)

    async def integrate(
        self,
        root: Path,
        swarm_id: str,
        *,
        strategy: Literal["merge", "rebase"] = "merge",
    ) -> dict[str, Any]:
        """Merge the swarm's result into the user's branch.

        A pick-one swarm merges the chosen member's change, then cancels and
        removes the others. A split swarm merges its swarm branch, which holds
        every part. A review swarm has nothing to merge: it starts one fix
        thread from its report (:meth:`start_fix_thread`). A merge that does
        not complete leaves the swarm ``ready`` so the user can resolve it or,
        for a pick-one swarm, choose another member.

        Raises:
            SwarmError: No member is chosen, or the merge did not complete.
        """
        if self._get(self._load(root), swarm_id).pattern in _REPORT_PATTERNS:
            return await self.start_fix_thread(root, swarm_id)
        async with self._lock:
            ledger = await asyncio.to_thread(self._load, root)
            swarm = self._get(ledger, swarm_id)
            if swarm.pattern == "split":
                return await self._integrate_split(root, ledger, swarm, strategy)
            self._require_pick_one(swarm)
            if swarm.state != SwarmState.READY:
                raise SwarmError(f"This swarm is {swarm.state.value}; choose a member first.")
            winner = str(swarm.selection.get("thread_id") or "")
            title = str(swarm.selection.get("title") or winner)
            result = await self._threads.integrate_thread(root, winner, strategy=strategy)
            ledger = await asyncio.to_thread(self._load, root)
            if ledger.get_ticket(winner).state != TicketState.INTEGRATED:
                swarm = ledger.update_swarm(
                    swarm.swarm_id, detail=f"Merging {title} did not complete: {result['detail']}"
                )
                self._changed(swarm)
                raise SwarmError(swarm.detail, status_code=409)
            for ticket in self._member_tickets(ledger, swarm):
                if ticket.ticket_id != winner and ticket.state not in _FINAL_TICKET_STATES:
                    with contextlib.suppress(ThreadError):
                        await self._threads.cancel_thread(root, ticket.ticket_id)
            ledger = await asyncio.to_thread(self._load, root)
            swarm = ledger.update_swarm(
                swarm.swarm_id,
                state=SwarmState.INTEGRATED,
                detail=f"Merged {title}.",
                finished_at=_now(),
            )
            await self._cleanup(root, ledger, swarm)
            self._changed(swarm)
            return self._summary(ledger, swarm)

    # -- fan-in: the judge -----------------------------------------------

    def _is_judging(self, swarm_id: str) -> bool:
        task = self._judging.get(swarm_id)
        return task is not None and not task.done()

    async def _judge_in_background(self, root: Path, swarm_id: str) -> None:
        try:
            await self.judge(root, swarm_id)
        except asyncio.CancelledError:
            raise
        except Exception as exc:  # noqa: BLE001 — the user can still choose without the judge
            _logger.warning("Swarm %s judge failed: %s", swarm_id, exc)

    async def judge(self, root: Path, swarm_id: str) -> dict[str, Any]:
        """Ask the judge to recommend one ready member, and store its selection record.

        The judge compares the ready members in pairs through the configured
        decision policy (RFC-006). With ``select = "auto"`` and enough
        confidence, it also chooses that member; otherwise the user chooses.

        Returns:
            The swarm as :meth:`detail` returns it.

        Raises:
            SwarmError: The swarm does not pick one member, or is not selecting.
        """
        found = await self.candidates(root, swarm_id)
        ledger = await asyncio.to_thread(self._load, root)
        swarm = self._get(ledger, swarm_id)
        try:
            manager: WorktreeManager | None = self._worktrees(root)
        except WorktreeError:
            manager = None
        pool: list[JudgeCandidate] = []
        for c in found:
            diff = ""
            if manager is not None and c["branch"]:
                with contextlib.suppress(WorktreeError):
                    diff = await manager.branch_diff(c["branch"], max_chars=50_000)
            pool.append(
                JudgeCandidate(
                    thread_id=c["thread_id"],
                    title=c["title"],
                    model=c["model"],
                    checked=bool(c["checked"]),
                    check_summary=c["check_summary"] or "",
                    diff_stat=c["diff"],
                    note=c["note"],
                    diff=diff,
                )
            )
        cfg = self._config()
        policy = self._judge_policy(cfg) if len(pool) > 1 else None
        if len(pool) > 1 and policy is None:
            record: dict[str, Any] = {
                "recommended": "",
                "error": "No model can judge: set an API key for the default provider.",
                "at": _now(),
            }
        else:
            try:
                record = await run_tournament(
                    policy,  # type: ignore[arg-type]  # unused with fewer than two members
                    swarm.goal,
                    pool,
                    votes=cfg.super_agent.swarm_judge_votes,
                )
            finally:
                if policy is not None:
                    await policy.aclose()
        record["policy"] = getattr(policy, "name", "none")
        async with self._lock:
            # Reload under the lock: a choice made while the judge ran must not be overwritten.
            ledger = await asyncio.to_thread(self._load, root)
            swarm = ledger.update_swarm(swarm_id, judgment=record)
        self._changed(swarm)
        await self._maybe_auto_select(root, swarm, cfg.super_agent.swarm_auto_min_confidence)
        return self.detail(root, swarm_id)

    async def _maybe_auto_select(self, root: Path, swarm: Swarm, default_min: float) -> None:
        if swarm.select != "auto" or swarm.selection or swarm.state != SwarmState.SELECTING:
            return
        record = swarm.judgment
        winner = str(record.get("recommended") or "")
        confidence = float(record.get("confidence") or 0.0)
        threshold = swarm.min_confidence if swarm.min_confidence is not None else default_min
        if winner and confidence >= threshold:
            why = f"Judge's pick, {confidence:.0%} confident."
            if record.get("reason"):
                why += f" {record['reason']}"
            await self.select(root, swarm.swarm_id, winner, by="judge", reason=why)
            return
        note = (
            f"The judge is {confidence:.0%} confident, under the {threshold:.0%} needed to "
            "choose alone; choose a member."
            if winner
            else "The judge could not recommend a member; choose one."
        )
        async with self._lock:
            ledger = await asyncio.to_thread(self._load, root)
            swarm = ledger.get_swarm(swarm.swarm_id)
            swarm = ledger.update_swarm(swarm.swarm_id, detail=f"{swarm.detail}\n{note}".strip())
        self._changed(swarm)

    def selection_log(self, root: Path) -> list[dict[str, Any]]:
        """Every judged swarm of *root*: the judge's pick next to the final pick.

        One row per swarm with a judgment, oldest first. ``agreed`` is ``None``
        until someone chose a member. Export it to measure how often the judge
        picks what the user picks before trusting ``select = "auto"``.
        """
        ledger = self._load(root)
        rows: list[dict[str, Any]] = []
        for swarm in ledger.list_swarms():
            record = swarm.judgment
            if not record:
                continue
            pick = str(swarm.selection.get("thread_id") or "")
            judge_pick = str(record.get("recommended") or "")
            rows.append(
                {
                    "swarm_id": swarm.swarm_id,
                    "title": swarm.title,
                    "pattern": swarm.pattern,
                    "select": swarm.select,
                    "state": swarm.state.value,
                    "members": len(swarm.members),
                    "considered": list(record.get("considered") or []),
                    "judge_pick": judge_pick,
                    "judge_confidence": record.get("confidence"),
                    "policy": record.get("policy", ""),
                    "policies": list(record.get("policies") or []),
                    "comparisons": len(record.get("comparisons") or []),
                    "unanswered_votes": record.get("unanswered", 0),
                    "judge_cost_usd": record.get("cost_usd", 0.0),
                    "judge_error": record.get("error", ""),
                    "final_pick": pick,
                    "picked_by": swarm.selection.get("by", ""),
                    "agreed": (pick == judge_pick) if pick and judge_pick else None,
                    "judged_at": record.get("at", ""),
                    "picked_at": swarm.selection.get("at", ""),
                }
            )
        return rows

    async def _integrate_split(
        self,
        root: Path,
        ledger: TicketLedger,
        swarm: Swarm,
        strategy: Literal["merge", "rebase"],
    ) -> dict[str, Any]:
        if swarm.state != SwarmState.READY:
            raise SwarmError(f"This swarm is {swarm.state.value}; it has nothing to merge yet.")
        manager = self._worktrees(root)
        async with self._threads.integration_lock:
            result = await manager.integrate_branch(
                swarm.branch, run_id=swarm.swarm_id, strategy=strategy
            )
        if result.status not in ("merged", "no_changes"):
            swarm = ledger.update_swarm(
                swarm.swarm_id, detail=f"Merging the swarm branch did not complete: {result.detail}"
            )
            self._changed(swarm)
            raise SwarmError(swarm.detail, status_code=409)
        for ticket in self._member_tickets(ledger, swarm):
            if ticket.state == TicketState.READY_FOR_REVIEW:
                ledger.transition_ticket(ticket.ticket_id, TicketState.INTEGRATED)
        swarm = ledger.update_swarm(
            swarm.swarm_id,
            state=SwarmState.INTEGRATED,
            detail=f"Merged all {len(swarm.members)} parts.",
            finished_at=_now(),
        )
        await self._cleanup(root, ledger, swarm)
        self._threads.notify_changed()
        self._changed(swarm)
        return self._summary(ledger, swarm)

    # -- stopping --------------------------------------------------------

    async def cancel(self, root: Path, swarm_id: str) -> dict[str, Any]:
        """Cancel a swarm: stop its members and remove their branches.

        Raises:
            SwarmError: The swarm already ended.
        """
        ledger = await asyncio.to_thread(self._load, root)
        swarm = self._get(ledger, swarm_id)
        if swarm.state in TERMINAL_SWARM_STATES:
            raise SwarmError(f"This swarm already ended ({swarm.state.value}).")
        rt = self._runtime.get(swarm.swarm_id)
        task = rt.task if rt is not None else None
        if task is not None and not task.done():
            task.cancel()
            with contextlib.suppress(asyncio.CancelledError, Exception):
                await task
        await self._stop(root, swarm.swarm_id, SwarmState.CANCELLED, "Cancelled")
        return self.detail(root, swarm.swarm_id)

    async def aclose(self) -> None:
        """Stop following running swarms, for server shutdown."""
        tasks = [rt.task for rt in self._runtime.values() if rt.task and not rt.task.done()]
        tasks += [t for t in self._judging.values() if not t.done()]
        for task in tasks:
            task.cancel()
        for task in tasks:
            with contextlib.suppress(BaseException):
                await task

    # -- events ----------------------------------------------------------

    def _changed(self, swarm: Swarm) -> None:
        self._threads.notify_changed()
        if self._event_bus is None:
            return
        event = Event(
            type=EventType.SUPER_SWARM_UPDATED,
            run_id=swarm.swarm_id,
            data={"swarm_id": swarm.swarm_id, "state": swarm.state.value, "detail": swarm.detail},
        )
        with contextlib.suppress(RuntimeError):
            task = asyncio.get_running_loop().create_task(self._event_bus.publish(event))
            self._publishing.add(task)
            task.add_done_callback(self._publishing.discard)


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


__all__ = ["SwarmError", "SwarmService"]
