"""A turn that stops at a limit says which one, in Studio and in the terminal chat."""

from __future__ import annotations

from typing import TYPE_CHECKING
from unittest.mock import AsyncMock

import pytest

from agent_forge.acp.server import _turn_error
from agent_forge.agent.chat import _emit_turn_end
from agent_forge.agent.chat_output import ReplOutput
from agent_forge.agent.core import react_loop
from agent_forge.agent.early_stop import early_stop_reason
from agent_forge.agent.models import AgentConfig, AgentRun, RunState
from agent_forge.llm.base import LLMResponse, Message, Role, TokenUsage, ToolCall
from agent_forge.tools.base import ToolResult
from tests.unit.test_approvals import _build_shell_registry

if TYPE_CHECKING:
    from pathlib import Path

_REPLY = "I changed one file so far."


async def _run_to_the_limit(tmp_path: Path, config: AgentConfig) -> AgentRun:
    """A run whose model keeps calling a tool until *config* stops it."""
    run = AgentRun(task="Work", repo_path=str(tmp_path), config=config)
    llm = AsyncMock()
    llm.complete = AsyncMock(
        return_value=LLMResponse(
            content=_REPLY,
            tool_calls=[ToolCall(id="c", name="run_shell", arguments={"command": "ls"})],
            usage=TokenUsage(prompt_tokens=90, completion_tokens=10, total_tokens=100),
            model="test",
        )
    )
    shell_tool = AsyncMock()
    shell_tool.execute.return_value = ToolResult(output="ok", exit_code=0)
    return await react_loop(run, llm, _build_shell_registry(shell_tool), AsyncMock())


@pytest.mark.asyncio
@pytest.mark.parametrize(
    ("config", "limit"),
    [
        (AgentConfig(max_iterations=2), "step"),
        (AgentConfig(max_tokens_per_run=50), "token"),
        (AgentConfig(max_tokens_per_run=50, budget_action="pause"), "token"),
        (AgentConfig(max_duration_seconds=1e-9), "time"),
    ],
    ids=["steps", "tokens", "paused", "time"],
)
async def test_both_interfaces_name_the_limit(
    tmp_path: Path, config: AgentConfig, limit: str
) -> None:
    run = await _run_to_the_limit(tmp_path, config)
    title = f"Stopped at agent-forge's {limit} limit for one run"
    lines: list[str] = []

    _emit_turn_end(ReplOutput(output_fn=lines.append), run, stopped=False)
    card = _turn_error(run, [], None, {})

    assert title in lines[-1]
    assert card is not None
    assert (card["code"], card["title"]) == ("budget", title)
    assert "continue" in [action["id"] for action in card["actions"]]


@pytest.mark.parametrize(
    ("state", "error"),
    [
        (RunState.PAUSED, "Paused by the user"),
        (RunState.CANCELLED, "Stopped by the user"),
        (RunState.COMPLETED, None),
        (RunState.FAILED, "Token budget exceeded by the provider"),
    ],
)
def test_other_endings_are_no_limit(tmp_path: Path, state: RunState, error: str | None) -> None:
    run = AgentRun(task="Work", repo_path=str(tmp_path), config=AgentConfig())
    run.state, run.error = state, error
    run.messages.append(Message(role=Role.ASSISTANT, content=_REPLY))

    assert early_stop_reason(run) == ""
