"""The outside-text mark between a chat and its threads, both ways (ADR-079)."""

from __future__ import annotations

from typing import TYPE_CHECKING

from agent_forge.observability import get_logger
from agent_forge.outside_text import METADATA_KEY, has_outside_text

if TYPE_CHECKING:
    from collections.abc import Collection, Iterable

    from agent_forge.agent.session import SessionStore
    from agent_forge.orchestration.super_agent import Ticket, TicketLedger, TicketState

logger = get_logger("thread_outside_text")

_RUNNING = frozenset({"dispatched", "verifying"})


def worker_session_id(ticket_id: str, attempt: int) -> str:
    """Return the stored session id of a ticket's worker for one attempt."""
    return f"worker-{ticket_id}-a{attempt}"


def thread_read_outside(ticket: Ticket, store: SessionStore | None) -> bool:
    """Whether the thread holds outside text: on its ticket or in a worker's session."""
    if ticket.metadata.get(METADATA_KEY):
        return True
    if store is None:
        return False
    for attempt in range(ticket.attempts, 0, -1):
        try:
            if has_outside_text(store.load(worker_session_id(ticket.ticket_id, attempt))):
                return True
        except FileNotFoundError:
            continue
        except Exception as exc:  # noqa: BLE001 — what cannot be read is not taken as clean
            logger.warning("worker_session_unreadable", error=type(exc).__name__)
            return True
    return False


def carried_from(tickets: Iterable[Ticket], store: SessionStore) -> dict[str, bool]:
    """Metadata that marks a thread built on what *tickets* reported."""
    marked = any(thread_read_outside(ticket, store) for ticket in tickets)
    return {METADATA_KEY: True} if marked else {}


def report_read_outside(
    report: str,
    ledger: TicketLedger,
    store: SessionStore,
    *,
    network: str,
    online: Collection[str] = (),
) -> bool:
    """Whether *report*, the output of a thread tool, can hold a marked thread's words.

    A thread still running has saved no mark yet, so it counts when it can reach
    hosts: with *network* on for the folder, or as one of the *online* threads.
    """
    for ticket in _named(report, ledger):
        running: TicketState | str = ticket.state
        if str(running) in _RUNNING and (network != "off" or ticket.ticket_id in online):
            return True
        if thread_read_outside(ticket, store):
            return True
    return False


def _named(report: str, ledger: TicketLedger) -> Iterable[Ticket]:
    """The threads *report* names, directly or through their swarm."""
    members = {
        member.ticket_id
        for swarm in ledger.list_swarms()
        if swarm.swarm_id in report
        for member in swarm.members
    }
    return [
        ticket
        for ticket in ledger.list_tickets()
        if ticket.ticket_id in report or ticket.ticket_id in members
    ]
