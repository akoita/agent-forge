"""Streamed requests must surface HTTP errors cleanly and retry transient ones."""

from __future__ import annotations

import json
from typing import TYPE_CHECKING

import httpx
import pytest
import respx

from agent_forge.llm.anthropic import AnthropicProvider
from agent_forge.llm.base import LLMConfig, LLMProvider, Message, Role
from agent_forge.llm.errors import LLMRateLimitError, LLMResponseError
from agent_forge.llm.gemini import GeminiProvider
from agent_forge.llm.openai import OpenAIProvider

if TYPE_CHECKING:
    from collections.abc import Callable

_PROVIDERS: list[tuple[str, Callable[[], LLMProvider], str]] = [
    ("gemini", lambda: GeminiProvider(api_key="k"), "https://generativelanguage.googleapis.com"),
    ("openai", lambda: OpenAIProvider(api_key="k"), "https://api.openai.com"),
    ("anthropic", lambda: AnthropicProvider(api_key="k"), "https://api.anthropic.com"),
]


@pytest.fixture(autouse=True)
def _no_backoff(monkeypatch: pytest.MonkeyPatch) -> None:
    async def _instant(_delay: float) -> None:
        return None

    monkeypatch.setattr("asyncio.sleep", _instant)


async def _drain(provider: LLMProvider, config: LLMConfig) -> list[object]:
    messages = [Message(role=Role.USER, content="hi")]
    return [chunk async for chunk in provider.stream(messages, config=config)]


@pytest.mark.asyncio
@pytest.mark.parametrize(("name", "factory", "host"), _PROVIDERS, ids=[p[0] for p in _PROVIDERS])
@respx.mock
async def test_stream_http_error_reports_body_detail(
    name: str, factory: Callable[[], LLMProvider], host: str
) -> None:
    respx.post(url__startswith=host).respond(
        400, json={"error": {"message": "model not found: nope"}}
    )
    with pytest.raises(LLMResponseError, match="400"):
        await _drain(factory(), LLMConfig(model="nope", max_retries=0))


@pytest.mark.asyncio
@pytest.mark.parametrize(("name", "factory", "host"), _PROVIDERS, ids=[p[0] for p in _PROVIDERS])
@respx.mock
async def test_stream_exhausted_retryable_status_raises_llm_error(
    name: str, factory: Callable[[], LLMProvider], host: str
) -> None:
    route = respx.post(url__startswith=host).respond(503, text="overloaded")
    with pytest.raises(LLMResponseError, match="503"):
        await _drain(factory(), LLMConfig(model="m", max_retries=2))
    assert route.call_count == 3


@pytest.mark.asyncio
@respx.mock
async def test_gemini_stream_retries_transient_503_then_streams() -> None:
    chunk = {
        "candidates": [{"content": {"parts": [{"text": "ok"}]}, "finishReason": "STOP"}],
        "usageMetadata": {"promptTokenCount": 1, "candidatesTokenCount": 1},
    }
    sse = f"data: {json.dumps(chunk)}\n\n"
    route = respx.post(url__startswith="https://generativelanguage.googleapis.com").mock(
        side_effect=[httpx.Response(503, text="busy"), httpx.Response(200, text=sse)]
    )
    chunks = await _drain(GeminiProvider(api_key="k"), LLMConfig(model="m", max_retries=2))
    assert route.call_count == 2
    assert [getattr(c, "content", None) for c in chunks] == ["ok"]


@pytest.mark.asyncio
@pytest.mark.parametrize("streamed", [True, False], ids=["stream", "complete"])
@respx.mock
async def test_gemini_daily_quota_fails_fast_without_retries(streamed: bool) -> None:
    body = {
        "error": {
            "code": 429,
            "status": "RESOURCE_EXHAUSTED",
            "message": "You exceeded your current quota, please check your plan and billing.",
        }
    }
    route = respx.post(url__startswith="https://generativelanguage.googleapis.com").respond(
        429, json=body
    )
    provider = GeminiProvider(api_key="k")
    config = LLMConfig(model="m", max_retries=5)
    messages = [Message(role=Role.USER, content="hi")]
    call = _drain(provider, config) if streamed else provider.complete(messages, config=config)
    with pytest.raises(LLMRateLimitError, match="quota exhausted"):
        await call
    assert route.call_count == 1
