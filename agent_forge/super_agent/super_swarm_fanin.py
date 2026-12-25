"""Swarm fan-in: list candidates, pick or judge a winner, and integrate it."""

from __future__ import annotations

import asyncio
import contextlib
import logging
from typing import TYPE_CHECKING, Any, Literal

from agent_forge.orchestration.super_agent import TicketState
from agent_forge.orchestration.super_swarm import (
    Swarm,
    SwarmState,
)
from agent_forge.orchestration.worktree import WorktreeError, WorktreeManager
from agent_forge.super_agent.ownership import acts_on_threads
from agent_forge.super_agent.super_swarm_state import (
    _FINAL_TICKET_STATES,
    _NOTE_CHARS,
    _PICK_ONE_PATTERNS,
    _REPORT_PATTERNS,
    SwarmError,
    _now,
    _SwarmServiceState,
)
from agent_forge.super_agent.super_threads import ThreadError
from agent_forge.super_agent.swarm_judge import JudgeCandidate, run_tournament

if TYPE_CHECKING:
    from pathlib import Path

    from agent_forge.orchestration.super_agent import TicketLedger

_logger = logging.getLogger(__name__)


class SwarmFanInMixin(_SwarmServiceState):
    """Swarm fan-in: list candidates, pick or judge a winner, and integrate it."""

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

    @acts_on_threads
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

    def _landing_ids(self, ledger: Any, swarm: Any) -> list[str]:
        """The threads that merging this swarm would land."""
        if swarm.pattern == "split":
            return [
                ticket.ticket_id
                for ticket in self._member_tickets(ledger, swarm)
                if ticket.state == TicketState.READY_FOR_REVIEW
            ]
        winner = str(swarm.selection.get("thread_id") or "")
        return [winner] if winner else []

    @acts_on_threads
    async def host_run_files(self, root: Path, swarm_id: str) -> list[str]:
        """Files that merging this swarm would add and the user's own programs may run."""
        ledger = await asyncio.to_thread(self._load, root)
        landing = self._landing_ids(ledger, self._get(ledger, swarm_id))
        return await self._threads.host_run_files(root, landing)

    @acts_on_threads
    async def held_for_person(self, root: Path, swarm_id: str) -> list[str]:
        """What the threads this swarm would land add that a person should look at first."""
        ledger = await asyncio.to_thread(self._load, root)
        landing = self._landing_ids(ledger, self._get(ledger, swarm_id))
        return await self._threads.held_for_person(root, landing)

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

    @acts_on_threads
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
