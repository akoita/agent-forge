"""Super-Agent thread kinds: commands go to investigate threads, not read-only ones."""

from __future__ import annotations

import asyncio
from typing import TYPE_CHECKING, Any
from unittest.mock import AsyncMock, MagicMock

from agent_forge.orchestration.super_agent_work import _worker_scope
from agent_forge.super_agent.supervisor import (
    NullSandbox,
    build_supervisor_prompt,
    create_supervisor_registry,
)

if TYPE_CHECKING:
    from pathlib import Path


def test_start_thread_offers_the_investigate_kind(tmp_path: Path) -> None:
    tools = create_supervisor_registry(MagicMock(), tmp_path)
    kind = tools.get("start_thread").parameters["properties"]["kind"]
    assert "investigate" in kind["enum"]
    assert "cannot run commands" in kind["description"]


def test_start_thread_passes_investigate_to_the_service(tmp_path: Path) -> None:
    service = MagicMock()
    service.start_thread = AsyncMock(
        return_value={"id": "t1", "status": "running", "title": "Check network"}
    )
    tools = create_supervisor_registry(service, tmp_path)
    args: dict[str, Any] = {
        "title": "Check network",
        "instructions": "Run curl and report the exit code.",
        "kind": "investigate",
    }
    result = asyncio.run(tools.get("start_thread").execute(args, NullSandbox()))
    assert result.error is None
    assert service.start_thread.await_args.kwargs["kind"] == "investigate"


def test_prompt_sends_commands_to_investigate_threads(tmp_path: Path) -> None:
    prompt = build_supervisor_prompt(tmp_path)
    assert 'Use "investigate"' in prompt
    assert "cannot run any command" in prompt


def test_read_only_worker_is_told_it_has_no_shell() -> None:
    scope = _worker_scope(is_read_only=True, is_investigation=False, thread_network="off")
    assert "You have no shell" in scope
    assert "investigate thread" in scope
    assert "Never present results of commands you did not run" in scope
