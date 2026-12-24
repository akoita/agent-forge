"""The model sees its run limits and its usage against them (#503)."""

from __future__ import annotations

import re
from typing import TYPE_CHECKING
from unittest.mock import AsyncMock

import pytest

from agent_forge.agent.core import react_loop
from agent_forge.agent.journal import RunJournal
from agent_forge.agent.models import AgentConfig, AgentRun, RunState
from agent_forge.agent.persistence import save_run
from agent_forge.agent.run_limits import (
    LIMITS_MARKER,
    STATUS_MARKER,
    append_note,
    limits_note,
    status_line,
    strip_note,
)
from agent_forge.llm.base import LLMResponse, Message, Role, TokenUsage, ToolCall
from agent_forge.sandbox.base import ExecResult, Sandbox, SandboxConfig
from agent_forge.tools import ReadFileTool, ToolRegistry

if TYPE_CHECKING:
    from pathlib import Path


class _DirSandbox(Sandbox):
    """Sandbox backed by a local folder, enough for read_file."""

    def __init__(self) -> None:
        self._root: Path | None = None

    async def start(self, repo_path: str, config: SandboxConfig | None = None) -> None:
        from pathlib import Path

        del config
        self._root = Path(repo_path)

    async def stop(self) -> None:
        return None

    async def is_alive(self) -> bool:
        return True

    async def read_file(self, path: str) -> str:
        assert self._root is not None
        return (self._root / path.removeprefix("/workspace").lstrip("/")).read_text()

    async def write_file(self, path: str, content: str) -> None:
        raise AssertionError("not used")

    async def exec(self, command: str, *, timeout_seconds: int = 30) -> ExecResult:
        del command, timeout_seconds
        return ExecResult(exit_code=0, stdout="", stderr="")


def test_limits_note_lists_every_configured_limit() -> None:
    config = AgentConfig(
        max_iterations=40, max_tokens_per_run=500_000, max_cost_usd=1.5, max_duration_seconds=1800
    )
    note = limits_note(config)
    assert note.startswith(LIMITS_MARKER)
    assert "40 steps" in note
    assert "500,000 tokens" in note
    assert "$1.50" in note
    assert "30m 00s" in note


def test_limits_note_leaves_out_unset_limits() -> None:
    note = limits_note(AgentConfig(max_iterations=25))
    assert "$" not in note
    assert "25 steps" in note


def test_status_line_shows_usage_against_limits() -> None:
    config = AgentConfig(max_iterations=25, max_tokens_per_run=200_000, max_duration_seconds=600)
    line = status_line(config, step=3, tokens=41_200, cost_usd=0.0, elapsed_seconds=75)
    assert line == f"{STATUS_MARKER} step 3 of 25 · 41,200 of 200,000 tokens · 1m 15s of 10m 00s"


def test_status_line_shows_elapsed_time_without_a_time_limit() -> None:
    line = status_line(AgentConfig(), step=1, tokens=10, cost_usd=0.0, elapsed_seconds=4)
    assert line.endswith("4s elapsed")


def test_append_note_replaces_an_earlier_note_and_strip_removes_it() -> None:
    first = append_note("tool output", "[Run status] step 1 of 25")
    second = append_note(first, "[Run status] step 2 of 25")
    assert second == "tool output\n\n[Run status] step 2 of 25"
    assert strip_note(second) == "tool output"
    assert strip_note("plain [Run status] text") == "plain [Run status] text"


@pytest.mark.asyncio
async def test_react_loop_shows_limits_and_per_step_status(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    runs_dir = tmp_path / "runs"
    monkeypatch.setattr("agent_forge.agent.core.save_run", lambda r: save_run(r, base_dir=runs_dir))
    monkeypatch.setattr(
        "agent_forge.observability.cost.save_summary", lambda *_a: tmp_path / "summary.json"
    )
    (tmp_path / "foo.py").write_text("print('hi')\n")
    run = AgentRun(
        task="Read foo.py",
        repo_path=str(tmp_path),
        config=AgentConfig(max_iterations=5, max_tokens_per_run=1000, context_enabled=False),
    )
    registry = ToolRegistry()
    registry.register(ReadFileTool())
    llm = AsyncMock()
    llm.complete.side_effect = [
        LLMResponse(
            content="",
            tool_calls=[ToolCall(id="c1", name="read_file", arguments={"path": "foo.py"})],
            usage=TokenUsage(30, 10, 40),
            finish_reason="tool_calls",
        ),
        LLMResponse(content="Done.", usage=TokenUsage(5, 5, 10), finish_reason="stop"),
    ]
    sandbox = _DirSandbox()
    await sandbox.start(str(tmp_path))

    result = await react_loop(
        run, llm, registry, sandbox, journal=RunJournal(run.id, base_dir=runs_dir)
    )

    assert result.state == RunState.COMPLETED
    system = result.messages[0]
    assert system.role == Role.SYSTEM
    assert system.content.endswith(limits_note(run.config))
    tool_msg = next(m for m in result.messages if m.role == Role.TOOL)
    # Wall-clock time: a loaded CI runner can take over a second for the step.
    assert re.fullmatch(
        r"\[Run status\] step 1 of 5 · 40 of 1,000 tokens · \d+s elapsed", tool_msg.note
    )
    assert "[Run status]" not in tool_msg.content
    user = next(m for m in result.messages if m.role == Role.USER)
    assert user.content == "Read foo.py"


@pytest.mark.asyncio
async def test_interactive_sessions_get_no_per_step_status(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    runs_dir = tmp_path / "runs"
    monkeypatch.setattr("agent_forge.agent.core.save_run", lambda r: save_run(r, base_dir=runs_dir))
    monkeypatch.setattr(
        "agent_forge.observability.cost.save_summary", lambda *_a: tmp_path / "summary.json"
    )
    (tmp_path / "foo.py").write_text("print('hi')\n")
    config = AgentConfig(max_iterations=5, context_enabled=False, usage_notes=False)
    run = AgentRun(task="Read foo.py", repo_path=str(tmp_path), config=config)
    registry = ToolRegistry()
    registry.register(ReadFileTool())
    llm = AsyncMock()
    llm.complete.side_effect = [
        LLMResponse(
            content="",
            tool_calls=[ToolCall(id="c1", name="read_file", arguments={"path": "foo.py"})],
            usage=TokenUsage(30, 10, 40),
            finish_reason="tool_calls",
        ),
        LLMResponse(content="Done.", usage=TokenUsage(5, 5, 10), finish_reason="stop"),
    ]
    sandbox = _DirSandbox()
    await sandbox.start(str(tmp_path))

    result = await react_loop(
        run, llm, registry, sandbox, journal=RunJournal(run.id, base_dir=runs_dir)
    )

    assert result.state == RunState.COMPLETED
    tool_msg = next(m for m in result.messages if m.role == Role.TOOL)
    assert tool_msg.note is None
    assert "usage line" not in limits_note(config)
    assert "usage line" in limits_note(AgentConfig())


@pytest.mark.asyncio
async def test_carried_over_system_prompt_gets_this_turns_limits(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    runs_dir = tmp_path / "runs"
    monkeypatch.setattr("agent_forge.agent.core.save_run", lambda r: save_run(r, base_dir=runs_dir))
    monkeypatch.setattr(
        "agent_forge.observability.cost.save_summary", lambda *_a: tmp_path / "summary.json"
    )
    old = limits_note(AgentConfig(max_iterations=3))
    run = AgentRun(
        task="Next turn",
        repo_path=str(tmp_path),
        config=AgentConfig(max_iterations=7, context_enabled=False),
        messages=[
            Message(role=Role.SYSTEM, content=append_note("You are a test agent.", old)),
            Message(role=Role.USER, content="Next turn"),
        ],
    )
    llm = AsyncMock()
    llm.complete.side_effect = [
        LLMResponse(content="Hi.", usage=TokenUsage(1, 1, 2), finish_reason="stop"),
    ]
    sandbox = _DirSandbox()
    await sandbox.start(str(tmp_path))

    result = await react_loop(
        run, llm, ToolRegistry(), sandbox, journal=RunJournal(run.id, base_dir=runs_dir)
    )

    system = result.messages[0].content
    assert system == append_note("You are a test agent.", limits_note(run.config))
    assert system.count(LIMITS_MARKER) == 1


def test_note_survives_a_save_and_load() -> None:
    from agent_forge.agent.persistence import deserialize_message, serialize_message

    msg = Message(role=Role.TOOL, content="out", tool_call_id="c1", note="[Run status] s")
    assert deserialize_message(serialize_message(msg)) == msg
