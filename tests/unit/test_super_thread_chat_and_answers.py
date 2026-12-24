"""Threads remember their chat (#741), and read-only threads end answered."""

from __future__ import annotations

import asyncio
from typing import TYPE_CHECKING

import pytest

from agent_forge.orchestration.super_agent_store import load_super_ledger
from agent_forge.super_agent.super_thread_state import _outcome_text
from agent_forge.super_agent.super_threads import ThreadService
from agent_forge.super_agent.supervisor import NullSandbox, create_supervisor_registry

from .test_super_threads import _FakeWorkers, _init_repo

if TYPE_CHECKING:
    from pathlib import Path


@pytest.fixture
def repo(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Path:
    monkeypatch.setattr(
        "agent_forge.orchestration.super_agent_store.USER_CONFIG_DIR",
        tmp_path / "user-cfg",
    )
    return _init_repo(tmp_path / "repo")


def test_a_thread_keeps_the_chat_that_started_it(repo: Path) -> None:
    async def scenario() -> None:
        service = ThreadService(dispatch_fn=_FakeWorkers())
        tools = create_supervisor_registry(service, repo, chat_id="sess-chat-1")
        started = await tools.get("start_thread").execute(
            {"title": "Docs", "instructions": "Write README usage."}, NullSandbox()
        )
        assert started.error is None
        await service.wait(repo, timeout_seconds=60)
        [item] = service.list_threads(repo)
        assert item["chat_id"] == "sess-chat-1"
        # A thread from an older Studio has no chat id; Studio folds it as "earlier".
        plain = await service.start_thread(repo, title="Old", instructions="Something else.")
        assert plain["chat_id"] == ""

    asyncio.run(scenario())


@pytest.mark.parametrize("kind", ["research", "review", "investigate"])
def test_a_read_only_thread_ends_answered_with_nothing_to_land(repo: Path, kind: str) -> None:
    async def scenario() -> None:
        service = ThreadService(dispatch_fn=_FakeWorkers())
        item = await service.start_thread(
            repo, title="Test sandbox internet access", instructions="Try curl.", kind=kind
        )
        [done] = await service.wait(repo, ticket_ids=[item["id"]], timeout_seconds=60)
        assert done["status"] == "answered"
        summary = service.list_threads(repo)[0]
        assert summary["status"] == "answered"
        assert summary["merge_blocked"] == ""
        ledger, _ = load_super_ledger(repo)
        assert _outcome_text(ledger.get_ticket(item["id"])).startswith("Answered")

    asyncio.run(scenario())


def test_an_implement_thread_still_ends_ready(repo: Path) -> None:
    async def scenario() -> None:
        service = ThreadService(dispatch_fn=_FakeWorkers())
        item = await service.start_thread(repo, title="Add route", instructions="Add /health.")
        [done] = await service.wait(repo, ticket_ids=[item["id"]], timeout_seconds=60)
        assert done["status"] == "ready"

    asyncio.run(scenario())
