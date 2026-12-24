"""Thread card status and detail for every ticket state (#589).

These pin what ``ThreadService._summary`` shows, so the card logic can be
refactored without changing what Studio displays.
"""

from __future__ import annotations

import asyncio
from typing import Any

import pytest

from agent_forge.orchestration.super_agent import Ticket, TicketState
from agent_forge.super_agent.super_thread_state import (
    _NOT_STARTED_DETAIL,
    _RETRIED_DETAIL,
    _STALE_DETAIL,
    _WORK_LOST_DETAIL,
    _short,
    _ThreadRuntime,
)
from agent_forge.super_agent.super_threads import ThreadService


def _ticket(state: TicketState, **kwargs: Any) -> Ticket:
    return Ticket(parent_input_id="in-1", title="T", goal="G", state=state, **kwargs)


def _service(
    *, runtime: _ThreadRuntime | None = None, ticket: Ticket | None = None
) -> ThreadService:
    svc = ThreadService(dispatch_fn=None)
    if runtime is not None and ticket is not None:
        svc._runtime[ticket.ticket_id] = runtime
    return svc


async def _live_runtime() -> _ThreadRuntime:
    rt = _ThreadRuntime()
    rt.task = asyncio.create_task(asyncio.sleep(10))
    return rt


@pytest.mark.parametrize(
    ("state", "status"),
    [
        (TicketState.BLOCKED_ON_HUMAN, "needs_you"),
        (TicketState.READY_FOR_REVIEW, "ready"),
        (TicketState.CONFLICT, "conflict"),
        (TicketState.FAILED, "failed"),
        (TicketState.CANCELLED, "cancelled"),
    ],
)
def test_settled_states_map_directly(state: TicketState, status: str) -> None:
    card = _service()._summary(_ticket(state, verification_summary="Summary."))
    assert card["status"] == status
    assert card["detail"] == "Summary."
    assert card["live"] is False


@pytest.mark.parametrize("state", [TicketState.DISPATCHED, TicketState.VERIFYING])
def test_running_without_a_live_task_is_failed_as_stale(state: TicketState) -> None:
    card = _service()._summary(_ticket(state))
    assert card["status"] == "failed"
    assert card["detail"] == _short(_STALE_DETAIL, 240)


async def test_running_with_a_live_task() -> None:
    ticket = _ticket(TicketState.DISPATCHED)
    rt = await _live_runtime()
    rt.current_step = "shell pytest -q"
    rt.steps = 3
    rt.usage_by_run = {"r1": (100, 0.0012345678)}
    try:
        card = _service(runtime=rt, ticket=ticket)._summary(ticket)
    finally:
        rt.task.cancel()  # type: ignore[union-attr]
    assert card["status"] == "running"
    assert card["live"] is True
    assert card["current_step"] == "shell pytest -q"
    assert card["steps"] == 3
    assert card["tokens"] == 100
    assert card["cost_usd"] == 0.001235


def test_no_runtime_fields_are_zero() -> None:
    card = _service()._summary(_ticket(TicketState.READY_FOR_REVIEW))
    assert {
        k: card[k] for k in ("current_step", "steps", "tokens", "cost_usd", "queued_notes")
    } == {
        "current_step": "",
        "steps": 0,
        "tokens": 0,
        "cost_usd": 0.0,
        "queued_notes": 0,
    }
    assert card["started_at"] is None
    assert card["finished_at"] is None


def test_current_step_hidden_once_not_running() -> None:
    ticket = _ticket(TicketState.READY_FOR_REVIEW)
    rt = _ThreadRuntime(current_step="old step")
    assert _service(runtime=rt, ticket=ticket)._summary(ticket)["current_step"] == ""
    rt.merging = True
    card = _service(runtime=rt, ticket=ticket)._summary(ticket)
    assert card["current_step"] == "old step"
    assert card["live"] is True


def test_retried_failure_reads_as_cancelled() -> None:
    ticket = _ticket(TicketState.FAILED, blocked_reason="boom")
    svc = _service()
    svc._retried.add(ticket.ticket_id)
    card = svc._summary(ticket)
    assert card["status"] == "cancelled"
    assert card["detail"] == _short(_RETRIED_DETAIL, 240)
    assert card["error"] is None


@pytest.mark.parametrize(("partial", "kept"), [(True, True), (False, False)])
def test_stopped_on_limit(partial: bool, kept: bool) -> None:
    ticket = _ticket(
        TicketState.FAILED,
        blocked_reason="40 steps",
        branch="agent-forge/thread-1",
        metadata={"stopped_on_limit": True, "partial_commit": partial},
    )
    detail = _service()._summary(ticket)["detail"]
    assert detail.startswith("Stopped at agent-forge's per-run limit (40 steps).")
    assert ("committed on agent-forge/thread-1" in detail) is kept
    assert detail.endswith("Continue to pick up where it stopped.")


def test_failed_card_carries_an_error_card() -> None:
    card = _service()._summary(_ticket(TicketState.FAILED, blocked_reason="credit balance too low"))
    assert card["error"] is not None
    assert card["error"]["code"]


def test_failed_with_the_runtime_error() -> None:
    ticket = _ticket(TicketState.FAILED)
    rt = _ThreadRuntime(error="Connection refused")
    assert _service(runtime=rt, ticket=ticket)._summary(ticket)["error"] is not None


def test_failed_without_a_cause_has_no_error_card() -> None:
    assert _service()._summary(_ticket(TicketState.FAILED))["error"] is None


@pytest.mark.parametrize(
    ("kwargs", "expected"),
    [
        ({"metadata": {"commit_sha": "abc"}}, _WORK_LOST_DETAIL),
        ({}, _NOT_STARTED_DETAIL),
    ],
)
def test_queued_with_nothing_to_pick_it_up(kwargs: dict[str, Any], expected: str) -> None:
    card = _service()._summary(_ticket(TicketState.ADMITTED, **kwargs))
    assert card["status"] == "needs_you"
    assert card["detail"] == _short(expected, 240)


def test_queued_with_a_blocked_reason() -> None:
    card = _service()._summary(_ticket(TicketState.TRIAGED, blocked_reason="Base moved"))
    assert card["status"] == "needs_you"
    assert card["detail"] == "Base moved. Choose Let it run to redo it on your current branch."


def test_old_integrate_wording_is_updated() -> None:
    ticket = _ticket(
        TicketState.READY_FOR_REVIEW, verification_summary="Check before you integrate it."
    )
    assert _service()._summary(ticket)["detail"] == "Check before you merge it."


@pytest.mark.parametrize(
    ("reason", "checked", "unchecked"),
    [("", False, False), ("unverified", False, True), ("passed", True, False)],
)
def test_checked_flags(reason: str, checked: bool, unchecked: bool) -> None:
    ticket = _ticket(TicketState.READY_FOR_REVIEW, metadata={"verification_reason": reason})
    card = _service()._summary(ticket)
    assert (card["checked"], card["unchecked"]) == (checked, unchecked)


@pytest.mark.parametrize(
    ("landed", "no_change", "has_diff"),
    [("merged", False, True), ("no_changes", True, False), ("applied", False, False)],
)
def test_merged_cards(landed: str, no_change: bool, has_diff: bool) -> None:
    ticket = _ticket(TicketState.INTEGRATED, metadata={"integration_status": landed})
    card = _service()._summary(ticket)
    assert card["status"] == "merged"
    assert card["landed"] == landed
    assert card["no_change"] is no_change
    assert card["has_diff"] is has_diff
    assert card["needs_pull"] is False


def test_pr_merged_on_github_needs_a_pull() -> None:
    ticket = _ticket(
        TicketState.INTEGRATED,
        branch="b",
        metadata={
            "integration_status": "pr_merged",
            "pr_url": "https://github.com/a/b/pull/1",
            "merged_revision": "abc",
        },
    )
    card = _service()._summary(ticket)
    assert card["needs_pull"] is True
    assert card["pr_state"] == "open"
    assert card["has_diff"] is True


def test_integration_note_only_for_ready_or_merged() -> None:
    note = {"note": "merged cleanly"}
    for state, shown in ((TicketState.READY_FOR_REVIEW, True), (TicketState.FAILED, False)):
        ticket = _ticket(state)
        rt = _ThreadRuntime(integration=note)
        card = _service(runtime=rt, ticket=ticket)._summary(ticket)
        assert (card["integration"] == note) is shown


async def test_failed_step_without_stderr_shows_exit_code() -> None:
    """A failed command with no stderr reads "exit code N", not "None"."""
    from agent_forge.orchestration.events import Event, EventType

    rt = _ThreadRuntime()
    svc = ThreadService(dispatch_fn=None)
    svc._runtime["t1"] = rt
    data = {"tool_name": "run_shell", "exit_code": 2, "error": None, "has_error": True}
    await svc._on_event("t1", Event(type=EventType.TOOL_COMPLETED, run_id="r1", data=data))
    assert rt.activity[-1].text == "run_shell failed: exit code 2"
