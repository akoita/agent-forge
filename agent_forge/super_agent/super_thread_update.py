"""Hold new threads while the user's branch is behind its remote, until the user answers.

A thread starts from the user's files. When their branch is behind, the thread
would work on old code for as long as it runs, and its pull request would then
conflict. So before a thread that changes code starts, the service asks the
remote. When a fast-forward would bring the branch up to date, the thread waits
for one answer: update and start, or start anyway. Every other case starts the
thread at once and says on it what is known.
"""

from __future__ import annotations

import asyncio
import logging
import time
from typing import TYPE_CHECKING, Any

from agent_forge.git_freshness import BranchFreshness, check_branch, read_branch
from agent_forge.orchestration.super_agent import (
    START_SNAPSHOT_KEY,
    InvalidTicketTransitionError,
    TicketState,
)
from agent_forge.orchestration.super_agent_dispatcher import FOLLOW_UPS_KEY
from agent_forge.super_agent.checkout_snapshot import keep_snapshot
from agent_forge.super_agent.shadow_repo import is_private_copy
from agent_forge.super_agent.super_thread_state import (
    _BUDGET_WAIT_KEY,
    ANSWER_KINDS,
    _short,
    _ThreadServiceState,
)

if TYPE_CHECKING:
    from pathlib import Path

    from agent_forge.orchestration.super_agent import Ticket, TicketKind, TicketLedger

_logger = logging.getLogger(__name__)

#: Ticket metadata: the thread waits for the user to update their branch or not.
BEHIND_KEY = "waits_for_update"

#: Threads started together share one question to the remote.
_CHECK_TTL_SECONDS = 60.0

_WAITS_TEXT = (
    "It waits, so it does not work on old code. Update your branch first, or start anyway."
)
_MOVED_NOTE = (
    "The user's branch was updated after these instructions were written, so they may "
    "describe older code. Check first that what they describe is still true in the current "
    "code. If the work is already done there, change nothing and say where it is."
)


def behind_view(ticket: Ticket) -> dict[str, Any] | None:
    """What a held thread waits for, for an interface to show, or ``None``."""
    held = ticket.metadata.get(BEHIND_KEY)
    if not held or ticket.state != TicketState.BLOCKED_ON_HUMAN:
        return None
    return {key: held[key] for key in ("branch", "upstream", "count")}


class ThreadUpdateMixin(_ThreadServiceState):
    """Ask the remote before threads start, and hold them while the branch is behind."""

    async def _ask_remote(self, root: Path) -> BranchFreshness:
        """The user's branch compared with its remote, asked at most once a minute."""
        cfg = self._config()
        if is_private_copy(root) or (cfg is not None and not cfg.super_agent.check_remote):
            return BranchFreshness()
        async with self._remote_lock:
            asked = self._remote_checks.get(str(root))
            if asked is None or time.monotonic() - asked[0] > _CHECK_TTL_SECONDS:
                found = await asyncio.to_thread(check_branch, root)
                self._remote_checks[str(root)] = (time.monotonic(), found)
                return found
        now = await asyncio.to_thread(read_branch, root)
        if now.tracking != asked[1].tracking:
            self._remote_checks.pop(str(root), None)  # another branch is checked out now
            return await self._ask_remote(root)
        return now

    def _must_wait(
        self, root: Path, found: BranchFreshness, kind: TicketKind, metadata: dict[str, Any] | None
    ) -> bool:
        """Whether a new thread waits for the user's answer about *found*.

        Threads that only answer a question do not wait: they are short and land
        nothing. Neither do swarm members, whose swarm the user already approved.
        """
        return (
            found.can_update
            and not (metadata or {}).get("resume_from")  # it continues earlier work
            and kind not in ANSWER_KINDS
            and not (metadata or {}).get("swarm_id")
            and self._accepted_old.get(str(root)) != (found.head, found.newest)
        )

    def _hold(self, ledger: TicketLedger, ticket: Ticket, found: BranchFreshness) -> Ticket:
        """Make *ticket* wait for the user's answer about their branch."""
        held = {
            "branch": found.branch,
            "upstream": found.upstream,
            "count": found.behind,
            "head": found.head,
        }
        update = {BEHIND_KEY: held, _BUDGET_WAIT_KEY: False}
        reason = f"{found.sentence()} {_WAITS_TEXT}"
        self._rt(ticket.ticket_id).add("state", f"Not started: {found.sentence()}")
        return ledger.transition_ticket(
            ticket.ticket_id,
            TicketState.BLOCKED_ON_HUMAN,
            blocked_reason=reason,
            metadata_update=update,
        )

    async def _start_now(self, root: Path, ticket: Ticket) -> dict[str, Any]:
        """Metadata that makes *ticket* start from the user's files as they are now."""
        start = await self._starting_point(root, ticket.kind, {}) or {}
        snapshot = str(start.get(START_SNAPSHOT_KEY) or "")
        if snapshot:
            await asyncio.to_thread(keep_snapshot, root, ticket.ticket_id, snapshot)
        return {START_SNAPSHOT_KEY: snapshot}

    async def _start_from_now(self, root: Path, ticket: Ticket) -> None:
        """Record the user's files as they are now as where *ticket* starts.

        A thread that continues earlier work keeps the start of that work.
        """
        if ticket.metadata.get("resume_from"):
            return
        ledger = await asyncio.to_thread(self._load, root)
        ledger.update_ticket_metadata(ticket.ticket_id, await self._start_now(root, ticket))

    async def _start_on_old_code(self, root: Path) -> None:
        """Start the held threads as the user asked, and do not ask again for the same commits."""
        found = await asyncio.to_thread(read_branch, root)
        self._accepted_old[str(root)] = (found.head, found.newest)
        await self._release_held(root)

    async def _release_held(self, root: Path) -> int:
        """Start every thread that waits for the user's branch, from the files as they are now.

        They join the queue for token budget, oldest first.

        Returns:
            How many threads were waiting.
        """
        self._remote_checks.pop(str(root), None)
        head = (await asyncio.to_thread(read_branch, root)).head
        async with self._lock:
            ledger = await asyncio.to_thread(self._load, root)
            held = [t for t in ledger.list_tickets() if behind_view(t) is not None]
            for ticket in held:
                update: dict[str, Any] = {
                    **await self._start_now(root, ticket),
                    BEHIND_KEY: {},
                    _BUDGET_WAIT_KEY: True,
                }
                if head != ticket.metadata[BEHIND_KEY]["head"]:
                    notes = list(ticket.metadata.get(FOLLOW_UPS_KEY) or [])
                    update[FOLLOW_UPS_KEY] = [*notes, _MOVED_NOTE]
                    self._rt(ticket.ticket_id).add("state", "Your branch was updated")
                else:
                    self._rt(ticket.ticket_id).add("state", "Starts on the older code, as you said")
                try:
                    ledger.update_ticket_metadata(ticket.ticket_id, update)
                    self._queued_here.add(ticket.ticket_id)
                except (KeyError, InvalidTicketTransitionError) as exc:
                    _logger.warning("Could not release thread %s: %s", ticket.ticket_id, exc)
        if held:
            await self._start_waiting(root)
            self._changed.set()
        return len(held)

    def _keep_for_held(self, ledger: TicketLedger, ticket: Ticket, note: str) -> dict[str, Any]:
        """Add *note* to a held thread's instructions; it still waits for the user's answer."""
        notes = [*list(ticket.metadata.get(FOLLOW_UPS_KEY) or []), note]
        kept = ledger.update_ticket_metadata(ticket.ticket_id, {FOLLOW_UPS_KEY: notes})
        self._rt(ticket.ticket_id).add("state", f"Follow-up: {_short(note)}")
        self._changed.set()
        return {**self._summary(kept), "outcome": "held"}


__all__ = ["BEHIND_KEY", "ThreadUpdateMixin", "behind_view"]
