"""The terminal chat names its sessions with the same core code as Studio."""

from __future__ import annotations

import asyncio
from typing import TYPE_CHECKING, Any

from agent_forge.agent.chat import ChatSessionRuntime, run_chat_repl
from agent_forge.agent.session import DevSession, SessionStore
from agent_forge.config import ForgeConfig
from agent_forge.llm.base import LLMResponse, TokenUsage
from agent_forge.tools import create_default_registry

from .test_chat_cost import _CountingLLM, _IdleSandbox

if TYPE_CHECKING:
    from pathlib import Path


class _SmallLLM(_CountingLLM):
    async def complete(self, *_args: Any, **_kwargs: Any) -> LLMResponse:
        return LLMResponse(content="done", usage=TokenUsage(1, 1, 2), finish_reason="stop")


def _runtime(tmp_path: Path, title: str | None) -> tuple[ChatSessionRuntime, list[str]]:
    repo = tmp_path / "repo"
    repo.mkdir()
    asked: list[str] = []

    async def _write(_cfg: Any, _provider: str, _model: str, conversation: str) -> str | None:
        asked.append(conversation)
        return title

    runtime = ChatSessionRuntime(
        ForgeConfig(),
        DevSession(repo_path=str(repo), provider="anthropic", model="claude-haiku-5-5"),
        SessionStore(base_dir=tmp_path / "sessions"),
        sandbox_factory=lambda _c: _IdleSandbox(),
        provider_factory=lambda _c, _p, _k: _SmallLLM(),
        tools_factory=lambda: create_default_registry(load_plugins=False),
        api_key_resolver=lambda _c, _p: "test-key",
        title_writer=_write,
    )
    return runtime, asked


def _inputs(*lines: str) -> Any:
    pending = list(lines)

    async def _read(_prompt: str) -> str:
        await asyncio.sleep(0.01)  # a person types; naming goes on meanwhile
        if not pending:
            raise EOFError
        return pending.pop(0)

    return _read


async def test_a_terminal_session_is_saved_under_its_short_name(tmp_path: Path) -> None:
    runtime, asked = _runtime(tmp_path, "Fix login redirect loop")
    out: list[str] = []
    session = await run_chat_repl(
        runtime,
        input_fn=_inputs(
            "the login page keeps sending me back", "add a test", "/sessions", "/exit"
        ),
        output_fn=out.append,
    )
    assert runtime.session_store.load(session.id).title == "Fix login redirect loop"
    assert any("Fix login redirect loop" in line for line in out)
    assert len(asked) == 1


async def test_a_terminal_session_keeps_its_prompt_when_no_name_comes(tmp_path: Path) -> None:
    runtime, asked = _runtime(tmp_path, None)
    session = await run_chat_repl(runtime, input_fn=_inputs("hi"), output_fn=lambda _t: None)
    assert runtime.session_store.load(session.id).title == "hi"
    assert "Agent: done" in asked[-1]
