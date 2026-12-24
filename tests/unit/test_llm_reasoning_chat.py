"""DeepSeek, Moonshot (Kimi) and Mistral adapters over Chat Completions."""

from __future__ import annotations

import json
from typing import Any

import httpx
import pytest
import respx

from agent_forge.acp.model_options import model_option_meta
from agent_forge.config import KEY_FALLBACK_MODELS, ForgeConfig, load_config
from agent_forge.llm.anthropic import AnthropicProvider
from agent_forge.llm.base import (
    ImageContent,
    LLMConfig,
    LLMResponse,
    Message,
    Role,
    ToolCall,
    ToolDefinition,
)
from agent_forge.llm.errors import LLMAuthError
from agent_forge.llm.factory import create_provider
from agent_forge.llm.openai import OpenAIProvider

VENDORS = {
    "deepseek": ("https://api.deepseek.com", "deepseek-flash"),
    "moonshot": ("https://api.moonshot.ai/v1", "kimi-k3.1-pro"),
    "mistral": ("https://api.mistral.ai/v1", "mistral-5-nano"),
}
TOOL = ToolDefinition(name="read_file", description="Read", parameters={"type": "object"})
CALL = ToolCall(id="call_0123456789", name="read_file", arguments={"path": "a.py"})
USAGE = {
    "prompt_tokens": 100,
    "completion_tokens": 20,
    "total_tokens": 120,
    "prompt_tokens_details": {"cached_tokens": 60},
}


def _history(blocks: list[dict[str, Any]] | None) -> list[Message]:
    return [
        Message(role=Role.USER, content="read a.py"),
        Message(role=Role.ASSISTANT, content="", tool_calls=[CALL], reasoning_blocks=blocks),
        Message(role=Role.TOOL, content="x = 1", tool_call_id=CALL.id),
        Message(role=Role.USER, content="and now?"),
    ]


async def _sent(
    vendor: str,
    messages: list[Message],
    tools: list[ToolDefinition] | None = None,
    **config: Any,
) -> tuple[dict[str, Any], LLMResponse]:
    """Return the request body one ``complete`` call sends, and its parsed reply."""
    base_url, model = VENDORS[vendor]
    reply = {"choices": [{"message": {"content": "ok"}, "finish_reason": "stop"}], "usage": USAGE}
    with respx.mock:
        route = respx.post(f"{base_url}/chat/completions").respond(json=reply)
        provider = create_provider(vendor, "k")
        result = await provider.complete(messages, tools, LLMConfig(model=model, **config))
        await provider.close()
    assert route.calls.last.request.headers["authorization"] == "Bearer k"
    return json.loads(route.calls.last.request.content), result


async def _stream(vendor: str, deltas: list[dict[str, Any]]) -> tuple[dict[str, Any], list[Any]]:
    base_url, model = VENDORS[vendor]
    events: list[dict[str, Any]] = [{"id": "r1", "choices": [{"delta": d}]} for d in deltas]
    events.append({"choices": [{"delta": {}, "finish_reason": "stop"}], "usage": USAGE})
    sse = "".join(f"data: {json.dumps(e)}\n\n" for e in events) + "data: [DONE]\n\n"
    with respx.mock:
        route = respx.post(f"{base_url}/chat/completions").respond(text=sse)
        provider = create_provider(vendor, "k")
        chunks = [
            c
            async for c in provider.stream(
                [Message(role=Role.USER, content="hi")], None, LLMConfig(model=model)
            )
        ]
        await provider.close()
    return json.loads(route.calls.last.request.content), chunks


@pytest.mark.parametrize("vendor", VENDORS)
async def test_request_leaves_out_sampling_and_maps_effort(vendor: str) -> None:
    body, result = await _sent(
        vendor, _history(None), [TOOL], max_tokens=900, reasoning_effort="medium"
    )
    assert not {"temperature", "top_p"} & body.keys()
    assert body["reasoning_effort"] == "high"
    cap = "max_completion_tokens" if vendor == "moonshot" else "max_tokens"
    assert body[cap] == 900
    assert len({"max_tokens", "max_completion_tokens"} & body.keys()) == 1
    assert body["tools"][0]["function"]["name"] == "read_file"
    assert result.usage.cached_prompt_tokens == 60

    body, _ = await _sent(vendor, _history(None))
    assert "reasoning_effort" not in body


@pytest.mark.parametrize("vendor", ["deepseek", "moonshot"])
async def test_every_assistant_turn_gives_its_reasoning_back(vendor: str) -> None:
    body, _ = await _sent(vendor, _history([{"type": "reasoning_content", "text": "look"}]))
    assert body["messages"][1]["reasoning_content"] == "look"
    # A turn another vendor's model wrote has none these APIs can read.
    body, _ = await _sent(vendor, _history([{"type": "thinking", "thinking": "x"}]))
    assert body["messages"][1]["reasoning_content"] == " "


async def test_mistral_history_follows_its_rules() -> None:
    body, _ = await _sent("mistral", _history([{"type": "reasoning_content", "text": "look"}]))
    _, assistant, tool, bridge, user = body["messages"]
    assert assistant["content"] == [
        {"type": "thinking", "thinking": [{"type": "text", "text": "look"}]}
    ]
    assert "reasoning_content" not in assistant
    call_id = assistant["tool_calls"][0]["id"]
    assert len(call_id) == 9
    assert call_id.isalnum()
    assert tool["tool_call_id"] == call_id
    assert (bridge["role"], user["role"]) == ("assistant", "user")


async def test_mistral_keeps_its_own_call_ids_and_sends_the_cache_key() -> None:
    call = ToolCall(id="aB3dE5gH7", name="read_file", arguments={})
    history = [
        Message(role=Role.ASSISTANT, content="", tool_calls=[call]),
        Message(role=Role.TOOL, content="1", tool_call_id=call.id),
    ]
    body, _ = await _sent("mistral", history, cache_key="run-1")
    assert body["messages"][1]["tool_call_id"] == "aB3dE5gH7"
    assert body["prompt_cache_key"] == "run-1"


@pytest.mark.parametrize("vendor", VENDORS)
async def test_a_turn_cut_off_mid_thought_still_has_content(vendor: str) -> None:
    body, _ = await _sent(vendor, [Message(role=Role.ASSISTANT, content="")])
    assert body["messages"][0]["content"] == " "


@pytest.mark.parametrize("vendor", ["deepseek", "moonshot"])
async def test_stream_joins_reasoning_into_one_block(vendor: str) -> None:
    body, chunks = await _stream(
        vendor, [{"reasoning_content": "Let me "}, {"reasoning_content": "see."}, {"content": "Hi"}]
    )
    assert body["stream_options"] == {"include_usage": True}
    assert "".join(c.content or "" for c in chunks) == "Hi"
    assert [b for c in chunks for b in c.reasoning_blocks] == [
        {"type": "reasoning_content", "text": "Let me see."}
    ]
    assert any(c.usage.total_tokens == 120 for c in chunks)


async def test_mistral_stream_splits_thinking_from_the_answer() -> None:
    def thinking(text: str) -> dict[str, Any]:
        return {"type": "thinking", "thinking": [{"type": "text", "text": text}]}

    body, chunks = await _stream(
        "mistral",
        [
            {"content": [thinking("Let me ")]},
            {"content": [thinking("see."), {"type": "text", "text": "H"}]},
            {"content": "i"},
        ],
    )
    assert "stream_options" not in body
    assert "".join(c.content or "" for c in chunks) == "Hi"
    assert [b["text"] for c in chunks for b in c.reasoning_blocks] == ["Let me see."]


async def test_schema_replies_use_what_each_vendor_supports() -> None:
    schema = {"type": "object", "properties": {"a": {"type": "string"}}}
    ask = [Message(role=Role.USER, content="hi")]
    body, _ = await _sent("deepseek", ask, response_schema=schema)
    assert body["response_format"] == {"type": "json_object"}
    assert "schema" in body["messages"][0]["content"]
    body, _ = await _sent("moonshot", ask, response_schema=schema)
    assert body["response_format"]["type"] == "json_schema"


@respx.mock
async def test_errors_name_the_vendor() -> None:
    respx.post("https://api.deepseek.com/chat/completions").respond(401, json={})
    with pytest.raises(LLMAuthError, match="DeepSeek authentication failed"):
        await create_provider("deepseek", "k").complete([Message(role=Role.USER, content="hi")])


def test_other_vendors_do_not_receive_this_reasoning() -> None:
    """Switching a conversation to Claude or GPT leaves plain-text reasoning behind."""
    history = _history([{"type": "reasoning_content", "text": "look"}])
    _, claude = AnthropicProvider._messages_to_anthropic(history)
    assert [block["type"] for block in claude[1]["content"]] == ["tool_use"]
    _, items = OpenAIProvider._messages_to_responses_input(history)
    assert {item["type"] for item in items} == {"message", "function_call", "function_call_output"}


@pytest.mark.parametrize(
    ("vendor", "model", "company", "prices", "vision"),
    [
        ("deepseek", "deepseek-flash", "DeepSeek", (0.3, 1.2), True),
        ("deepseek", "deepseek-v4-pro", "DeepSeek", (1.32, 3.96), False),
        ("moonshot", "kimi-k3.1-pro", "Moonshot AI", (2, 10), True),
        ("mistral", "mistral-5-nano", "Mistral AI", (0.105, 0.3), True),
    ],
)
def test_models_have_a_company_price_and_context(
    vendor: str, model: str, company: str, prices: tuple[float, float], vision: bool
) -> None:
    details = model_option_meta(model, vendor, {})["agentForge"]
    assert details["company"] == company
    assert (details["inputPerMillion"], details["outputPerMillion"]) == prices
    caps = create_provider(vendor, "k").capabilities(model)
    assert caps.max_context_tokens >= 1_000_000
    assert caps.vision is vision


@pytest.mark.parametrize("vendor", VENDORS)
def test_a_lone_key_picks_the_vendor(
    vendor: str, monkeypatch: pytest.MonkeyPatch, tmp_path
) -> None:
    key_env = ForgeConfig().providers[vendor].api_key_env
    monkeypatch.setenv(key_env, "k")
    config = load_config(project_path=tmp_path / "none.toml", user_path=tmp_path / "none.toml")
    assert config.agent.default_provider == vendor
    assert config.agent.default_model == KEY_FALLBACK_MODELS[vendor] == VENDORS[vendor][1]


async def test_images_go_out_as_content_parts() -> None:
    message = Message(
        role=Role.USER, content="see", images=[ImageContent(mime_type="image/png", data="QQ==")]
    )
    body, _ = await _sent("moonshot", [message])
    assert body["messages"][0]["content"][1]["image_url"]["url"].startswith("data:image/png")


def test_base_url_can_point_at_another_region() -> None:
    provider = create_provider("moonshot", "k", base_url="https://api.moonshot.cn/v1")
    assert isinstance(provider, OpenAIProvider)
    assert provider._client.base_url == httpx.URL("https://api.moonshot.cn/v1/")
