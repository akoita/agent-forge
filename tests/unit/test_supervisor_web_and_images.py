"""The Super-Agent chat: folder path, pasted images, and web access at Full access (#634, #635)."""

from __future__ import annotations

import asyncio
import base64
from typing import TYPE_CHECKING, Any
from unittest.mock import AsyncMock

import pytest

from agent_forge.acp.server import ACPServer
from agent_forge.agent.session import SessionStore
from agent_forge.config import ForgeConfig, WebSettings
from agent_forge.llm.base import LLMResponse, TokenUsage
from agent_forge.llm.capabilities import ProviderCapabilities
from agent_forge.super_agent.super_threads import ThreadService
from agent_forge.super_agent.supervisor import (
    build_supervisor_prompt,
    supervisor_web_access,
    with_supervisor_web_tools,
)
from agent_forge.tools.base import ToolRegistry
from agent_forge.tools.web import WebAccess, WebDeniedError

from .test_acp_stateful_sessions import _collect_until_id, _QueueReader, _QueueWriter
from .test_super_threads import _FakeWorkers, _init_repo

if TYPE_CHECKING:
    from pathlib import Path

_PNG = base64.b64encode(
    bytes.fromhex(
        "89504e470d0a1a0a0000000d49484452000000010000000108060000001f15c489"
        "0000000d49444154789c6300010000000500010d0a2db40000000049454e44ae426082"
    )
).decode()


def test_prompt_names_the_folder_path_on_disk(tmp_path: Path) -> None:
    prompt = build_supervisor_prompt(tmp_path)
    assert f"Folder on disk: {tmp_path.resolve()}" in prompt


def test_web_access_needs_the_full_level() -> None:
    cfg = ForgeConfig()
    assert supervisor_web_access(cfg, full_access=False) == ""
    assert supervisor_web_access(cfg, full_access=True) == "search"
    cfg.web = WebSettings(search_provider="none")
    assert supervisor_web_access(cfg, full_access=True) == "fetch"


def test_web_tools_follow_the_access(tmp_path: Path) -> None:
    cfg = ForgeConfig()
    none = with_supervisor_web_tools(ToolRegistry(), cfg, "")
    assert [d.name for d in none.list_definitions()] == []
    keyless = with_supervisor_web_tools(ToolRegistry(), cfg, "search")
    assert {d.name for d in keyless.list_definitions()} == {"web_fetch", "web_search"}
    cfg.web = WebSettings(search_provider="none")
    fetch = with_supervisor_web_tools(ToolRegistry(), cfg, "fetch")
    assert [d.name for d in fetch.list_definitions()] == ["web_fetch"]
    assert "Full access level turns on web access" in build_supervisor_prompt(tmp_path)
    assert "web_search searches the web" in build_supervisor_prompt(tmp_path, web="search")
    assert "you cannot search" in build_supervisor_prompt(tmp_path, web="fetch")


def test_any_public_host_passes_the_url_check_but_not_other_schemes() -> None:
    listed = WebAccess([], WebSettings())
    with pytest.raises(WebDeniedError):
        listed.check_url("https://commons.wikimedia.org/wiki/File:Cat03.jpg")
    public = WebAccess([], WebSettings(), allow_any_public=True)
    assert public.check_url("https://commons.wikimedia.org/x") == "commons.wikimedia.org"
    for bad in ("file:///etc/passwd", "https://user:pw@example.com/", "https://example.com:8443/"):
        with pytest.raises(WebDeniedError):
            public.check_url(bad)


def test_public_fetch_still_refuses_private_addresses() -> None:
    async def refused(url: str) -> bool:
        public = WebAccess([], WebSettings(timeout_seconds=5), allow_any_public=True)
        try:
            status, _ctype, _body, _final = await public.get(url)
        except WebDeniedError:
            return True
        return status == 403

    async def scenario() -> None:
        for url in (
            "http://127.0.0.1/",
            "https://127.0.0.1/",
            "http://localhost/",
            "http://10.0.0.1/",
            "http://169.254.169.254/latest/meta-data/",
        ):
            assert await refused(url), url

    asyncio.run(scenario())


def _run_turn(
    repo: Path, tmp_path: Path, *, full: bool, monkeypatch: pytest.MonkeyPatch
) -> dict[str, Any]:
    monkeypatch.setattr(
        "agent_forge.orchestration.super_agent_store.USER_CONFIG_DIR", tmp_path / "user-cfg"
    )
    monkeypatch.setenv("AGENT_FORGE_ACP_PREFERENCES_FILE", str(tmp_path / "prefs.json"))
    seen: dict[str, Any] = {}

    async def _complete(messages: list[Any], **kwargs: Any) -> LLMResponse:
        seen["system"] = messages[0].content
        seen["images"] = [m.images for m in messages if m.images]
        seen["tools"] = {getattr(t, "name", None) for t in kwargs.get("tools") or []}
        return LLMResponse(
            content="A cat.", tool_calls=[], usage=TokenUsage(1, 1, 2), finish_reason="stop"
        )

    class _VisionModel(AsyncMock):
        def capabilities(self, _model: str | None = None) -> ProviderCapabilities:
            return ProviderCapabilities(vision=True)

    llm = _VisionModel()
    llm.complete.side_effect = _complete

    async def scenario() -> None:
        server = ACPServer(
            config=ForgeConfig(),
            session_store=SessionStore(base_dir=tmp_path / "sessions"),
            provider_factory=lambda _p, _k: llm,
            provider_override="anthropic",
            model_override="claude-haiku-5-5",
        )
        server.share_thread_service(ThreadService(dispatch_fn=_FakeWorkers()))
        reader, writer = _QueueReader(), _QueueWriter()
        task = asyncio.create_task(server.serve(reader, writer))
        await reader.feed({"jsonrpc": "2.0", "id": 1, "method": "initialize", "params": {}})
        await _collect_until_id(writer, 1)
        await reader.feed(
            {
                "jsonrpc": "2.0",
                "id": 2,
                "method": "session/new",
                "params": {"cwd": str(repo), "_meta": {"agentForge": {"role": "supervisor"}}},
            }
        )
        _, created = await _collect_until_id(writer, 2)
        sid = created["result"]["sessionId"]
        if full:
            await reader.feed(
                {
                    "jsonrpc": "2.0",
                    "id": 3,
                    "method": "session/set_config_option",
                    "params": {"sessionId": sid, "configId": "access", "value": "full"},
                }
            )
            await _collect_until_id(writer, 3)
        await reader.feed(
            {
                "jsonrpc": "2.0",
                "id": 4,
                "method": "session/prompt",
                "params": {
                    "sessionId": sid,
                    "prompt": [
                        {"type": "text", "text": "What is this?"},
                        {"type": "image", "mimeType": "image/png", "data": _PNG},
                    ],
                },
            }
        )
        _, done = await _collect_until_id(writer, 4)
        seen["done"] = done
        await reader.close()
        await task

    asyncio.run(scenario())
    return seen


def test_supervisor_turn_sees_a_pasted_image(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    repo = _init_repo(tmp_path / "repo")
    seen = _run_turn(repo, tmp_path, full=False, monkeypatch=monkeypatch)
    assert seen["done"]["result"]["stopReason"] == "end_turn"
    assert len(seen["images"]) == 1
    assert seen["images"][0][0].mime_type == "image/png"
    assert "web_fetch" not in seen["tools"]
    assert f"Folder on disk: {repo.resolve()}" in seen["system"]


def test_supervisor_turn_gets_web_fetch_at_full_access(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    repo = _init_repo(tmp_path / "repo")
    seen = _run_turn(repo, tmp_path, full=True, monkeypatch=monkeypatch)
    assert "web_fetch" in seen["tools"]
    assert "web_search" in seen["tools"]  # keyless DuckDuckGo by default (#664)
    assert "start_thread" in seen["tools"]
    assert "shell" not in seen["tools"]


def test_continued_chat_gets_the_current_prompt(tmp_path: Path) -> None:
    """A chat started under an older prompt still learns the folder path (#634 follow-up)."""
    from agent_forge.agent.models import AgentConfig
    from agent_forge.agent.runner import _prepare_agent_run_for_task
    from agent_forge.agent.session import DevSession
    from agent_forge.llm.base import Message, Role
    from agent_forge.sandbox.base import SandboxConfig

    stale = Message(role=Role.SYSTEM, content="Old prompt without the folder path.")
    session = DevSession(repo_path=str(tmp_path))
    session.messages = [
        stale,
        Message(role=Role.USER, content="project path"),
        Message(role=Role.ASSISTANT, content="I can't see the full path."),
    ]
    fresh = build_supervisor_prompt(tmp_path, web="search")
    run = _prepare_agent_run_for_task(
        "project path",
        str(tmp_path),
        ToolRegistry(),
        SandboxConfig(),
        AgentConfig(),
        run_id=None,
        active_context=None,
        prompt_scope=None,
        report_schema=None,
        discover_extensions=False,
        dev_session=session,
        system_prompt=fresh,
    )
    assert run.messages[0].content == fresh
    assert f"Folder on disk: {tmp_path.resolve()}" in run.messages[0].content
    assert [m.content for m in run.messages[1:]] == [
        "project path",
        "I can't see the full path.",
        "project path",
    ]
    assert session.messages[0] is stale  # the stored conversation is not rewritten


def test_switching_to_full_access_mid_chat_turns_on_the_web(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Raising the access level in an ongoing chat gives the next turn web tools and says so."""
    repo = _init_repo(tmp_path / "repo")
    monkeypatch.setattr(
        "agent_forge.orchestration.super_agent_store.USER_CONFIG_DIR", tmp_path / "user-cfg"
    )
    monkeypatch.setenv("AGENT_FORGE_ACP_PREFERENCES_FILE", str(tmp_path / "prefs.json"))
    calls: list[dict[str, Any]] = []

    async def _complete(messages: list[Any], **kwargs: Any) -> LLMResponse:
        calls.append(
            {
                "system": messages[0].content,
                "tools": {getattr(t, "name", None) for t in kwargs.get("tools") or []},
            }
        )
        return LLMResponse(
            content="Done.", tool_calls=[], usage=TokenUsage(1, 1, 2), finish_reason="stop"
        )

    llm = AsyncMock()
    llm.complete.side_effect = _complete

    async def scenario() -> None:
        server = ACPServer(
            config=ForgeConfig(),
            session_store=SessionStore(base_dir=tmp_path / "sessions"),
            provider_factory=lambda _p, _k: llm,
            provider_override="anthropic",
            model_override="claude-haiku-5-5",
        )
        server.share_thread_service(ThreadService(dispatch_fn=_FakeWorkers()))
        reader, writer = _QueueReader(), _QueueWriter()
        task = asyncio.create_task(server.serve(reader, writer))

        async def call(rid: int, method: str, params: dict[str, Any]) -> dict[str, Any]:
            await reader.feed({"jsonrpc": "2.0", "id": rid, "method": method, "params": params})
            _, reply = await _collect_until_id(writer, rid)
            return reply

        await call(1, "initialize", {})
        created = await call(
            2,
            "session/new",
            {"cwd": str(repo), "_meta": {"agentForge": {"role": "supervisor"}}},
        )
        sid = created["result"]["sessionId"]
        text = [{"type": "text", "text": "Find a lion picture."}]
        await call(3, "session/prompt", {"sessionId": sid, "prompt": text})
        await call(
            4,
            "session/set_config_option",
            {"sessionId": sid, "configId": "access", "value": "full"},
        )
        await call(5, "session/prompt", {"sessionId": sid, "prompt": text})
        await reader.close()
        await task

    asyncio.run(scenario())
    first, second = calls[0], calls[-1]
    assert "web_search" not in first["tools"]
    assert "Full access level turns on web access" in first["system"]
    assert {"web_search", "web_fetch"} <= second["tools"]
    assert "web_search searches the web" in second["system"]
    assert "Full access level turns on web access" not in second["system"]


def test_supervisor_checks_what_it_points_workers_to(tmp_path: Path) -> None:
    prompt = build_supervisor_prompt(tmp_path)
    assert "cannot find, ask them instead of" in " ".join(prompt.split())
