"""The team's view of the queue: who asks, who may answer, who owns what (RFC-018, #876).

The queue itself is :func:`~agent_forge.orchestration.person_queue.person_queue`.
This module adds what several signed-in people need:

- who is asking, taken from their sign-in instead of ``super_agent.person``;
- whether that person may answer an item;
- assigning an item to people, recorded in the ledger with who did it.
"""

from __future__ import annotations

from contextvars import ContextVar
from datetime import UTC, datetime
from typing import TYPE_CHECKING, Any

from agent_forge.orchestration.person_queue import (
    ASSIGNMENT_KEY,
    GROUP_OF_KIND,
    OWNERS_KEY,
    item_tickets,
)
from agent_forge.people import Person, authorize
from agent_forge.shared_approvals import covers

if TYPE_CHECKING:
    from agent_forge.orchestration.super_agent import InboxItem, TicketLedger

#: The category a ceiling must cover to answer an approval from the queue.
#: It lands or releases work, so it reaches outside the workspace.
QUEUE_APPROVAL_CATEGORY = "queue_approval"

MAX_OWNERS = 10
#: Characters that would be read as markup or a path where a name is shown.
_NOT_IN_A_NAME = frozenset("[]<>{}\\/\"'`|")

#: The invited person a request acts for; ``None`` is the owner or the terminal.
asking: ContextVar[Person | None] = ContextVar("agent_forge_asking_person", default=None)


class TeamQueueError(Exception):
    """An item could not be assigned or answered."""

    def __init__(self, message: str, *, status_code: int = 409) -> None:
        super().__init__(message)
        self.status_code = status_code


def asking_name() -> str:
    """Return the name of the signed-in person who asks, or ``""`` for the owner."""
    person = asking.get()
    return person.name if person is not None else ""


def may_answer(person: Person | None, kind: str) -> bool:
    """Return True when *person* may answer an item of *kind*.

    The owner answers everything. An invited person needs a role that drives.
    Only a question needs no more: an approval and a review can land work, so
    they need a ceiling that covers it.
    """
    if person is None:
        return True
    if not authorize(person, "drive"):
        return False
    if GROUP_OF_KIND.get(kind, "approval") == "question":
        return True
    return covers(person.ceiling, QUEUE_APPROVAL_CATEGORY)


def may_assign(person: Person | None) -> bool:
    """Return True when *person* may set who owns an item."""
    return person is None or authorize(person, "drive")


def find_open_item(ledger: TicketLedger, item_id: str) -> InboxItem:
    """Return the open item *item_id*.

    Raises:
        TeamQueueError: No open item has that id.
    """
    for item in ledger.list_inbox(unresolved_only=True):
        if item.item_id == item_id:
            return item
    raise TeamQueueError(f"No open item with id {item_id}.", status_code=404)


def require_may_answer(ledger: TicketLedger, item_id: str, person: Person | None) -> None:
    """Refuse an answer *person* may not give.

    Raises:
        TeamQueueError: With status 403 when the role or the ceiling does not allow it.
    """
    if person is None:
        return
    item = find_open_item(ledger, item_id)
    if not may_answer(person, item.kind):
        msg = f"Your role ({person.role}, up to {person.ceiling}) does not allow answering this."
        raise TeamQueueError(msg, status_code=403)


def assign(
    ledger: TicketLedger, item_id: str, owners: list[str], *, by: Person | None, by_name: str = ""
) -> tuple[str, ...]:
    """Set who owns the open item *item_id*; an empty list gives it back to anyone.

    The owners replace the ones the item had from its issue or its risk lane.
    Each of the item's tickets records who assigned it and when.

    Args:
        ledger: The folder's ticket ledger.
        item_id: The item to assign.
        owners: Names or logins.
        by: The invited person who assigns; ``None`` for the owner.
        by_name: What to record for the owner.

    Raises:
        TeamQueueError: Unknown item, no ticket to carry the owners, a bad list,
            or a person whose role does not drive.
    """
    if by is not None and not authorize(by, "drive"):
        raise TeamQueueError(f"Your role ({by.role}) does not allow assigning.", status_code=403)
    cleaned: list[str] = []
    for owner in owners:
        name = " ".join(str(owner).split()).lstrip("@")
        if name and name.casefold() not in {c.casefold() for c in cleaned}:
            cleaned.append(name)
    if len(cleaned) > MAX_OWNERS or any(len(name) > 60 for name in cleaned):
        raise TeamQueueError(f"Give at most {MAX_OWNERS} names of at most 60 characters.")
    if any(not name.isprintable() or set(name) & _NOT_IN_A_NAME for name in cleaned):
        raise TeamQueueError("A name holds letters, digits, spaces and . _ - only.")
    item = find_open_item(ledger, item_id)
    tickets = item_tickets(ledger, item)
    if not tickets:
        raise TeamQueueError("This item has no ticket, so it cannot be assigned.")
    record: dict[str, Any] = {
        "by": by.name if by is not None else (by_name or "owner"),
        "role": by.role if by is not None else "owner",
        "at": datetime.now(UTC).isoformat(),
    }
    for ticket in tickets:
        ledger.update_ticket_metadata(
            ticket.ticket_id, {OWNERS_KEY: list(cleaned), ASSIGNMENT_KEY: record}
        )
    return tuple(cleaned)


__all__ = [
    "MAX_OWNERS",
    "QUEUE_APPROVAL_CATEGORY",
    "TeamQueueError",
    "asking",
    "asking_name",
    "assign",
    "find_open_item",
    "may_answer",
    "require_may_answer",
]
