"""A run ends after repeated refusals, and nobody is asked the same thing twice."""

from __future__ import annotations

from typing import TYPE_CHECKING
from unittest.mock import AsyncMock

import pytest

from agent_forge.agent.approvals import ApprovalGate, ApprovalRequest
from agent_forge.agent.core import react_loop
from agent_forge.agent.models import AgentConfig, AgentRun, RunState
from agent_forge.agent.persistence import save_run
from agent_forge.agent.refusals import Refusals
from agent_forge.llm.base import LLMResponse, TokenUsage, ToolCall
from agent_forge.tools.base import ToolResult
from tests.unit.test_approvals import _build_shell_registry

if TYPE_CHECKING:
    from pathlib import Path


def test_one_step_counts_once() -> None:
    refusals = Refusals()
    for name in ("a", "b", "c"):
        refusals.refused("run_shell", {"command": name}, "file_deletion", step=1)
    assert (refusals.in_a_row, refusals.total, refusals.stop_reason()) == (1, 1, "")


def test_three_in_a_row_stop_and_an_approval_starts_over() -> None:
    refusals = Refusals()
    for step in (1, 2):
        refusals.refused("run_shell", {"command": str(step)}, "file_deletion", step=step)
    refusals.approved()
    for step in (3, 4):
        refusals.refused("run_shell", {"command": str(step)}, "file_deletion", step=step)
    assert not refusals.stop_reason()
    refusals.refused("run_shell", {"command": "5"}, "git_push", step=5)
    assert refusals.stop_reason() == (
        "Stopped after 3 refused actions in a row (last: file_deletion, git_push)"
    )


def test_twenty_refusals_stop_however_they_are_spread() -> None:
    refusals = Refusals()
    for step in range(20):
        refusals.refused("run_shell", {"command": str(step)}, "file_deletion", step=step)
        refusals.approved()
    assert "20 refused actions" in refusals.stop_reason()


def test_typed_input_is_asked_each_time() -> None:
    refusals = Refusals()
    refusals.refused("shell_write", {"input": "\n"}, "file_deletion", step=1)
    assert not refusals.earlier("shell_write", {"input": "\n"})


async def _run(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, commands: list[str], gate: ApprovalGate
) -> tuple[AgentRun, AsyncMock]:
    monkeypatch.setattr(
        "agent_forge.agent.core.save_run", lambda run: save_run(run, base_dir=tmp_path)
    )
    monkeypatch.setattr(
        "agent_forge.observability.cost.save_summary", lambda *_: tmp_path / "summary.json"
    )
    shell_tool = AsyncMock()
    shell_tool.execute.return_value = ToolResult(output="ok", exit_code=0)
    sandbox = AsyncMock()
    sandbox.is_alive.return_value = True
    llm = AsyncMock()
    llm.complete.side_effect = [
        *(
            LLMResponse(
                content="",
                tool_calls=[ToolCall(id=f"c{i}", name="run_shell", arguments={"command": command})],
                usage=TokenUsage(1, 1, 2),
                finish_reason="tool_calls",
            )
            for i, command in enumerate(commands)
        ),
        LLMResponse(
            content="Done.", tool_calls=[], usage=TokenUsage(1, 1, 2), finish_reason="stop"
        ),
    ]
    run = AgentRun(task="Clean up", repo_path=str(tmp_path), config=AgentConfig(max_iterations=10))
    registry = _build_shell_registry(shell_tool)
    return await react_loop(run, llm, registry, sandbox, approval_gate=gate), shell_tool


@pytest.mark.asyncio
async def test_the_run_ends_after_three_refusals(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    commands = ["rm a", "rm b", "rm c", "rm d"]

    run, shell_tool = await _run(tmp_path, monkeypatch, commands, ApprovalGate(mode="deny"))

    assert run.state == RunState.TIMEOUT
    assert run.iterations == 3
    assert "3 refused actions in a row" in (run.error or "")
    shell_tool.execute.assert_not_called()


@pytest.mark.asyncio
async def test_a_refused_call_is_not_asked_again(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    asked: list[ApprovalRequest] = []

    async def _refuse(request: ApprovalRequest) -> bool:
        asked.append(request)
        return False

    gate = ApprovalGate(mode="prompt", callback=_refuse)
    run, _ = await _run(tmp_path, monkeypatch, ["rm a", "rm a", "rm a"], gate)

    assert len(asked) == 1
    assert run.state == RunState.TIMEOUT
    assert run.tool_invocations[1].result.metadata["decided_by"] == "policy:already_refused"
