"""The Super-Agent's open questions to the user, as Studio's Needs you list shows them (#564).

The ledger's Inbox holds every decision the Super-Agent waits on: approvals,
questions, budget stops, merge conflicts, finished work to review, and a merged
result that fails the whole check. A Studio thread's card already asks for approvals,
questions, budget stops and merges (**Let it run**, **Merge**), so those items are
left out here when they only concern Studio threads.
"""

from __future__ import annotations

import asyncio
from typing import TYPE_CHECKING, Any, Literal

from agent_forge.orchestration.person_queue import ASSIGNMENT_KEY, current_person, person_queue
from agent_forge.orchestration.super_agent import AttentionBudget, InboxItem
from agent_forge.orchestration.super_agent_dispatcher import SuperAgentDispatcher
from agent_forge.orchestration.super_agent_kept import discard_kept_work
from agent_forge.orchestration.super_agent_store import close_settled_inbox_items
from agent_forge.orchestration.super_agent_work import CHECK_COMMAND_KEY, INPUT_CHECK_KEY
from agent_forge.orchestration.team_queue import asking, may_answer, may_assign
from agent_forge.outside_text import METADATA_KEY

if TYPE_CHECKING:
    from pathlib import Path

    from agent_forge.orchestration.super_agent import TicketLedger
    from agent_forge.orchestration.super_agent_work import (
        TicketExecutionContext,
        WorkerExecutionResult,
    )

#: Kinds a Studio thread card already answers, so the list leaves them to the card.
_THREAD_CARD_KINDS = frozenset({"approval", "clarification", "budget", "review_bundle"})
#: Longest failure log a fix thread is given, from the end of the log.
_FIX_LOG_CHARS = 4000


class InboxError(Exception):
    """An Inbox action that cannot be done, with the HTTP status to answer."""

    def __init__(self, message: str, status_code: int = 409) -> None:
        super().__init__(message)
        self.status_code = status_code


def inbox_view(
    ledger: TicketLedger,
    threads: list[dict[str, Any]],
    person: str | None = None,
) -> list[dict[str, Any]]:
    """Return the unresolved Inbox items Studio should show, oldest first.

    Every open decision is listed, with its group, its owners and whether it is
    for *person*, so Studio can show the person's own queue (#842).

    Args:
        ledger: The folder's ticket ledger.
        threads: Studio's thread summaries, to link tickets to their thread tab.
        person: Who is asking; ``None`` reads ``super_agent.person``.

    Returns:
        One dict per item with its kind, group, owners, summary, detail, options
        and tickets. ``mine`` is ``None`` when no person is known.
    """
    asker = asking.get()
    if person is None:
        # A signed-in person is who they signed in as; the setting is for one user.
        person = asker.name if asker is not None else _configured_person()
    thread_ids = {str(t.get("id")) for t in threads}
    out: list[dict[str, Any]] = []
    for entry in person_queue(ledger):
        item = entry.item
        if (
            item.kind in _THREAD_CARD_KINDS
            and item.ticket_ids
            and all(tid in thread_ids for tid in item.ticket_ids)
        ):
            continue
        out.append(
            {
                "item_id": item.item_id,
                "kind": item.kind,
                "group": entry.group,
                "owners": list(entry.owners),
                "mine": entry.is_for(person) if person else None,
                "can_answer": may_answer(asker, item.kind),
                "can_assign": may_assign(asker),
                "assigned_by": _assigned_by(entry.tickets),
                "summary": item.summary,
                "detail": item.detail,
                "options": list(item.options),
                "created_at": item.created_at,
                "tickets": [
                    {
                        "id": ticket.ticket_id,
                        "title": ticket.title,
                        "state": ticket.state.value,
                        "thread": ticket.ticket_id in thread_ids,
                    }
                    for ticket in entry.tickets
                ],
            }
        )
    return out


def _assigned_by(tickets: tuple[Any, ...]) -> str:
    """Name of whoever assigned the item by hand, or ``""``."""
    for ticket in tickets:
        record = ticket.metadata.get(ASSIGNMENT_KEY)
        if isinstance(record, dict) and record.get("by"):
            return str(record["by"])
    return ""


def _configured_person() -> str:
    from agent_forge.config import load_config

    try:
        return current_person(load_config())
    except Exception:  # noqa: BLE001 - a bad config file must not hide the inbox
        return ""


def find_item(ledger: TicketLedger, item_id: str) -> InboxItem:
    """Return the unresolved item *item_id*.

    Raises:
        InboxError: No such item, or it is already resolved.
    """
    for item in ledger.list_inbox(unresolved_only=False):
        if item.item_id == item_id:
            if item.resolved:
                raise InboxError("This item is already resolved.")
            return item
    raise InboxError(f"No Inbox item with id {item_id}.", status_code=404)


async def resolve_item(
    root: Path,
    ledger: TicketLedger,
    item_id: str,
    decision: Literal["approve", "reject"],
    note: str = "",
) -> None:
    """Answer an Inbox item from Studio.

    Approving a ``review_bundle`` merges its tickets, the same as **Integrate**
    in ``agent-forge super integrate``. Any other approval or rejection moves the
    item's waiting tickets on, as ``agent-forge super approve`` does.

    Raises:
        InboxError: The item does not exist or is already resolved.
    """
    item = find_item(ledger, item_id)
    if item.kind == "review_bundle" and decision == "approve":

        async def _no_worker(_ctx: TicketExecutionContext) -> WorkerExecutionResult:
            raise InboxError("Merging runs no worker.")

        dispatcher = SuperAgentDispatcher(repo_path=root, ledger=ledger, worker_fn=_no_worker)
        await dispatcher.integrate_ready_tickets(ticket_ids=item.ticket_ids)
        close_settled_inbox_items(ledger)
        return
    moved = AttentionBudget().resolve_item(ledger, item_id, decision, resolution_note=note)
    if decision == "reject":
        for ticket in moved:
            await asyncio.to_thread(discard_kept_work, root, ledger, ticket)
    close_settled_inbox_items(ledger)


def fix_thread_request(item: InboxItem) -> tuple[str, str]:
    """The title and instructions of a thread that fixes a failed whole check.

    Raises:
        InboxError: The item is not a failed whole check.
    """
    if item.kind != "input_check":
        raise InboxError("Only a failed whole check can be fixed in a thread.", status_code=400)
    log = item.detail.strip()
    if len(log) > _FIX_LOG_CHARS:
        log = "…" + log[-_FIX_LOG_CHARS:]
    instructions = (
        "Every part of an earlier change was merged, but the project's check fails on the "
        f"merged result.\n\n{item.summary}\n\n```\n{log}\n```\n\n"
        "Find the cause, fix it, and run the check again to confirm."
    )
    return "Fix the failing whole check", instructions


def fix_thread_metadata(ledger: TicketLedger, item: InboxItem) -> dict[str, Any]:
    """What the ticket of a fix thread starts with: its check, and the outside-text mark.

    The log in its instructions is what commands printed, which they may have fetched.
    """
    command = failed_check_command(ledger, item)
    return {METADATA_KEY: True, **({CHECK_COMMAND_KEY: command} if command else {})}


def failed_check_command(ledger: TicketLedger, item: InboxItem) -> str:
    """The whole-check command that failed for *item*, or ``""`` when none is recorded.

    A fix thread runs this command as its own check, so its result is verified
    even when the folder has no verify command set.
    """
    for ticket_id in item.ticket_ids:
        try:
            input_id = ledger.get_ticket(ticket_id).parent_input_id
            if not input_id:
                continue
            recorded = ledger.get_input(input_id).metadata.get(INPUT_CHECK_KEY)
        except KeyError:
            continue
        if isinstance(recorded, dict) and str(recorded.get("command") or "").strip():
            return str(recorded["command"]).strip()
    return ""
