"""Sessions take a short name from what the user asks in them."""

from __future__ import annotations

import asyncio
from types import SimpleNamespace
from typing import TYPE_CHECKING, Any
from unittest.mock import AsyncMock, patch

import pytest

from agent_forge.acp.server import ACPServer
from agent_forge.acp.session_admin import RENAME_METHOD
from agent_forge.agent.models import AgentRun, RunState
from agent_forge.agent.session import SessionStore
from agent_forge.agent.session_title import clean_written_title, write_title
from agent_forge.config import ForgeConfig, ModelProfileSettings
from agent_forge.llm.base import LLMResponse, Message, Role, TokenUsage

from .test_acp_stateful_sessions import _collect_until_id, _QueueReader, _QueueWriter

if TYPE_CHECKING:
    from pathlib import Path


class _Chat:
    """An ACP chat whose turns echo, with a scripted title writer."""

    def __init__(self, tmp_path: Path, *titles: Any, config: ForgeConfig | None = None) -> None:
        self.repo = tmp_path
        self.store = SessionStore(base_dir=tmp_path / "sessions")
        self.titles = list(titles)
        self.asked: list[tuple[str, str, str]] = []
        self.seen: list[str] = []
        self.gate: asyncio.Event | None = None
        self.server = ACPServer(
            config=config or ForgeConfig(),
            session_store=self.store,
            run_executor=self._run,
            title_writer=self._write,
            provider_override="anthropic",
            model_override="claude-sonnet-5-6",
            checkpoints_enabled=False,
        )
        self.reader, self.writer = _QueueReader(), _QueueWriter()
        self.rid = 0
        self.sid = ""

    async def _run(self, session: Any, prompt: str, _cfg: Any, agent_cfg: Any, *_: Any) -> AgentRun:
        run = AgentRun(task=prompt, repo_path=session.cwd, config=agent_cfg)
        run.messages = [
            *session.dev_session.messages,
            Message(role=Role.USER, content=prompt),
            Message(role=Role.ASSISTANT, content=f"Reply to {prompt}"),
        ]
        run.state = RunState.COMPLETED
        return run

    async def _write(self, _cfg: Any, provider: str, model: str, conversation: str) -> str | None:
        self.asked.append((provider, model, conversation))
        if self.gate is not None:
            await self.gate.wait()
        title = self.titles.pop(0) if self.titles else None
        if isinstance(title, Exception):
            raise title
        return title

    async def __aenter__(self) -> _Chat:
        self.task = asyncio.create_task(self.server.serve(self.reader, self.writer))
        await self.call("initialize", {})
        created = await self.call("session/new", {"cwd": str(self.repo)})
        self.sid = created["result"]["sessionId"]
        return self

    async def __aexit__(self, *_exc: object) -> None:
        await self.reader.close()
        await self.task

    async def call(self, method: str, params: dict[str, Any]) -> dict[str, Any]:
        self.rid += 1
        await self.reader.feed(
            {"jsonrpc": "2.0", "id": self.rid, "method": method, "params": params}
        )
        before, reply = await _collect_until_id(self.writer, self.rid)
        for msg in before:
            update = msg.get("params", {}).get("update", {})
            if update.get("sessionUpdate") == "session_info_update":
                self.seen.append(update["title"])
        return reply

    async def ask(self, text: str) -> None:
        reply = await self.call(
            "session/prompt", {"sessionId": self.sid, "prompt": [{"type": "text", "text": text}]}
        )
        assert "result" in reply, reply

    async def settle(self) -> None:
        """Wait for the naming in flight, then collect what it sent."""
        await asyncio.gather(*self.server._titler._tasks.values())
        await self.listed()

    async def listed(self) -> str:
        reply = await self.call("session/list", {"cwd": str(self.repo)})
        return str(reply["result"]["sessions"][0]["title"])


async def test_first_prompt_names_the_session_then_the_model_does(tmp_path: Path) -> None:
    config = ForgeConfig()
    for model in ("claude-opus-5-6", "claude-haiku-5-5"):
        config.model_profiles[model] = ModelProfileSettings(provider="anthropic", model=model)
    async with _Chat(tmp_path, "Fix login redirect loop", config=config) as chat:
        chat.gate = asyncio.Event()
        await chat.ask("The login page keeps\nsending me back, can you look?")
        # The turn does not wait for the name.
        assert await chat.listed() == "The login page keeps"
        chat.gate.set()
        await chat.settle()
        assert chat.seen == ["The login page keeps", "Fix login redirect loop"]
        assert await chat.listed() == "Fix login redirect loop"

        await chat.ask("Now add a test")
        await chat.settle()
        assert len(chat.asked) == 1
    provider, model, conversation = chat.asked[0]
    assert (provider, model) == ("anthropic", "claude-haiku-5-5")  # the cheapest of the provider
    assert "can you look?" in conversation


async def test_an_unclear_prompt_is_named_once_the_conversation_says_more(tmp_path: Path) -> None:
    async with _Chat(tmp_path, None, None, "Export orders to CSV") as chat:
        await chat.ask("hi")
        await chat.settle()
        assert await chat.listed() == "hi"
        assert "Agent: Reply to hi" in chat.asked[-1][2]
        await chat.ask("export the orders to CSV")
        await chat.settle()
        assert await chat.listed() == "Export orders to CSV"


async def test_a_failed_request_keeps_the_prompt_and_the_turn(tmp_path: Path) -> None:
    async with _Chat(tmp_path, RuntimeError("429"), RuntimeError("429")) as chat:
        await chat.ask("Speed up the build")
        await chat.settle()
        assert await chat.listed() == "Speed up the build"


@pytest.mark.parametrize("when", ["before", "during"])
async def test_a_name_the_user_chose_stays(tmp_path: Path, when: str) -> None:
    async with _Chat(tmp_path, "Written by the model") as chat:
        chat.gate = asyncio.Event()
        rename = {"sessionId": chat.sid, "title": "Mine"}
        if when == "before":
            await chat.call(RENAME_METHOD, rename)
        await chat.ask("Speed up the build")
        if when == "during":
            await chat.call(RENAME_METHOD, rename)
        chat.gate.set()
        await chat.settle()
        assert await chat.listed() == "Mine"
        assert len(chat.asked) == (0 if when == "before" else 1)


async def test_a_session_closed_meanwhile_is_not_saved_again(tmp_path: Path) -> None:
    async with _Chat(tmp_path, "Too late") as chat:
        chat.gate = asyncio.Event()
        await chat.ask("Speed up the build")
        chat.server._sessions.pop(chat.sid)
        chat.gate.set()
        await chat.settle()
        assert chat.store.load(chat.sid).title == "Speed up the build"


async def test_an_older_session_named_after_its_prompt_gets_a_name(tmp_path: Path) -> None:
    async with _Chat(tmp_path, None, None, "Three riskiest code areas") as chat:
        await chat.ask("Three riskiest parts of the code, with reasons")
        await chat.settle()
        # Sessions saved before names were written carry no source.
        del chat.server._sessions[chat.sid].dev_session.metadata["title_source"]
        await chat.ask("Go on")
        await chat.settle()
        assert await chat.listed() == "Three riskiest code areas"


async def test_the_setting_turns_the_request_off(tmp_path: Path) -> None:
    config = ForgeConfig()
    config.agent.name_sessions = False
    async with _Chat(tmp_path, "Never", config=config) as chat:
        await chat.ask("Speed up the build")
        await chat.settle()
        assert await chat.listed() == "Speed up the build"
        assert chat.asked == []


@pytest.mark.parametrize(
    ("raw", "title"),
    [
        ('"Fix login redirect loop."', "Fix login redirect loop"),
        ("\n**Port parser to C#**\nBecause you asked", "Port parser to C#"),
        ("« Corriger la page de connexion »", "Corriger la page de connexion"),
        ("UNCLEAR.", None),
        ("  ", None),
        ("word " * 30, "word word word word word word word word word word word word…"),
    ],
)
def test_clean_written_title(raw: str, title: str | None) -> None:
    assert clean_written_title(raw) == title


async def test_write_title_asks_once_and_needs_a_key() -> None:
    llm = AsyncMock()
    llm.complete.return_value = LLMResponse(
        content="Fix login", usage=TokenUsage(1, 1, 2), model="m", tool_calls=[]
    )
    key = SimpleNamespace(value="")
    with (
        patch("agent_forge.llm.credentials.resolve_api_key", return_value=key),
        patch("agent_forge.llm.factory.create_provider", return_value=llm),
    ):
        assert await write_title(ForgeConfig(), "anthropic", "m", "text") is None
        llm.complete.assert_not_called()
        key.value = "k"
        assert await write_title(ForgeConfig(), "anthropic", "m", "text") == "Fix login"
    assert llm.complete.call_args.kwargs["config"].max_retries == 0
    llm.close.assert_awaited_once()
