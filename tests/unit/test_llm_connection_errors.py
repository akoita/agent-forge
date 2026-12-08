"""Providers turn an unreachable endpoint into ``LLMConnectionError`` (#464)."""

from __future__ import annotations

from typing import TYPE_CHECKING, Any

import httpx
import pytest
import respx

from agent_forge.llm import retry as retry_module
from agent_forge.llm.anthropic import AnthropicProvider
from agent_forge.llm.base import LLMConfig, LLMProvider, Message, Role
from agent_forge.llm.errors import LLMConnectionError, LLMTimeoutError, connection_error_message
from agent_forge.llm.gemini import GeminiProvider
from agent_forge.llm.openai import OpenAIProvider
from agent_forge.llm.retry import CONNECT_RETRIES, is_connection_error, request_timeout

if TYPE_CHECKING:
    from collections.abc import Callable

_BASE = "http://127.0.0.1:9/v1"

_PROVIDERS: list[tuple[str, Callable[[], LLMProvider], str]] = [
    ("Anthropic", lambda: AnthropicProvider("k", base_url=_BASE), f"{_BASE}/messages"),
    (
        "OpenAI",
        lambda: OpenAIProvider("k", base_url=_BASE, api_mode="chat_completions"),
        f"{_BASE}/chat/completions",
    ),
    (
        "Gemini",
        lambda: GeminiProvider("k", base_url=_BASE),
        f"{_BASE}/v1beta/models/m:generateContent",
    ),
]


@pytest.fixture(autouse=True)
def _no_sleep(monkeypatch: pytest.MonkeyPatch) -> None:
    async def instant(_seconds: float) -> None:
        return None

    monkeypatch.setattr(retry_module.asyncio, "sleep", instant)


def _messages() -> list[Message]:
    return [Message(role=Role.USER, content="hi")]


@pytest.mark.parametrize(("name", "factory", "url"), _PROVIDERS)
@respx.mock
@pytest.mark.asyncio
async def test_refused_connection_retries_briefly_then_raises(
    name: str, factory: Callable[[], LLMProvider], url: str
) -> None:
    route = respx.post(url).mock(side_effect=httpx.ConnectError("All connection attempts failed"))
    provider = factory()
    with pytest.raises(LLMConnectionError, match=f"Could not reach {name} at {_BASE}"):
        await provider.complete(_messages(), config=LLMConfig(model="m", max_retries=5))
    await provider.close()
    assert route.call_count == CONNECT_RETRIES + 1


@pytest.mark.parametrize(("name", "factory", "url"), _PROVIDERS)
@respx.mock
@pytest.mark.asyncio
async def test_connection_retries_work_even_with_no_status_retries(
    name: str, factory: Callable[[], LLMProvider], url: str
) -> None:
    ok: dict[str, Any] = {
        "Anthropic": {
            "content": [{"type": "text", "text": "hello"}],
            "stop_reason": "end_turn",
            "usage": {"input_tokens": 1, "output_tokens": 1},
        },
        "OpenAI": {
            "choices": [
                {"message": {"role": "assistant", "content": "hello"}, "finish_reason": "stop"}
            ],
            "usage": {"prompt_tokens": 1, "completion_tokens": 1, "total_tokens": 2},
        },
        "Gemini": {
            "candidates": [{"content": {"parts": [{"text": "hello"}]}, "finishReason": "STOP"}],
            "usageMetadata": {"promptTokenCount": 1, "candidatesTokenCount": 1},
        },
    }[name]
    route = respx.post(url).mock(
        side_effect=[httpx.ConnectError("blip"), httpx.Response(200, json=ok)]
    )
    provider = factory()
    resp = await provider.complete(_messages(), config=LLMConfig(model="m", max_retries=0))
    await provider.close()
    assert route.call_count == 2
    assert resp.content == "hello"


@pytest.mark.parametrize(("name", "factory", "url"), _PROVIDERS)
@respx.mock
@pytest.mark.asyncio
async def test_dropped_stream_raises_connection_error(
    name: str, factory: Callable[[], LLMProvider], url: str
) -> None:
    stream_url = url.replace(":generateContent", ":streamGenerateContent")
    respx.post(stream_url).mock(side_effect=httpx.ReadError("connection reset by peer"))
    provider = factory()
    with pytest.raises(LLMConnectionError, match="connection reset by peer"):
        async for _ in provider.stream(_messages(), config=LLMConfig(model="m")):
            pass
    await provider.close()


@respx.mock
@pytest.mark.asyncio
async def test_slow_stream_still_raises_timeout() -> None:
    respx.post(f"{_BASE}/messages").mock(side_effect=httpx.ReadTimeout("slow"))
    provider = AnthropicProvider("k", base_url=_BASE)
    with pytest.raises(LLMTimeoutError):
        async for _ in provider.stream(_messages(), config=LLMConfig(model="m")):
            pass
    await provider.close()


def test_connection_error_classification() -> None:
    assert is_connection_error(httpx.ConnectError("x"))
    assert is_connection_error(httpx.ConnectTimeout("x"))
    assert is_connection_error(httpx.RemoteProtocolError("x"))
    assert not is_connection_error(httpx.ReadTimeout("x"))
    assert not is_connection_error(ValueError("x"))


def test_request_timeout_connects_quickly() -> None:
    timeout = request_timeout(120)
    assert timeout.read == 120
    assert timeout.connect == 15
    assert request_timeout(5).connect == 5


def test_connection_error_message_hides_query_keys() -> None:
    message = connection_error_message(
        "Gemini", _BASE, httpx.ConnectError("GET /x?key=SECRET&alt=sse")
    )
    assert "SECRET" not in message
    assert "key=***" in message
