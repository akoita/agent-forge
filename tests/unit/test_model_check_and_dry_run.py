"""Model check before the first prompt, and the keyless dry run (#327)."""

from __future__ import annotations

import asyncio
import json
from typing import TYPE_CHECKING, Any
from unittest.mock import MagicMock

from agent_forge.acp import ACPServer
from agent_forge.acp.model_check import CHECK_MODEL_METHOD, ModelCheckCache, check_model
from agent_forge.agent.session import SessionStore
from agent_forge.config import ForgeConfig
from agent_forge.llm.base import LLMConfig, LLMProvider, LLMResponse, Message, Role, ToolCall
from agent_forge.llm.errors import LLMAuthError
from agent_forge.llm.scripted import LIST_COMMAND, TOUR_COMMAND, ScriptedTourProvider
from agent_forge.tools import ListDirectoryTool, ReadFileTool, RunShellTool, ToolRegistry

if TYPE_CHECKING:
    from collections.abc import AsyncIterator
    from pathlib import Path

    import pytest


class _OkLLM(LLMProvider):
    calls = 0

    async def complete(
        self, messages: list[Message], tools: Any = None, config: LLMConfig | None = None
    ) -> LLMResponse:
        del messages, tools
        assert config is not None
        assert config.max_tokens <= 16
        type(self).calls += 1
        return LLMResponse(content="OK", finish_reason="stop")

    async def stream(  # pragma: no cover - not used
        self, messages: list[Message], tools: Any = None, config: LLMConfig | None = None
    ) -> AsyncIterator[LLMResponse]:
        yield await self.complete(messages, tools, config)


class _RejectingLLM(_OkLLM):
    async def complete(
        self, messages: list[Message], tools: Any = None, config: LLMConfig | None = None
    ) -> LLMResponse:
        raise LLMAuthError("Anthropic authentication failed (HTTP 401). Check ANTHROPIC_API_KEY.")


# --- scripted tour ---------------------------------------------------------


def _assistant(call: ToolCall) -> Message:
    return Message(role=Role.ASSISTANT, content="", tool_calls=[call])


def _tool(text: str, call_id: str) -> Message:
    return Message(role=Role.TOOL, content=text, tool_call_id=call_id)


async def test_tour_lists_reads_runs_then_summarizes() -> None:
    llm = ScriptedTourProvider()
    history = [Message(role=Role.USER, content="show me")]

    first = await llm.complete(history)
    assert first.tool_calls[0].name == "run_shell"
    assert first.tool_calls[0].arguments == {"command": LIST_COMMAND}
    history += [_assistant(first.tool_calls[0]), _tool("/workspace\n/workspace/README.md\n", "t1")]

    second = await llm.complete(history)
    assert second.tool_calls[0].name == "read_file"
    assert second.tool_calls[0].arguments == {"path": "/workspace/README.md"}
    history += [_assistant(second.tool_calls[0]), _tool("# Demo", "t2")]

    third = await llm.complete(history)
    assert third.tool_calls[0].name == "run_shell"
    assert third.tool_calls[0].arguments == {"command": TOUR_COMMAND}
    history += [_assistant(third.tool_calls[0]), _tool("total 0", "t3")]

    last = await llm.complete(history)
    assert not last.tool_calls
    assert "dry run" in (last.content or "")
    assert "README.md" in (last.content or "")


async def test_tour_skips_the_read_when_no_text_file_is_listed() -> None:
    llm = ScriptedTourProvider()
    first = await llm.complete([Message(role=Role.USER, content="go")])
    history = [_assistant(first.tool_calls[0]), _tool("/workspace\n/workspace/bin\n", "t1")]
    second = await llm.complete(history)
    assert second.tool_calls[0].name == "run_shell"


# --- model check -----------------------------------------------------------


async def test_missing_key_is_reported_without_a_request(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.delenv("ANTHROPIC_API_KEY", raising=False)
    result = await check_model(
        ForgeConfig(), "anthropic", "claude-haiku-5-5", cache=ModelCheckCache()
    )
    assert result["status"] == "error"
    assert result["error"]["code"] == "missing_key"
    assert "ANTHROPIC_API_KEY" in result["error"]["cause"]


async def test_rejected_key_becomes_an_error_card() -> None:
    result = await check_model(
        ForgeConfig(),
        "anthropic",
        "claude-haiku-5-5",
        cache=ModelCheckCache(),
        provider_factory=lambda _p, _k: _RejectingLLM(),
    )
    assert result["status"] == "error"
    assert result["error"]["code"] == "invalid_key"
    assert {a["id"] for a in result["error"]["actions"]} >= {"switch_provider"}


class _BrokenLLM(_OkLLM):
    async def complete(
        self, messages: list[Message], tools: Any = None, config: LLMConfig | None = None
    ) -> LLMResponse:
        raise RuntimeError("Unexpected reply from the gateway")


async def test_an_unknown_check_failure_does_not_call_itself_a_turn() -> None:
    result = await check_model(
        ForgeConfig(),
        "anthropic",
        "claude-haiku-5-5",
        cache=ModelCheckCache(),
        provider_factory=lambda _p, _k: _BrokenLLM(),
    )
    assert result["error"]["code"] == "unknown"
    assert result["error"]["title"] == "claude-haiku-5-5 did not answer the check"
    assert "turn" not in result["error"]["cause"]
    assert result["error"]["detail"] == "Unexpected reply from the gateway"


async def test_a_model_that_answered_is_not_called_again() -> None:
    _OkLLM.calls = 0
    cache = ModelCheckCache()
    for _ in range(2):
        result = await check_model(
            ForgeConfig(),
            "anthropic",
            "claude-haiku-5-5",
            cache=cache,
            provider_factory=lambda _p, _k: _OkLLM(),
        )
        assert result == {"provider": "anthropic", "model": "claude-haiku-5-5", "status": "ok"}
    assert _OkLLM.calls == 1


# --- over ACP --------------------------------------------------------------


class _Reader:
    def __init__(self) -> None:
        self.queue: asyncio.Queue[bytes] = asyncio.Queue()

    async def feed(self, obj: dict[str, Any]) -> None:
        await self.queue.put((json.dumps(obj) + "\n").encode())

    async def readline(self) -> bytes:
        return await self.queue.get()


class _Writer:
    def __init__(self) -> None:
        self.messages: asyncio.Queue[dict[str, Any]] = asyncio.Queue()

    def write(self, data: bytes) -> None:
        for line in data.decode().splitlines():
            if line.strip():
                self.messages.put_nowait(json.loads(line))

    async def drain(self) -> None:
        await asyncio.sleep(0)

    def close(self) -> None:
        pass


class _Sandbox:
    def __init__(self) -> None:
        self.commands: list[str] = []

    async def start(self, repo_path: str, config: Any = None) -> None:
        del repo_path, config

    async def exec(self, command: str, *, timeout_seconds: int = 30) -> Any:
        del timeout_seconds
        self.commands.append(command)
        if command.startswith("find "):
            return MagicMock(exit_code=0, stdout="/workspace\n/workspace/README.md\n", stderr="")
        return MagicMock(exit_code=0, stdout="total 0\n", stderr="")

    async def read_file(self, path: str) -> str:
        assert path == "/workspace/README.md"
        return "# Demo\n"

    async def write_file(self, path: str, content: str) -> None:  # pragma: no cover
        raise AssertionError("the tour must not write")

    async def stop(self) -> None:
        pass

    async def is_alive(self) -> bool:
        return True


async def _until(writer: _Writer, req_id: int) -> tuple[list[dict[str, Any]], dict[str, Any]]:
    seen: list[dict[str, Any]] = []
    while True:
        msg = await asyncio.wait_for(writer.messages.get(), timeout=10)
        if msg.get("id") == req_id and "method" not in msg:
            return seen, msg
        seen.append(msg)


async def _start(tmp_path: Path, **kwargs: Any) -> tuple[_Reader, _Writer, str, asyncio.Task[None]]:
    repo = tmp_path / "repo"
    repo.mkdir()

    def _tools() -> ToolRegistry:
        reg = ToolRegistry()
        reg.register(ListDirectoryTool())
        reg.register(ReadFileTool())
        reg.register(RunShellTool())
        return reg

    cfg = ForgeConfig()
    cfg.context.enabled = False
    server = ACPServer(
        config=cfg,
        approval_mode="auto",
        session_store=SessionStore(base_dir=tmp_path / "sessions"),
        tools_factory=_tools,
        enable_client_fs_read=False,
        **kwargs,
    )
    reader, writer = _Reader(), _Writer()
    task = asyncio.create_task(server.serve(reader, writer))
    await reader.feed({"jsonrpc": "2.0", "id": 1, "method": "initialize", "params": {}})
    await _until(writer, 1)
    await reader.feed(
        {"jsonrpc": "2.0", "id": 2, "method": "session/new", "params": {"cwd": str(repo)}}
    )
    _, resp = await _until(writer, 2)
    return reader, writer, resp["result"]["sessionId"], task


async def test_dry_run_completes_a_turn_without_a_key(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.delenv("ANTHROPIC_API_KEY", raising=False)
    monkeypatch.delenv("GEMINI_API_KEY", raising=False)
    sandbox = _Sandbox()
    reader, writer, session_id, task = await _start(tmp_path, sandbox_factory=lambda _c: sandbox)
    await reader.feed(
        {
            "jsonrpc": "2.0",
            "id": 3,
            "method": "session/prompt",
            "params": {
                "sessionId": session_id,
                "prompt": [{"type": "text", "text": "Show me around"}],
                "_meta": {"agentForge": {"dryRun": True}},
            },
        }
    )
    updates, resp = await _until(writer, 3)
    task.cancel()

    assert "error" not in resp, resp
    assert resp["result"]["stopReason"] == "end_turn"
    texts = [
        u["params"]["update"]["content"]["text"]
        for u in updates
        if u.get("method") == "session/update"
        and u["params"]["update"]["sessionUpdate"] == "agent_message_chunk"
    ]
    assert any("dry run" in t for t in texts)
    assert TOUR_COMMAND in sandbox.commands
    receipt_commands = resp["result"]["_meta"]["agentForge"]["receipt"]["commands"]
    assert [c["command"] for c in receipt_commands] == [LIST_COMMAND, TOUR_COMMAND]


async def test_check_model_request_answers_with_an_error_card(tmp_path: Path) -> None:
    reader, writer, session_id, task = await _start(
        tmp_path, provider_factory=lambda _p, _k: _RejectingLLM()
    )
    await reader.feed(
        {
            "jsonrpc": "2.0",
            "id": 4,
            "method": CHECK_MODEL_METHOD,
            "params": {"sessionId": session_id},
        }
    )
    _, resp = await _until(writer, 4)
    task.cancel()
    assert resp["result"]["status"] == "error"
    assert resp["result"]["error"]["code"] == "invalid_key"
