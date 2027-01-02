"""A run ends after repeated refusals, and nobody is asked the same thing twice."""

from __future__ import annotations

from typing import TYPE_CHECKING
from unittest.mock import AsyncMock

import pytest

from agent_forge.acp.server import _turn_error
from agent_forge.agent.access import AccessAnswer, access_gate
from agent_forge.agent.approvals import ApprovalGate, ApprovalRequest
from agent_forge.agent.chat import _emit_turn_end
from agent_forge.agent.chat_output import ReplOutput
from agent_forge.agent.code_mode import HostToolBridge
from agent_forge.agent.core import react_loop
from agent_forge.agent.journal import RunJournal
from agent_forge.agent.models import AgentConfig, AgentRun, RunState
from agent_forge.agent.persistence import save_run
from agent_forge.agent.refusals import (
    CHILD_COUNT_KEY,
    CHILD_STOP_KEY,
    LAST_CHANCE_NOTE,
    Refusals,
    refusal_stop,
)
from agent_forge.agent.tool_execution import _execute_parallel_read_only_batch
from agent_forge.error_catalog import describe_error
from agent_forge.llm.base import LLMResponse, Message, Role, TokenUsage, ToolCall
from agent_forge.tools.base import ToolResult
from tests.unit.test_approvals import _build_shell_registry

if TYPE_CHECKING:
    from pathlib import Path


def test_one_step_counts_once() -> None:
    refusals = Refusals()
    for _ in range(3):
        refusals.refused("file_deletion", step=1)
    assert (refusals.in_a_row, refusals.total, refusals.stop_reason()) == (1, 1, "")


def test_three_in_a_row_stop_and_an_approval_starts_over() -> None:
    refusals = Refusals()
    for step in (1, 2):
        refusals.refused("file_deletion", step=step)
    refusals.approved()
    for step in (3, 4):
        refusals.refused("file_deletion", step=step)
    assert not refusals.stop_reason()
    refusals.refused("git_push", step=5)
    assert refusals.stop_reason() == (
        "Stopped after 3 refused actions in a row (last: file_deletion, git_push). "
        "Send a message to go on."
    )


def test_twenty_refusals_stop_however_they_are_spread() -> None:
    refusals = Refusals()
    for step in range(20):
        refusals.refused("file_deletion", step=step)
        refusals.approved()
    assert "20 refused actions" in refusals.stop_reason()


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
async def test_the_second_refusal_says_one_more_ends_the_run(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    run, _ = await _run(tmp_path, monkeypatch, ["rm a", "rm b"], ApprovalGate(mode="deny"))

    errors = [invocation.result.error or "" for invocation in run.tool_invocations]
    assert LAST_CHANCE_NOTE not in errors[0]
    assert LAST_CHANCE_NOTE in errors[1]


@pytest.mark.asyncio
async def test_only_a_persons_answer_starts_the_count_over(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    asked: list[str] = []

    async def _refuse(request: ApprovalRequest) -> AccessAnswer:
        asked.append(request.arguments["command"])
        return AccessAnswer(approved=False)

    gate = access_gate(
        _refuse,
        level=lambda: "auto",
        work_dir=str(tmp_path),
        reversible=True,
        categories={"git_reset_hard"},
        patterns=[],
    )
    commands = [
        "git push --force",
        "rm old",  # allowed by the level
        "git push -f",
        "git reset --hard",  # allowed by an earlier "always allow"
        "git push --force origin main",
    ]

    run, shell_tool = await _run(tmp_path, monkeypatch, commands, gate)

    assert len(asked) == 3
    assert shell_tool.execute.call_count == 2
    assert run.state == RunState.TIMEOUT
    assert refusal_stop(run)


@pytest.mark.asyncio
async def test_a_persons_yes_is_not_marked_as_a_rule() -> None:
    async def _allow(request: ApprovalRequest) -> AccessAnswer:
        return AccessAnswer(approved=True)

    gate = access_gate(
        _allow,
        level=lambda: "boundary",
        work_dir=".",
        reversible=False,
        categories=set(),
        patterns=[],
    )

    _, decision = await gate.evaluate("run_shell", {"command": "git push --force"})

    assert decision is not None
    assert (decision.approved, decision.by_rule) == (True, False)


def test_the_stop_has_its_own_error_card() -> None:
    refusals = Refusals()
    for step in range(3):
        refusals.refused("git_push", step=step)

    assert describe_error(refusals.stop_reason()).code == "refused_actions"


def _stopped_run(tmp_path: Path) -> AgentRun:
    run = AgentRun(task="Clean up", repo_path=str(tmp_path), config=AgentConfig())
    for step in range(3):
        run.refusals.refused("git_push", step=step)
    run.state, run.error = RunState.TIMEOUT, run.refusals.stop_reason()
    run.messages.append(Message(role=Role.ASSISTANT, content="I will try to push."))
    return run


def test_studio_shows_why_the_turn_stopped(tmp_path: Path) -> None:
    error = _turn_error(_stopped_run(tmp_path), [], None, {})

    assert error is not None
    assert error["code"] == "refused_actions"
    assert "3 refused actions in a row" in str(error)


def test_the_terminal_chat_shows_why_after_the_reply(tmp_path: Path) -> None:
    lines: list[str] = []
    coordinator = ReplOutput(output_fn=lines.append)

    _emit_turn_end(coordinator, _stopped_run(tmp_path), stopped=False)

    assert lines[0] == "I will try to push."
    assert "3 refused actions in a row" in lines[1]


@pytest.mark.asyncio
async def test_each_refused_call_of_a_script_counts(tmp_path: Path) -> None:
    shell_tool = AsyncMock()
    shell_tool.execute.return_value = ToolResult(output="ok", exit_code=0)
    run = AgentRun(task="Clean up", repo_path=str(tmp_path), config=AgentConfig())
    bridge = HostToolBridge(
        _build_shell_registry(shell_tool),
        run=run,
        sandbox=AsyncMock(),
        journal=RunJournal(run.id, base_dir=tmp_path),
        approval_gate=ApprovalGate(mode="deny"),
    )

    results = [
        await bridge.invoke("run_shell", {"command": command}, parent_call_id="c", seq=seq)
        for seq, command in enumerate(["rm a", "rm b", "rm c", "ls"])
    ]

    assert LAST_CHANCE_NOTE in (results[1].error or "")
    assert run.refusals.total == 3
    # Once the limit is reached the script's later calls do not run.
    assert results[3].error == run.refusals.stop_reason()
    shell_tool.execute.assert_not_called()


@pytest.mark.asyncio
async def test_a_refusal_outside_a_script_counts_inside_it(tmp_path: Path) -> None:
    run = AgentRun(task="Clean up", repo_path=str(tmp_path), config=AgentConfig())
    for step in (1, 2):
        run.refusals.refused("file_deletion", step=step)
    bridge = HostToolBridge(
        _build_shell_registry(AsyncMock()),
        run=run,
        sandbox=AsyncMock(),
        journal=RunJournal(run.id, base_dir=tmp_path),
        approval_gate=ApprovalGate(mode="deny"),
    )

    await bridge.invoke("run_shell", {"command": "rm a"}, parent_call_id="c", seq=0)

    assert "3 refused actions in a row" in run.refusals.stop_reason()


def test_refusals_of_several_subagents_add_up_in_their_parent() -> None:
    refusals = Refusals()
    for _ in range(9):
        refusals.inherit(ToolResult(output="", metadata={CHILD_STOP_KEY: "", CHILD_COUNT_KEY: 2}))
    assert not refusals.stop_reason()
    assert refusals.in_a_row == 0

    refusals.inherit(ToolResult(output="", metadata={CHILD_STOP_KEY: "", CHILD_COUNT_KEY: 2}))

    assert "20 refused actions in this run" in refusals.stop_reason()
    assert "in a subagent" in refusals.stop_reason()


@pytest.mark.parametrize(
    ("child_stop", "stops"), [("Stopped after 3 refused actions in a row.", True), ("", False)]
)
def test_a_subagent_stopped_for_refusals_stops_its_parent(child_stop: str, stops: bool) -> None:
    refusals = Refusals()

    refusals.inherit(ToolResult(output="", metadata={CHILD_STOP_KEY: child_stop}))

    assert bool(refusals.stop_reason()) is stops
    assert (child_stop in refusals.stop_reason()) is True


@pytest.mark.asyncio
async def test_a_subagent_run_beside_another_call_still_stops_its_parent(tmp_path: Path) -> None:
    stopped = "Stopped after 3 refused actions in a row."
    tool = AsyncMock()
    tool.execute.return_value = ToolResult(output="", metadata={CHILD_STOP_KEY: stopped})
    run = AgentRun(task="Look around", repo_path=str(tmp_path), config=AgentConfig())
    calls = [ToolCall(id=f"c{i}", name="run_shell", arguments={}) for i in range(2)]

    await _execute_parallel_read_only_batch(
        run,
        _build_shell_registry(tool),
        AsyncMock(),
        [(i, call, call.id) for i, call in enumerate(calls)],
        set(),
        {},
        journal=RunJournal(run.id, base_dir=tmp_path),
        event_bus=None,
        on_checkpoint=None,
    )

    assert stopped in run.refusals.stop_reason()


def test_a_subagents_stop_is_described_as_a_stop_for_refusals() -> None:
    refusals = Refusals()
    refusals.inherit(
        ToolResult(
            output="", metadata={CHILD_STOP_KEY: "Stopped after 3 refused actions in a row."}
        )
    )

    info = describe_error(refusals.stop_reason())

    assert info.title == "Stopped after refused actions"
    assert info.actions == []


@pytest.mark.asyncio
async def test_later_calls_of_the_same_step_do_not_run_after_the_stop(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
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
    llm.complete.return_value = LLMResponse(
        content="",
        tool_calls=[
            ToolCall(id=f"c{i}", name="run_shell", arguments={"command": command})
            for i, command in enumerate(["rm a", "rm b", "rm c", "ls"])
        ],
        usage=TokenUsage(1, 1, 2),
        finish_reason="tool_calls",
    )
    run = AgentRun(task="Clean up", repo_path=str(tmp_path), config=AgentConfig())
    # Each call is its own refused step only across steps, so count two first.
    run.refusals.refused("file_deletion", step=-2)
    run.refusals.refused("file_deletion", step=-1)

    run = await react_loop(
        run,
        llm,
        _build_shell_registry(shell_tool),
        sandbox,
        approval_gate=ApprovalGate(mode="deny"),
    )

    shell_tool.execute.assert_not_called()
    answers = {m.tool_call_id: m.content for m in run.messages if m.role == Role.TOOL}
    assert set(answers) == {"c0", "c1", "c2", "c3"}
    assert "Not run. Stopped after 3 refused actions" in answers["c3"]
