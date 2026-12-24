"""Queued threads, restarts and what threads cost: the leftovers of the third dogfood run (#770)."""

from __future__ import annotations

import asyncio
from typing import TYPE_CHECKING, Any

import pytest

from agent_forge.orchestration.super_agent_store import load_super_ledger
from agent_forge.super_agent.super_threads import ThreadError, ThreadService
from agent_forge.super_agent.supervisor import NullSandbox, create_supervisor_registry

from .test_super_threads import _FakeWorkers, _settle, _small_budget, _ticket, repo  # noqa: F401

if TYPE_CHECKING:
    from pathlib import Path


async def _three(service: ThreadService, root: Path) -> list[dict[str, Any]]:
    """Two threads that run and fill the budget, and one that queues."""
    items = [
        await service.start_thread(root, title=name, instructions=f"Do {name}.")
        for name in ("One", "Two", "Three")
    ]
    assert (items[2]["status"], items[2]["waits_for_budget"]) == ("queued", True)
    return items


def _service(workers: _FakeWorkers) -> ThreadService:
    cfg = _small_budget()
    return ThreadService(dispatch_fn=workers, config_loader=lambda: cfg)


async def test_the_super_agent_starts_a_queued_thread_in_place(repo: Path) -> None:  # noqa: F811
    workers = _FakeWorkers(hold=True)
    service = _service(workers)
    first, _second, third = await _three(service, repo)
    tool = create_supervisor_registry(service, repo).get("start_queued_thread")
    assert tool.requires_approval
    assert "Three" in tool.approval_summary({"thread_id": third["id"]})

    done = await tool.execute({"thread_id": third["id"]}, NullSandbox())
    assert not done.error
    now = {t["id"]: t for t in service.list_threads(repo)}
    assert len(now) == 3
    assert now[third["id"]]["live"]
    refused = await tool.execute({"thread_id": first["id"]}, NullSandbox())
    assert "queued" in (refused.error or "")
    workers.gate.set()
    assert (await _settle(service, repo, third["id"]))["status"] == "ready"


async def test_it_cannot_start_a_thread_that_waits_for_the_users_answer(repo: Path) -> None:  # noqa: F811
    service = ThreadService(dispatch_fn=_FakeWorkers(outcome="blocked"))
    item = await service.start_thread(repo, title="One", instructions="Do one.")
    assert (await _settle(service, repo, item["id"]))["status"] == "needs_you"
    with pytest.raises(ThreadError, match="queued"):
        await service.start_queued_thread(repo, item["id"])


async def test_a_note_to_a_queued_thread_waits_with_it(repo: Path) -> None:  # noqa: F811
    workers = _FakeWorkers(hold=True)
    service = _service(workers)
    *_running, third = await _three(service, repo)
    sent = await service.message_thread(repo, third["id"], "Keep it short.", by_user=False)
    assert (sent["outcome"], sent["status"]) == ("waiting", "queued")
    workers.gate.set()
    assert (await _settle(service, repo, third["id"]))["status"] == "ready"
    assert _ticket(repo, third["id"]).metadata["follow_ups"] == ["Keep it short."]
    assert len(workers.calls) == 3


async def test_a_thread_queued_before_a_restart_waits_for_the_user(repo: Path) -> None:  # noqa: F811
    workers = _FakeWorkers(hold=True)
    before = _service(workers)
    *_running, third = await _three(before, repo)
    await before.aclose()

    after = _FakeWorkers()
    service = _service(after)
    left = next(t for t in service.list_threads(repo) if t["id"] == third["id"])
    assert (left["status"], left["waits_for_budget"]) == ("needs_you", False)
    assert left["detail"] == "Not running. Choose Let it run to start it."

    fresh = await service.start_thread(repo, title="New", instructions="Do new.")
    await _settle(service, repo, fresh["id"])
    await asyncio.sleep(0.05)
    assert len(after.calls) == 1  # the old thread did not start by surprise
    await service.approve_thread(repo, third["id"])
    assert (await _settle(service, repo, third["id"]))["status"] == "ready"


async def test_what_a_thread_cost_outlasts_a_restart(repo: Path) -> None:  # noqa: F811
    service = ThreadService(dispatch_fn=_FakeWorkers())
    item = await service.start_thread(repo, title="One", instructions="Do one.")
    await _settle(service, repo, item["id"])
    load_super_ledger(repo)[0].update_ticket_metadata(
        item["id"],
        {"usage_prompt_tokens": 900, "usage_completion_tokens": 100, "usage_cost_usd": 0.02},
    )
    seen = ThreadService(dispatch_fn=_FakeWorkers()).list_threads(repo)[0]
    assert (seen["tokens"], seen["cost_usd"]) == (1000, 0.02)
