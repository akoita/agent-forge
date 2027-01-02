"""Keep a thread's finished work landable when a later run of it stops or fails.

A follow-up runs a finished thread again. Until that run commits its own work,
the earlier branch still holds a result the user could land. This module notes
that result when the run starts, and gives it back when the run is stopped or
the user asks for it after a failure.
"""

from __future__ import annotations

import asyncio
from typing import TYPE_CHECKING, Any

from agent_forge.agent.command_names import NAMED_LIKE_COMMAND_KEY
from agent_forge.orchestration.check_record import CHECK_RECORD_KEY
from agent_forge.orchestration.super_agent import START_SNAPSHOT_KEY, TicketState
from agent_forge.orchestration.super_agent_dispatcher import FOLLOW_UPS_KEY
from agent_forge.orchestration.super_agent_kept import (
    NO_KEPT_WORK,
    delete_kept_branch,
    kept_work,
)
from agent_forge.orchestration.super_agent_work import (
    CHECK_FAILED_KEY,
    CHECK_OUTPUT_KEY,
    ORIGINAL_TESTS_KEY,
    REPORTED_PROBLEMS_KEY,
)
from agent_forge.super_agent.ownership import acts_on_threads
from agent_forge.super_agent.super_thread_state import (
    REPLACED_BRANCH_KEY,
    ThreadError,
    _git_out,
    _ThreadServiceState,
)

if TYPE_CHECKING:
    from pathlib import Path

    from agent_forge.orchestration.super_agent import Ticket, TicketLedger

#: Ticket metadata: the finished result a re-run may replace.
EARLIER_RESULT_KEY = "earlier_result"
#: Ticket metadata: the attempt whose result the thread holds, when not the last one.
RESULT_ATTEMPT_KEY = "result_attempt"

#: Metadata that describes one result, with its value when there is none.
_RESULT_METADATA: dict[str, Any] = {
    START_SNAPSHOT_KEY: "",
    FOLLOW_UPS_KEY: [],
    REPORTED_PROBLEMS_KEY: [],
    "resume_from": "",
    "apply_base": "",
    "commit_sha": "",
    "verification_reason": "",
    ORIGINAL_TESTS_KEY: {},
    NAMED_LIKE_COMMAND_KEY: {},
    CHECK_RECORD_KEY: {},
    "pr_url": "",
    "pr_state": "",
}
#: Metadata of the run that ended without a result.
_FAILED_RUN_CLEARED: dict[str, Any] = {
    **NO_KEPT_WORK,
    CHECK_FAILED_KEY: "",
    CHECK_OUTPUT_KEY: "",
    "stopped_on_limit": False,
    "stopped_on_refusals": False,
    "partial_commit": "",
    REPLACED_BRANCH_KEY: "",
    EARLIER_RESULT_KEY: {},
}


def earlier_result(ticket: Ticket) -> dict[str, Any]:
    """The metadata to keep before *ticket* runs again: its landable result, if it has one."""
    if not ticket.branch or ticket.state not in (
        TicketState.READY_FOR_REVIEW,
        TicketState.CONFLICT,
    ):
        return {EARLIER_RESULT_KEY: {}}
    return {
        EARLIER_RESULT_KEY: {
            "branch": ticket.branch,
            "attempt": ticket.metadata.get(RESULT_ATTEMPT_KEY) or ticket.attempts,
            "verification_summary": ticket.verification_summary,
            "metadata": {
                key: ticket.metadata.get(key, empty) for key, empty in _RESULT_METADATA.items()
            },
        },
        RESULT_ATTEMPT_KEY: 0,
    }


def has_earlier_result(ticket: Ticket) -> bool:
    """Whether a failed or stopped *ticket* can give back an earlier result."""
    return ticket.state in (TicketState.FAILED, TicketState.CANCELLED) and bool(
        ticket.metadata.get(EARLIER_RESULT_KEY)
    )


class ThreadEarlierMixin(_ThreadServiceState):
    """Give back a thread's earlier finished work after a later run ended without any."""

    @acts_on_threads
    async def use_earlier_result(self, root: Path, ticket_id: str) -> dict[str, Any]:
        """Make a failed thread's earlier finished work ready to land again.

        Raises:
            ThreadError: The thread has no earlier work, or it is no longer in the repository.
        """
        async with self._integrate_lock:
            ledger = await asyncio.to_thread(self._load, root)
            ticket = self._get(ledger, ticket_id)
            restored = await self._restore_earlier(root, ledger, ticket)
        if restored is None:
            raise ThreadError("This thread has no earlier finished work to go back to.")
        self._changed.set()
        return self._summary(restored)

    async def _restore_earlier(
        self, root: Path, ledger: TicketLedger, ticket: Ticket
    ) -> Ticket | None:
        """Put the earlier result back on *ticket*, or return ``None`` when there is none."""
        if not has_earlier_result(ticket):
            return None
        kept = ticket.metadata[EARLIER_RESULT_KEY]
        branch = str(kept["branch"])
        found = await asyncio.to_thread(
            _git_out, root, "rev-parse", "--verify", "--quiet", f"refs/heads/{branch}"
        )
        if found.returncode != 0:
            return None
        if ticket.branch and ticket.branch != branch:
            await self._drop_thread_branch(root, ticket.branch)
        await asyncio.to_thread(delete_kept_branch, root, kept_work(ticket))
        restored = ledger.transition_ticket(
            ticket.ticket_id,
            TicketState.READY_FOR_REVIEW,
            branch=branch,
            blocked_reason="",
            verification_summary=str(kept["verification_summary"]),
            metadata_update={
                **_FAILED_RUN_CLEARED,
                **kept["metadata"],
                RESULT_ATTEMPT_KEY: kept["attempt"],
            },
        )
        rt = self._rt(ticket.ticket_id)
        rt.error = ""
        rt.integration = None
        rt.add("state", f"Kept the finished work of attempt {kept['attempt']}, on {branch}")
        return restored


__all__ = [
    "EARLIER_RESULT_KEY",
    "RESULT_ATTEMPT_KEY",
    "ThreadEarlierMixin",
    "earlier_result",
    "has_earlier_result",
]
