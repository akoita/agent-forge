"""One queue per person: what the Super-Agent waits on, and who it waits on (#842).

The queue is a view of the ledger's unresolved inbox items, so an item appears
once and leaves the queue as soon as it is answered. Each item falls in one of
three groups (an approval, a review or a question) and names its owners:

- ``owners`` in the input's metadata, such as the assignees of an issue the
  intake read (#840);
- ``owners`` in a ticket's metadata, such as the owners of the risk-lane rule
  that routed it (#841);
- owners someone assigned by hand, which replace the others (#876).

An item with no owner is for anyone. The terminal and Studio both read the
queue through :func:`person_queue`.
"""

from __future__ import annotations

from dataclasses import dataclass, field
from typing import TYPE_CHECKING, Literal

if TYPE_CHECKING:
    from collections.abc import Iterable

    from agent_forge.config import ForgeConfig
    from agent_forge.orchestration.super_agent import InboxItem, Ticket, TicketLedger

QueueGroup = Literal["approval", "review", "question"]

OWNERS_KEY = "owners"
"""Input and ticket metadata: the people who answer for this work."""

ASSIGNMENT_KEY = "owners_assigned"
"""Ticket metadata: who set the owners by hand, and when (#876). Then they replace the others."""

GROUP_OF_KIND: dict[str, QueueGroup] = {
    "approval": "approval",
    "budget": "approval",
    "clarification": "question",
    "review_bundle": "review",
    "conflict": "review",
    "input_check": "review",
}


@dataclass(frozen=True)
class QueueEntry:
    """One open decision, its group, its owners and its tickets."""

    item: InboxItem
    group: QueueGroup
    owners: tuple[str, ...]
    tickets: tuple[Ticket, ...] = field(default_factory=tuple)

    def is_for(self, person: str) -> bool:
        """Return True when *person* owns this entry, or nobody does."""
        return not self.owners or _same_person(person, self.owners)


def _same_person(person: str, owners: Iterable[str]) -> bool:
    wanted = person.strip().lstrip("@").casefold()
    return any(owner.strip().lstrip("@").casefold() == wanted for owner in owners)


def _add(owners: list[str], values: object) -> None:
    if not isinstance(values, list | tuple):
        return
    for value in values:
        text = str(value).strip()
        if text and not _same_person(text, owners):
            owners.append(text)


def item_owners(ledger: TicketLedger, item: InboxItem) -> tuple[str, ...]:
    """Return the owners of *item*: those of its tickets and of their inputs, in order."""
    owners: list[str] = []
    tickets = item_tickets(ledger, item)
    if any(ticket.metadata.get(ASSIGNMENT_KEY) for ticket in tickets):
        # Someone assigned the item: their choice replaces the issue's and the lane's.
        for ticket in tickets:
            if ticket.metadata.get(ASSIGNMENT_KEY):
                _add(owners, ticket.metadata.get(OWNERS_KEY))
        return tuple(owners)
    for ticket in tickets:
        _add(owners, ticket.metadata.get(OWNERS_KEY))
        try:
            _add(owners, ledger.get_input(ticket.parent_input_id).metadata.get(OWNERS_KEY))
        except KeyError:
            continue
    return tuple(owners)


def item_tickets(ledger: TicketLedger, item: InboxItem) -> tuple[Ticket, ...]:
    """Return the tickets of *item* that the ledger still has."""
    tickets: list[Ticket] = []
    for ticket_id in item.ticket_ids:
        try:
            tickets.append(ledger.get_ticket(ticket_id))
        except KeyError:
            continue
    return tuple(tickets)


def person_queue(ledger: TicketLedger, person: str = "") -> list[QueueEntry]:
    """Return the open decisions for *person*, oldest first; all of them without a person.

    Args:
        ledger: The folder's ticket ledger.
        person: A name or login, compared without case and a leading ``@``.
    """
    entries = [
        QueueEntry(
            item=item,
            group=GROUP_OF_KIND.get(item.kind, "approval"),
            owners=item_owners(ledger, item),
            tickets=item_tickets(ledger, item),
        )
        for item in ledger.list_inbox(unresolved_only=True)
    ]
    if person.strip():
        entries = [entry for entry in entries if entry.is_for(person)]
    return entries


def current_person(config: ForgeConfig) -> str:
    """Return who is asking: ``super_agent.person``, or ``""`` when it is not set."""
    return config.super_agent.person.strip()


__all__ = [
    "ASSIGNMENT_KEY",
    "GROUP_OF_KIND",
    "OWNERS_KEY",
    "QueueEntry",
    "QueueGroup",
    "current_person",
    "item_owners",
    "item_tickets",
    "person_queue",
]
