"""Check a thread's work again after its check failed, or drop that work.

A check can fail for a reason outside the code, such as a service that was down.
The dispatcher keeps the change (see ``super_agent_kept``); this module lets a
person, or the Super-Agent when asked, run only the check on it again.
"""

from __future__ import annotations

import asyncio
from typing import TYPE_CHECKING, Any

from agent_forge.orchestration.super_agent import START_SNAPSHOT_KEY, TicketState
from agent_forge.orchestration.super_agent_kept import (
    RECHECK_KEY,
    KeptWork,
    discard_kept_work,
    kept_work,
    usable_kept_work,
)
from agent_forge.orchestration.super_agent_work import CHECK_FAILED_KEY
from agent_forge.super_agent.ownership import acts_on_threads
from agent_forge.super_agent.super_thread_state import ThreadError, _ThreadServiceState

if TYPE_CHECKING:
    from pathlib import Path

    from agent_forge.orchestration.super_agent import Ticket, TicketLedger

_CONTINUE_NOTE = (
    "An earlier run of this task left a change whose check failed. That change is already "
    "in this checkout, so continue from it instead of starting over."
)


def check_failed(ticket: Ticket) -> bool:
    """Whether *ticket* waits because its check failed, and for nothing else."""
    return ticket.state == TicketState.BLOCKED_ON_HUMAN and bool(
        ticket.blocked_reason and ticket.metadata.get(CHECK_FAILED_KEY) == ticket.blocked_reason
    )


def can_recheck(ticket: Ticket) -> bool:
    """Whether only the check can run again, on the change *ticket* kept."""
    return check_failed(ticket) and kept_work(ticket) is not None


def is_rechecking(ticket: Ticket) -> bool:
    """Whether *ticket*'s current run only checks the change it kept."""
    return bool(ticket.metadata.get(RECHECK_KEY)) and ticket.state in (
        TicketState.ADMITTED,
        TicketState.DISPATCHED,
        TicketState.VERIFYING,
    )


def continue_from(kept: KeptWork | None, ticket: Ticket) -> tuple[dict[str, Any], str]:
    """Metadata and a note that make a new thread continue from *ticket*'s kept change."""
    if kept is None:
        return {}, ""
    metadata = {"resume_from": kept.commit}
    if ticket.metadata.get(START_SNAPSHOT_KEY):
        # The change is measured from the user's files that the first run began from.
        metadata[START_SNAPSHOT_KEY] = kept.base
    return metadata, f"\n\n{_CONTINUE_NOTE}"


class ThreadRecheckMixin(_ThreadServiceState):
    """Run a thread's failed check again without its worker."""

    @acts_on_threads
    async def recheck_thread(self, root: Path, ticket_id: str) -> dict[str, Any]:
        """Run only the check again, on the change the thread kept. No model runs.

        When it passes, the thread is ready to land like any checked thread.

        Raises:
            ThreadError: The thread's check did not fail, or its change is gone.
        """
        ledger = await asyncio.to_thread(self._load, root)
        ticket = self._get(ledger, ticket_id)
        if not check_failed(ticket):
            raise ThreadError("Only a thread whose check failed can be checked again.")
        if await asyncio.to_thread(usable_kept_work, root, ticket) is None:
            raise ThreadError(
                "This thread's change is no longer in the repository. Send it a message to redo it."
            )
        ledger.transition_ticket(
            ticket.ticket_id,
            TicketState.ADMITTED,
            blocked_reason="",
            metadata_update={RECHECK_KEY: True},
        )
        self._close_ticket_inbox(ledger, ticket.ticket_id, "checked again")
        self._rt(ticket.ticket_id).add("state", "Checking the same change again")
        self._launch(root, ticket.ticket_id, ticket.parent_input_id, None, None)
        self._changed.set()
        return self._summary(ledger.get_ticket(ticket.ticket_id))

    def _stop_recheck(self, ledger: TicketLedger, ticket: Ticket) -> dict[str, Any]:
        """After a stopped check: the thread waits with its change, as before the check."""
        if ticket.state == TicketState.ADMITTED:  # stopped before the check began
            ticket = ledger.transition_ticket(
                ticket.ticket_id,
                TicketState.BLOCKED_ON_HUMAN,
                blocked_reason=str(ticket.metadata.get(CHECK_FAILED_KEY) or ""),
                metadata_update={RECHECK_KEY: False},
            )
        self._rt(ticket.ticket_id).add("state", "Stopped the check; the change is kept")
        self._changed.set()
        return self._summary(ticket)

    async def _discard_kept(self, root: Path, ledger: TicketLedger, ticket_id: str) -> None:
        """Drop the kept change of a thread that ended because the user stopped it."""
        ticket = ledger.get_ticket(ticket_id)
        if ticket.state == TicketState.CANCELLED:
            await asyncio.to_thread(discard_kept_work, root, ledger, ticket)


__all__ = [
    "ThreadRecheckMixin",
    "can_recheck",
    "check_failed",
    "continue_from",
    "is_rechecking",
]
