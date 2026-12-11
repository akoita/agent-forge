"""Unit tests for chat spend tracking: per-turn cost, /cost, and the --max-cost cap (#315)."""

from __future__ import annotations

from typing import TYPE_CHECKING, Any

import pytest

from agent_forge.agent.chat import ChatSessionRuntime, run_chat_repl
from agent_forge.agent.session import DevSession, SessionStore, SessionTurn
from agent_forge.config import ForgeConfig
from agent_forge.llm.base import LLMConfig, LLMProvider, LLMResponse, Message, TokenUsage
from agent_forge.sandbox.base import ExecResult, Sandbox, SandboxConfig
from agent_forge.tools import create_default_registry

if TYPE_CHECKING:
    from collections.abc import AsyncIterator
    from pathlib import Path

# claude-haiku-5-5 costs $0.10 / $0.50 per million tokens: this reply costs $0.15.
_USAGE = TokenUsage(prompt_tokens=1_000_000, completion_tokens=100_000, total_tokens=1_100_000)


class _IdleSandbox(Sandbox):
    async def start(self, repo_path: str, config: SandboxConfig | None = None) -> None:
        del repo_path, config

    async def exec(self, command: str, *, timeout_seconds: int = 30) -> ExecResult:
        del command, timeout_seconds
        return ExecResult(exit_code=0, stdout="", stderr="")

    async def read_file(self, path: str) -> str:
        del path
        return ""

    async def write_file(self, path: str, content: str) -> None:
        del path, content

    async def stop(self) -> None:
        return None

    async def is_alive(self) -> bool:
        return True


class _CountingLLM(LLMProvider):
    def __init__(self) -> None:
        self.calls = 0

    async def complete(
        self, messages: list[Message], tools: Any = None, config: LLMConfig | None = None
    ) -> LLMResponse:
        del messages, tools, config
        self.calls += 1
        return LLMResponse(content="done", usage=_USAGE, finish_reason="stop")

    async def stream(
        self, messages: list[Message], tools: Any = None, config: LLMConfig | None = None
    ) -> AsyncIterator[Any]:
        del messages, tools, config
        if False:
            yield None


def _runtime(tmp_path: Path, llm: _CountingLLM, *, max_cost: float | None) -> ChatSessionRuntime:
    repo = tmp_path / "repo"
    repo.mkdir()
    session = DevSession(repo_path=str(repo), provider="anthropic", model="claude-haiku-5-5")
    return ChatSessionRuntime(
        ForgeConfig(),
        session,
        SessionStore(base_dir=tmp_path / "sessions"),
        sandbox_factory=lambda _c: _IdleSandbox(),
        provider_factory=lambda _c, _p, _k: llm,
        tools_factory=lambda: create_default_registry(load_plugins=False),
        api_key_resolver=lambda _c, _p: "test-key",
        max_session_cost_usd=max_cost,
    )


def _inputs(*lines: str) -> Any:
    queue = list(lines)

    def _read(_prompt: str) -> str:
        if not queue:
            raise EOFError
        return queue.pop(0)

    return _read


@pytest.mark.asyncio
async def test_turn_cost_is_recorded_shown_and_persisted(tmp_path: Path) -> None:
    llm = _CountingLLM()
    runtime = _runtime(tmp_path, llm, max_cost=None)
    output: list[str] = []
    status: list[str] = []

    session = await run_chat_repl(
        runtime,
        input_fn=_inputs("fix it", "/cost"),
        output_fn=output.append,
        status_fn=status.append,
    )

    assert session.turns[0].cost_usd == pytest.approx(0.15)
    assert session.total_cost_usd == pytest.approx(0.15)
    assert "turn $0.1500 · session $0.1500" in status
    cost_report = next(line for line in output if line.startswith("Session cost"))
    assert "$0.1500 over 1 turn(s)" in cost_report
    assert "#1 $0.1500" in cost_report

    restored = SessionStore(base_dir=tmp_path / "sessions").load(session.id)
    assert restored.total_cost_usd == pytest.approx(0.15)


@pytest.mark.asyncio
async def test_max_cost_stops_new_turns_once_spent(tmp_path: Path) -> None:
    llm = _CountingLLM()
    runtime = _runtime(tmp_path, llm, max_cost=0.10)
    output: list[str] = []

    await run_chat_repl(runtime, input_fn=_inputs("first", "second"), output_fn=output.append)

    # The first turn runs and overspends the cap; the second never starts.
    assert llm.calls == 1
    assert any("Session spend cap reached ($0.1500 of $0.1000)" in line for line in output)


@pytest.mark.asyncio
async def test_cost_command_reports_cap_and_remaining(tmp_path: Path) -> None:
    runtime = _runtime(tmp_path, _CountingLLM(), max_cost=1.0)
    runtime.session.turns.append(SessionTurn(turn_index=0, prompt="earlier", cost_usd=0.25))

    result = await runtime.handle_slash_command("/cost")

    assert "Spend cap: $1.00 ($0.7500 left)" in result.output
    assert result.payload["total_cost_usd"] == pytest.approx(0.25)
    assert runtime.session_budget_left() == pytest.approx(0.75)
    await runtime.close()


def test_session_turn_round_trips_cost() -> None:
    turn = SessionTurn(turn_index=0, prompt="p", cost_usd=0.0123)
    assert SessionTurn.from_dict(turn.to_dict()).cost_usd == pytest.approx(0.0123)
    legacy = turn.to_dict()
    del legacy["cost_usd"]
    assert SessionTurn.from_dict(legacy).cost_usd == 0.0
