"""After outside text is read, a request that sends data out goes to a person."""

from __future__ import annotations

from types import SimpleNamespace
from typing import TYPE_CHECKING, Any
from unittest.mock import AsyncMock

import pytest

from agent_forge.agent.access import AccessAnswer, access_gate
from agent_forge.agent.approvals import ApprovalGate, ApprovalRequest, asks_after_outside_text
from agent_forge.agent.core import react_loop
from agent_forge.agent.models import AgentConfig, AgentRun
from agent_forge.agent.persistence import load_run, save_run
from agent_forge.agent.session import DevSession
from agent_forge.llm.base import LLMResponse, TokenUsage, ToolCall
from agent_forge.llm.capabilities import ProviderCapabilities
from agent_forge.outside_text import (
    has_outside_text,
    judging_after,
    mark_outside_text,
    note_tool_result,
)
from agent_forge.tools.base import ToolDefinition, ToolResult
from agent_forge.tools.code_mode import ExecuteCodeTool
from agent_forge.tools.run_shell import RunShellTool
from agent_forge.tools.terminal import (
    ShellCancelTool,
    ShellPollTool,
    ShellStartTool,
    ShellWriteTool,
)
from tests.unit.test_approvals import _build_shell_registry

if TYPE_CHECKING:
    from pathlib import Path


async def _decide(gate: ApprovalGate, command: str, *, after: bool) -> tuple[Any, Any]:
    with judging_after(after):
        return await gate.evaluate("run_shell", {"command": command})


def _full_access(asked: list[ApprovalRequest], *, answer: bool) -> ApprovalGate:
    async def _ask(request: ApprovalRequest) -> AccessAnswer:
        asked.append(request)
        return AccessAnswer(approved=answer)

    return access_gate(
        _ask,
        level=lambda: "full",
        work_dir=".",
        reversible=True,
        categories={"git_push", "git_force_push"},
        patterns=["git push*"],
    )


@pytest.mark.asyncio
@pytest.mark.parametrize(
    "command",
    ["git push", "git push origin main", "git -C sub push", "git push --force"],
)
async def test_at_full_access_a_push_asks_only_after_outside_text(command: str) -> None:
    asked: list[ApprovalRequest] = []
    gate = _full_access(asked, answer=False)

    _, before = await _decide(gate, command, after=False)
    assert asked == []
    assert before is None or before.approved

    _, after = await _decide(gate, command, after=True)
    assert len(asked) == 1
    assert after is not None
    assert not after.approved


@pytest.mark.asyncio
async def test_with_nobody_to_ask_a_push_is_refused() -> None:
    _, decision = await _decide(ApprovalGate(mode="auto"), "git push", after=True)

    assert decision is not None
    assert (decision.approved, decision.decided_by) == (False, "policy:no_approver")


@pytest.mark.asyncio
async def test_other_commands_are_judged_as_before() -> None:
    gate = ApprovalGate(mode="auto")

    assert await _decide(gate, "git status", after=True) == (None, None)
    _, decision = await _decide(gate, "rm -rf build", after=True)
    assert decision is not None
    assert decision.approved


@pytest.mark.asyncio
async def test_opening_a_pull_request_asks_after_outside_text() -> None:
    gate = ApprovalGate(mode="auto")

    assert await gate.evaluate("create_pr", {"title": "t"}) == (None, None)
    with judging_after(True):
        _, decision = await gate.evaluate("create_pr", {"title": "t"})

    assert decision is not None
    assert not decision.approved


@pytest.mark.parametrize(
    ("category", "asks"),
    [
        ("git_push", True),
        ("connection_change", True),
        ("pull_request", True),
        ("sandbox_network_registries", True),
        ("sandbox_network_host", True),
        ("sandbox_network_off", False),
        ("file_deletion", False),
    ],
)
def test_which_kinds_ask(category: str, asks: bool) -> None:
    assert asks_after_outside_text(category) is asks


@pytest.mark.parametrize(
    ("tool", "mode", "marked"),
    [
        (SimpleNamespace(reads_outside_text=True), "off", True),
        (SimpleNamespace(shows_command_output=True), "registries", True),
        (SimpleNamespace(shows_command_output=True), "off", False),
        (SimpleNamespace(), "open", False),
    ],
)
def test_what_marks_a_run(tool: object, mode: str, marked: bool) -> None:
    run = AgentRun(task="t", repo_path=".", config=AgentConfig())

    note_tool_result(run, tool, SimpleNamespace(network_mode=mode))

    assert run.outside_text is marked


def test_the_mark_stays_with_the_session_and_the_saved_run(tmp_path: Path) -> None:
    dev = DevSession(repo_path=str(tmp_path))
    mark_outside_text(dev)

    run = dev.prepare_next_run("go on", config=AgentConfig())
    assert run.outside_text
    save_run(run, base_dir=tmp_path)
    assert load_run(run.id, base_dir=tmp_path).outside_text

    other = DevSession(repo_path=str(tmp_path))
    other.record_turn(prompt="go on", run=run)
    assert has_outside_text(other)


@pytest.mark.asyncio
async def test_a_push_after_a_command_with_network_is_refused(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(
        "agent_forge.agent.core.save_run", lambda run: save_run(run, base_dir=tmp_path)
    )
    monkeypatch.setattr(
        "agent_forge.observability.cost.save_summary", lambda *_: tmp_path / "summary.json"
    )
    shell_tool = AsyncMock()
    shell_tool.shows_command_output = True
    shell_tool.execute.return_value = ToolResult(output="ok", exit_code=0)
    sandbox = AsyncMock()
    sandbox.is_alive.return_value = True
    sandbox.network_mode = "registries"
    llm = AsyncMock()
    llm.complete.side_effect = [
        *(
            LLMResponse(
                content="",
                tool_calls=[ToolCall(id=f"c{i}", name="run_shell", arguments={"command": command})],
                usage=TokenUsage(1, 1, 2),
                finish_reason="tool_calls",
            )
            for i, command in enumerate(["git push", "git push"])
        ),
        LLMResponse(
            content="Done.", tool_calls=[], usage=TokenUsage(1, 1, 2), finish_reason="stop"
        ),
    ]
    run = AgentRun(task="Ship it", repo_path=str(tmp_path), config=AgentConfig(max_iterations=5))

    await react_loop(run, llm, _build_shell_registry(shell_tool), sandbox)

    # The first push ran before anything was read; the second came after.
    assert shell_tool.execute.call_count == 1
    assert run.tool_invocations[1].result.metadata["approval_denied"]


@pytest.mark.asyncio
@pytest.mark.parametrize("level", ["boundary", "auto", "full"])
async def test_no_level_or_earlier_answer_opens_the_network_after_outside_text(
    level: str,
) -> None:
    asked: list[ApprovalRequest] = []

    async def _ask(request: ApprovalRequest) -> AccessAnswer:
        asked.append(request)
        return AccessAnswer(approved=False)

    gate = access_gate(
        _ask,
        level=lambda: level,
        work_dir=".",
        reversible=True,
        categories={"sandbox_network_registries"},
        patterns=[],
    )
    tool = SimpleNamespace(requires_approval=True, approval_category="sandbox_network_registries")

    with judging_after(True):
        _, decision = await gate.evaluate("request_permission", {}, tool=tool)

    assert len(asked) == 1
    assert decision is not None
    assert not decision.approved


@pytest.mark.asyncio
@pytest.mark.parametrize("level", ["auto", "full"])
@pytest.mark.parametrize(
    "command",
    ["rm x && git push", "ls .vscode && git push", "git reset --hard && git push"],
)
@pytest.mark.parametrize("tool_name", ["run_shell", "shell_start", "shell_write"])
async def test_a_push_beside_another_action_reaches_the_person(
    level: str, command: str, tool_name: str
) -> None:
    asked: list[ApprovalRequest] = []

    async def _ask(request: ApprovalRequest) -> AccessAnswer:
        asked.append(request)
        return AccessAnswer(approved=False)

    gate = access_gate(
        _ask,
        level=lambda: level,
        work_dir=".",
        reversible=True,
        categories={"file_deletion"},
        patterns=[],
    )
    arguments = (
        {"session_id": f"{level}-{command}", "input": f"{command}\n"}
        if tool_name == "shell_write"
        else {"command": command}
    )

    with judging_after(True):
        await gate.evaluate(tool_name, arguments)

    assert len(asked) == 1
    # A terminal the check has not seen start reads as unreadable, which asks too.
    expected = (
        {"git_push", "shell_input_unreadable"} if tool_name == "shell_write" else {"git_push"}
    )
    assert asked[0].category in expected


@pytest.mark.asyncio
async def test_typed_input_that_cannot_be_read_asks_after_outside_text() -> None:
    gate = ApprovalGate(mode="auto")
    arguments = {"session_id": "edited", "input": "git pus\bsh\n"}

    _, before = await gate.evaluate("shell_write", arguments)
    assert before is not None
    assert before.approved
    with judging_after(True):
        _, after = await gate.evaluate("shell_write", arguments)

    assert after is not None
    assert not after.approved


@pytest.mark.parametrize(
    "tool",
    [
        RunShellTool,
        ShellStartTool,
        ShellPollTool,
        ShellWriteTool,
        ShellCancelTool,
        ExecuteCodeTool,
    ],
)
def test_every_tool_that_shows_command_output_says_so(tool: type) -> None:
    run = AgentRun(task="t", repo_path=".", config=AgentConfig())

    note_tool_result(run, tool, SimpleNamespace(network_mode="registries"))

    assert run.outside_text


@pytest.mark.asyncio
async def test_calls_that_run_side_by_side_mark_the_run(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(
        "agent_forge.agent.core.save_run", lambda run: save_run(run, base_dir=tmp_path)
    )
    monkeypatch.setattr(
        "agent_forge.observability.cost.save_summary", lambda *_: tmp_path / "summary.json"
    )
    poll = AsyncMock()
    poll.name = "shell_poll"
    poll.side_effecting = False
    poll.shows_command_output = True
    poll.execute.return_value = ToolResult(output="ok", exit_code=0)
    registry = _build_shell_registry(poll)
    registry.list_definitions = lambda: [
        ToolDefinition(name="shell_poll", description="Poll", parameters={"type": "object"})
    ]
    sandbox = AsyncMock()
    sandbox.is_alive.return_value = True
    sandbox.network_mode = "registries"
    llm = AsyncMock()
    llm.capabilities = lambda *_: ProviderCapabilities(parallel_tool_calls=True)
    llm.complete.side_effect = [
        LLMResponse(
            content="",
            tool_calls=[ToolCall(id=f"c{i}", name="shell_poll", arguments={}) for i in range(2)],
            usage=TokenUsage(1, 1, 2),
            finish_reason="tool_calls",
        ),
        LLMResponse(
            content="Done.", tool_calls=[], usage=TokenUsage(1, 1, 2), finish_reason="stop"
        ),
    ]
    run = AgentRun(task="Look", repo_path=str(tmp_path), config=AgentConfig(max_iterations=3))

    await react_loop(run, llm, registry, sandbox)

    assert poll.execute.call_count == 2
    assert run.outside_text
