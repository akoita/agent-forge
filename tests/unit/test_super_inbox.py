"""Tests for the Super-Agent's Needs you list in Studio (#564)."""

from __future__ import annotations

import asyncio
from typing import TYPE_CHECKING

import pytest

from agent_forge.orchestration.super_agent import (
    AttentionBudget,
    ProjectInput,
    Ticket,
    TicketLedger,
    TicketState,
)
from agent_forge.orchestration.super_agent_store import close_settled_inbox_items
from agent_forge.super_agent.super_inbox import (
    InboxError,
    failed_check_command,
    find_item,
    fix_thread_request,
    inbox_view,
    resolve_item,
)

if TYPE_CHECKING:
    from pathlib import Path


def _ledger(tmp_path: Path, *tickets: tuple[str, TicketState]) -> TicketLedger:
    ledger = TicketLedger(tmp_path / "ledger")
    p_in = ledger.record_input(ProjectInput(source="cli", raw_text="x", repo_path="."))
    for tid, state in tickets:
        ledger.add_ticket(
            Ticket(
                ticket_id=tid,
                parent_input_id=p_in.input_id,
                title=f"Title of {tid}",
                goal=tid,
                state=state,
            )
        )
    return ledger


def test_items_a_thread_card_already_asks_are_left_to_the_card(tmp_path: Path) -> None:
    ledger = _ledger(
        tmp_path,
        ("tkt-thread", TicketState.BLOCKED_ON_HUMAN),
        ("tkt-cli", TicketState.BLOCKED_ON_HUMAN),
    )
    budget = AttentionBudget()
    budget.enqueue_escalation(ledger, kind="approval", ticket_ids=["tkt-thread"], summary="a")
    cli = budget.enqueue_escalation(ledger, kind="approval", ticket_ids=["tkt-cli"], summary="b")

    items = inbox_view(ledger, [{"id": "tkt-thread"}])

    assert [i["item_id"] for i in items] == [cli.item_id]
    assert items[0]["tickets"] == [
        {
            "id": "tkt-cli",
            "title": "Title of tkt-cli",
            "state": "blocked_on_human",
            "thread": False,
        }
    ]


def test_a_failed_whole_check_stays_until_the_user_answers(tmp_path: Path) -> None:
    ledger = _ledger(tmp_path, ("tkt-a", TicketState.INTEGRATED), ("tkt-b", TicketState.INTEGRATED))
    item = AttentionBudget().enqueue_escalation(
        ledger,
        kind="input_check",
        ticket_ids=["tkt-a", "tkt-b"],
        summary="All 2 tickets merged, but the whole check failed on the merged result",
        detail="FAILED tests/test_calc.py::test_total",
    )

    # Merged tickets would settle any other item; a failed check still needs the user.
    assert close_settled_inbox_items(ledger) == []
    items = inbox_view(ledger, [{"id": "tkt-a"}, {"id": "tkt-b"}])
    assert [i["kind"] for i in items] == ["input_check"]
    assert all(t["thread"] for t in items[0]["tickets"])

    title, instructions = fix_thread_request(find_item(ledger, item.item_id))
    assert title == "Fix the failing whole check"
    assert "FAILED tests/test_calc.py::test_total" in instructions
    assert "run the check again" in instructions


def test_only_a_failed_check_starts_a_fix_thread(tmp_path: Path) -> None:
    ledger = _ledger(tmp_path, ("tkt-a", TicketState.BLOCKED_ON_HUMAN))
    item = AttentionBudget().enqueue_escalation(
        ledger, kind="conflict", ticket_ids=["tkt-a"], summary="conflict"
    )
    with pytest.raises(InboxError):
        fix_thread_request(find_item(ledger, item.item_id))


def test_rejecting_cancels_the_waiting_ticket_and_closes_the_item(tmp_path: Path) -> None:
    ledger = _ledger(tmp_path, ("tkt-a", TicketState.BLOCKED_ON_HUMAN))
    item = AttentionBudget().enqueue_escalation(
        ledger, kind="conflict", ticket_ids=["tkt-a"], summary="merge conflict on app.py"
    )

    asyncio.run(resolve_item(tmp_path, ledger, item.item_id, "reject", note="from Studio"))

    assert ledger.get_ticket("tkt-a").state == TicketState.CANCELLED
    assert inbox_view(ledger, []) == []
    with pytest.raises(InboxError):
        find_item(ledger, item.item_id)


def test_an_unknown_item_is_not_found(tmp_path: Path) -> None:
    ledger = _ledger(tmp_path)
    with pytest.raises(InboxError) as err:
        find_item(ledger, "ibx-missing")
    assert err.value.status_code == 404


def test_a_fix_thread_reruns_the_command_that_failed(tmp_path: Path) -> None:
    ledger = _ledger(tmp_path, ("tkt-a", TicketState.INTEGRATED))
    item = AttentionBudget().enqueue_escalation(
        ledger, kind="input_check", ticket_ids=["tkt-a"], summary="whole check failed"
    )
    assert failed_check_command(ledger, item) == ""

    input_id = ledger.get_ticket("tkt-a").parent_input_id
    assert input_id
    ledger.update_input_metadata(
        input_id, {"input_check": {"passed": False, "command": " make check "}}
    )

    assert failed_check_command(ledger, item) == "make check"


def test_finished_thread_work_is_left_to_the_thread_card(tmp_path: Path) -> None:
    ledger = _ledger(tmp_path, ("tkt-thread", TicketState.READY_FOR_REVIEW))
    AttentionBudget().enqueue_escalation(
        ledger, kind="review_bundle", ticket_ids=["tkt-thread"], summary="1 ready"
    )

    assert inbox_view(ledger, [{"id": "tkt-thread"}]) == []
    assert [i["kind"] for i in inbox_view(ledger, [])] == ["review_bundle"]
