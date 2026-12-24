"""Unit tests for the Anthropic LLM provider adapter.

Uses respx to mock httpx requests to the Anthropic Messages API.
"""

from __future__ import annotations

import asyncio
import json
from typing import Any

import httpx
import pytest
import respx

from agent_forge.llm.anthropic import AnthropicProvider
from agent_forge.llm.base import (
    LLMConfig,
    Message,
    Role,
    ToolCall,
    ToolDefinition,
)
from agent_forge.llm.errors import (
    LLMAuthError,
    LLMRateLimitError,
    LLMRefusalError,
    LLMResponseError,
    LLMTimeoutError,
)
from agent_forge.llm.factory import create_provider

_ANTHROPIC_URL = "https://api.anthropic.com/v1"
_MODEL = "claude-sonnet-4-6"
_MESSAGES_URL = f"{_ANTHROPIC_URL}/messages"


def _text_response(text: str) -> dict[str, object]:
    """Build a minimal Anthropic text response."""
    return {
        "content": [{"type": "text", "text": text}],
        "stop_reason": "end_turn",
        "usage": {"input_tokens": 10, "output_tokens": 5},
    }


def _tool_use_response(name: str, args: dict[str, object]) -> dict[str, object]:
    """Build an Anthropic tool_use response."""
    return {
        "content": [
            {
                "type": "tool_use",
                "id": "toolu_abc123",
                "name": name,
                "input": args,
            }
        ],
        "stop_reason": "tool_use",
        "usage": {"input_tokens": 20, "output_tokens": 10},
    }


# ---------------------------------------------------------------------------
# Provider Construction
# ---------------------------------------------------------------------------


class TestAnthropicProvider:
    """Tests for AnthropicProvider construction and lifecycle."""

    def test_create_provider(self) -> None:
        provider = AnthropicProvider(api_key="test-key")
        assert isinstance(provider, AnthropicProvider)

    def test_factory(self) -> None:
        provider = create_provider("anthropic", api_key="test-key")
        assert isinstance(provider, AnthropicProvider)


# ---------------------------------------------------------------------------
# Complete
# ---------------------------------------------------------------------------


class TestAnthropicComplete:
    """Tests for AnthropicProvider.complete()."""

    @respx.mock
    @pytest.mark.asyncio
    async def test_text_completion(self) -> None:
        respx.post(_MESSAGES_URL).respond(200, json=_text_response("Hello world!"))

        provider = AnthropicProvider(api_key="test-key")
        config = LLMConfig(model=_MODEL)
        messages = [Message(role=Role.USER, content="Say hello")]

        resp = await provider.complete(messages, config=config)

        assert resp.content == "Hello world!"
        assert resp.finish_reason == "stop"
        assert resp.usage.prompt_tokens == 10
        assert resp.usage.completion_tokens == 5
        assert resp.usage.total_tokens == 15
        assert resp.model == _MODEL
        assert resp.tool_calls == []

    @respx.mock
    @pytest.mark.asyncio
    async def test_tool_use_completion(self) -> None:
        respx.post(_MESSAGES_URL).respond(
            200,
            json=_tool_use_response("read_file", {"path": "main.py"}),
        )

        provider = AnthropicProvider(api_key="test-key")
        tools = [
            ToolDefinition(
                name="read_file",
                description="Read a file",
                parameters={
                    "type": "object",
                    "properties": {"path": {"type": "string"}},
                },
            )
        ]
        messages = [Message(role=Role.USER, content="Read main.py")]
        config = LLMConfig(model=_MODEL)

        resp = await provider.complete(messages, tools=tools, config=config)

        assert resp.content is None
        assert len(resp.tool_calls) == 1
        assert resp.tool_calls[0].name == "read_file"
        assert resp.tool_calls[0].arguments == {"path": "main.py"}
        assert resp.tool_calls[0].id == "toolu_abc123"
        assert resp.finish_reason == "tool_calls"

    @respx.mock
    @pytest.mark.asyncio
    async def test_system_message_handled(self) -> None:
        respx.post(_MESSAGES_URL).respond(200, json=_text_response("I understand."))

        provider = AnthropicProvider(api_key="test-key")
        messages = [
            Message(role=Role.SYSTEM, content="You are a coding assistant."),
            Message(role=Role.USER, content="Hello"),
        ]
        config = LLMConfig(model=_MODEL)

        resp = await provider.complete(messages, config=config)
        assert resp.content == "I understand."

        # Verify system as top-level field (not in messages)
        request = respx.calls[0].request
        body = json.loads(request.content)
        assert body["system"] == "You are a coding assistant."
        assert all(m["role"] != "system" for m in body["messages"])

    @respx.mock
    @pytest.mark.asyncio
    async def test_tool_result_message(self) -> None:
        respx.post(_MESSAGES_URL).respond(
            200,
            json=_text_response("The file contains a function."),
        )

        provider = AnthropicProvider(api_key="test-key")
        messages = [
            Message(role=Role.USER, content="Read main.py"),
            Message(
                role=Role.TOOL,
                content="def main(): pass",
                tool_call_id="toolu_abc",
            ),
        ]
        config = LLMConfig(model=_MODEL)

        resp = await provider.complete(messages, config=config)
        assert resp.content == "The file contains a function."

        # Verify tool_result content block in request
        request = respx.calls[0].request
        body = json.loads(request.content)
        tool_msg = body["messages"][1]
        assert tool_msg["role"] == "user"
        assert tool_msg["content"][0]["type"] == "tool_result"
        assert tool_msg["content"][0]["tool_use_id"] == "toolu_abc"

    @respx.mock
    @pytest.mark.asyncio
    async def test_tools_in_request_body(self) -> None:
        respx.post(_MESSAGES_URL).respond(200, json=_text_response("ok"))

        provider = AnthropicProvider(api_key="test-key")
        tools = [
            ToolDefinition(
                name="read_file",
                description="Read a file",
                parameters={
                    "type": "object",
                    "properties": {"path": {"type": "string"}},
                },
            )
        ]
        messages = [Message(role=Role.USER, content="Hello")]
        config = LLMConfig(model=_MODEL)

        await provider.complete(messages, tools=tools, config=config)

        request = respx.calls[0].request
        body = json.loads(request.content)
        assert len(body["tools"]) == 1
        assert body["tools"][0]["name"] == "read_file"
        assert "input_schema" in body["tools"][0]

    @respx.mock
    @pytest.mark.asyncio
    async def test_assistant_tool_use_serialization(self) -> None:
        respx.post(_MESSAGES_URL).respond(200, json=_text_response("Done"))

        provider = AnthropicProvider(api_key="test-key")
        messages = [
            Message(role=Role.USER, content="Read file"),
            Message(
                role=Role.ASSISTANT,
                content=None,
                tool_calls=[
                    ToolCall(
                        id="toolu_1",
                        name="read_file",
                        arguments={"path": "foo.py"},
                    )
                ],
            ),
            Message(
                role=Role.TOOL,
                content="file contents",
                tool_call_id="toolu_1",
            ),
        ]
        config = LLMConfig(model=_MODEL)

        await provider.complete(messages, config=config)

        request = respx.calls[0].request
        body = json.loads(request.content)
        assistant_msg = body["messages"][1]
        assert assistant_msg["role"] == "assistant"
        tool_use_block = [b for b in assistant_msg["content"] if b["type"] == "tool_use"]
        assert len(tool_use_block) == 1
        assert tool_use_block[0]["id"] == "toolu_1"

    @respx.mock
    @pytest.mark.asyncio
    async def test_anthropic_version_header(self) -> None:
        respx.post(_MESSAGES_URL).respond(200, json=_text_response("ok"))

        provider = AnthropicProvider(api_key="test-key")
        messages = [Message(role=Role.USER, content="Hello")]
        config = LLMConfig(model=_MODEL)

        await provider.complete(messages, config=config)

        request = respx.calls[0].request
        assert request.headers["anthropic-version"] == "2023-06-01"
        assert request.headers["x-api-key"] == "test-key"


# ---------------------------------------------------------------------------
# Error Handling
# ---------------------------------------------------------------------------


class TestAnthropicErrors:
    """Tests for error handling and retry logic."""

    @pytest.fixture(autouse=True)
    def _instant_backoff(self, monkeypatch: pytest.MonkeyPatch) -> list[float]:
        """Skip real backoff waits; retries took about a minute per test."""
        waits: list[float] = []

        async def _sleep(seconds: float) -> None:
            waits.append(seconds)

        monkeypatch.setattr(asyncio, "sleep", _sleep)
        return waits

    @respx.mock
    @pytest.mark.asyncio
    async def test_auth_error(self) -> None:
        respx.post(_MESSAGES_URL).respond(
            401,
            json={"error": {"message": "unauthorized"}},
        )

        provider = AnthropicProvider(api_key="bad-key")
        messages = [Message(role=Role.USER, content="Hello")]
        config = LLMConfig(model=_MODEL)

        with pytest.raises(LLMAuthError, match="authentication failed"):
            await provider.complete(messages, config=config)

    @respx.mock
    @pytest.mark.asyncio
    async def test_forbidden_is_not_called_a_bad_key(self) -> None:
        """A 403 quotes the provider instead of blaming the key (#710)."""
        respx.post(_MESSAGES_URL).respond(
            403,
            json={
                "error": {
                    "type": "permission_error",
                    "message": "Access restricted by network policy.",
                }
            },
        )

        provider = AnthropicProvider(api_key="good-key")
        messages = [Message(role=Role.USER, content="Hello")]

        with pytest.raises(LLMAuthError) as exc:
            await provider.complete(messages, config=LLMConfig(model=_MODEL))
        assert "refused the request (HTTP 403): Access restricted by network policy" in str(
            exc.value
        )
        assert "authentication failed" not in str(exc.value)

    @respx.mock
    @pytest.mark.asyncio
    async def test_rate_limit_exhausts_retries(self) -> None:
        respx.post(_MESSAGES_URL).respond(
            429,
            json={"error": {"message": "rate limited"}},
        )

        provider = AnthropicProvider(api_key="test-key")
        messages = [Message(role=Role.USER, content="Hello")]
        config = LLMConfig(model=_MODEL)

        with pytest.raises(LLMRateLimitError, match="rate limit"):
            await provider.complete(messages, config=config)

        assert len(respx.calls) == 6

    @respx.mock
    @pytest.mark.asyncio
    async def test_rate_limit_retries_then_succeeds(self) -> None:
        route = respx.post(_MESSAGES_URL)
        route.side_effect = [
            httpx.Response(429, json={"error": {"message": "rate limited"}}),
            httpx.Response(429, json={"error": {"message": "rate limited"}}),
            httpx.Response(200, json=_text_response("Success!")),
        ]

        provider = AnthropicProvider(api_key="test-key")
        messages = [Message(role=Role.USER, content="Hello")]
        config = LLMConfig(model=_MODEL)

        resp = await provider.complete(messages, config=config)
        assert resp.content == "Success!"
        assert len(respx.calls) == 3

    @respx.mock
    @pytest.mark.asyncio
    async def test_timeout_error(self) -> None:
        respx.post(_MESSAGES_URL).mock(side_effect=httpx.ReadTimeout("timeout"))

        provider = AnthropicProvider(api_key="test-key")
        messages = [Message(role=Role.USER, content="Hello")]
        config = LLMConfig(model=_MODEL, timeout_seconds=1)

        with pytest.raises(LLMTimeoutError, match="timed out"):
            await provider.complete(messages, config=config)

    @respx.mock
    @pytest.mark.asyncio
    async def test_server_error_retries(self) -> None:
        route = respx.post(_MESSAGES_URL)
        route.side_effect = [
            httpx.Response(500, text="Internal Server Error"),
            httpx.Response(200, json=_text_response("Recovered")),
        ]

        provider = AnthropicProvider(api_key="test-key")
        messages = [Message(role=Role.USER, content="Hello")]
        config = LLMConfig(model=_MODEL)

        resp = await provider.complete(messages, config=config)
        assert resp.content == "Recovered"

    @respx.mock
    @pytest.mark.asyncio
    async def test_overloaded_retries(self) -> None:
        """HTTP 529 (overloaded) is retryable for Anthropic."""
        route = respx.post(_MESSAGES_URL)
        route.side_effect = [
            httpx.Response(529, text="Overloaded"),
            httpx.Response(200, json=_text_response("Back")),
        ]

        provider = AnthropicProvider(api_key="test-key")
        messages = [Message(role=Role.USER, content="Hello")]
        config = LLMConfig(model=_MODEL)

        resp = await provider.complete(messages, config=config)
        assert resp.content == "Back"

    @respx.mock
    @pytest.mark.asyncio
    async def test_malformed_json_retries(self) -> None:
        route = respx.post(_MESSAGES_URL)
        route.side_effect = [
            httpx.Response(200, text="not json"),
            httpx.Response(200, json=_text_response("Fixed")),
        ]

        provider = AnthropicProvider(api_key="test-key")
        messages = [Message(role=Role.USER, content="Hello")]
        config = LLMConfig(model=_MODEL)

        resp = await provider.complete(messages, config=config)
        assert resp.content == "Fixed"

    @respx.mock
    @pytest.mark.asyncio
    async def test_malformed_json_exhausts_retries(self) -> None:
        respx.post(_MESSAGES_URL).respond(200, text="not json at all")

        provider = AnthropicProvider(api_key="test-key")
        messages = [Message(role=Role.USER, content="Hello")]
        config = LLMConfig(model=_MODEL)

        with pytest.raises(LLMResponseError, match="Malformed JSON"):
            await provider.complete(messages, config=config)

    @respx.mock
    @pytest.mark.asyncio
    async def test_empty_content(self) -> None:
        respx.post(_MESSAGES_URL).respond(
            200,
            json={
                "content": [],
                "stop_reason": "end_turn",
                "usage": {"input_tokens": 0, "output_tokens": 0},
            },
        )

        provider = AnthropicProvider(api_key="test-key")
        messages = [Message(role=Role.USER, content="Hello")]
        config = LLMConfig(model=_MODEL)

        resp = await provider.complete(messages, config=config)
        assert resp.content is None
        assert resp.finish_reason == "stop"


class TestAnthropicStreaming:
    """Streamed Messages API turns must keep tool inputs, thinking and usage."""

    @respx.mock
    @pytest.mark.asyncio
    async def test_stream_reassembles_tool_use_thinking_and_usage(self) -> None:
        events = [
            {
                "type": "message_start",
                "message": {
                    "id": "msg_1",
                    "model": _MODEL,
                    "usage": {"input_tokens": 40, "output_tokens": 1},
                },
            },
            {
                "type": "content_block_start",
                "index": 0,
                "content_block": {"type": "thinking", "thinking": ""},
            },
            {
                "type": "content_block_delta",
                "index": 0,
                "delta": {"type": "thinking_delta", "thinking": "Check the file."},
            },
            {
                "type": "content_block_delta",
                "index": 0,
                "delta": {"type": "signature_delta", "signature": "sig-1"},
            },
            {"type": "content_block_stop", "index": 0},
            {
                "type": "content_block_start",
                "index": 1,
                "content_block": {"type": "text", "text": ""},
            },
            {
                "type": "content_block_delta",
                "index": 1,
                "delta": {"type": "text_delta", "text": "Reading it."},
            },
            {"type": "content_block_stop", "index": 1},
            {
                "type": "content_block_start",
                "index": 2,
                "content_block": {
                    "type": "tool_use",
                    "id": "toolu_1",
                    "name": "read_file",
                    "input": {},
                },
            },
            {
                "type": "content_block_delta",
                "index": 2,
                "delta": {"type": "input_json_delta", "partial_json": '{"path": '},
            },
            {
                "type": "content_block_delta",
                "index": 2,
                "delta": {"type": "input_json_delta", "partial_json": '"a.py"}'},
            },
            {"type": "content_block_stop", "index": 2},
            {
                "type": "message_delta",
                "delta": {"stop_reason": "tool_use"},
                "usage": {"output_tokens": 25},
            },
            {"type": "message_stop"},
        ]
        sse_body = "".join(f"event: {ev['type']}\ndata: {json.dumps(ev)}\n\n" for ev in events)
        respx.post(_MESSAGES_URL).respond(200, text=sse_body)

        provider = AnthropicProvider(api_key="test-key")
        chunks = [
            chunk
            async for chunk in provider.stream(
                [Message(role=Role.USER, content="Read a.py")],
                config=LLMConfig(model=_MODEL),
            )
        ]

        assert [c.content for c in chunks if c.content] == ["Reading it."]
        final = chunks[-1]
        assert final.tool_calls == [
            ToolCall(id="toolu_1", name="read_file", arguments={"path": "a.py"})
        ]
        assert final.finish_reason == "tool_calls"
        assert final.usage.prompt_tokens == 40
        assert final.usage.completion_tokens == 25
        assert final.reasoning_blocks == [
            {"type": "thinking", "thinking": "Check the file.", "signature": "sig-1"}
        ]
        assert final.response_id == "msg_1"

    @respx.mock
    @pytest.mark.asyncio
    async def test_complete_streams_when_the_output_cap_is_large(self) -> None:
        events = [
            {"type": "message_start", "message": {"id": "msg_2", "model": _MODEL}},
            {
                "type": "content_block_start",
                "index": 0,
                "content_block": {"type": "text", "text": ""},
            },
            {
                "type": "content_block_delta",
                "index": 0,
                "delta": {"type": "text_delta", "text": "Do"},
            },
            {
                "type": "content_block_delta",
                "index": 0,
                "delta": {"type": "text_delta", "text": "ne."},
            },
            {"type": "content_block_stop", "index": 0},
            {
                "type": "message_delta",
                "delta": {"stop_reason": "end_turn"},
                "usage": {"output_tokens": 3},
            },
            {"type": "message_stop"},
        ]
        sse_body = "".join(f"event: {ev['type']}\ndata: {json.dumps(ev)}\n\n" for ev in events)
        route = respx.post(_MESSAGES_URL).respond(200, text=sse_body)

        provider = AnthropicProvider(api_key="test-key")
        resp = await provider.complete(
            [Message(role=Role.USER, content="hi")],
            config=LLMConfig(model=_MODEL, max_tokens=32_000),
        )

        assert json.loads(route.calls.last.request.content)["stream"] is True
        assert resp.content == "Done."
        assert resp.finish_reason == "stop"
        assert resp.usage.completion_tokens == 3


@pytest.mark.parametrize(
    ("model", "sends_sampling"),
    [
        ("claude-haiku-5-5", False),
        ("claude-sonnet-5-5", False),
        ("claude-sonnet-5", False),
        ("claude-opus-5-5", False),
        ("claude-opus-4-8", False),
        ("claude-opus-4-7", False),
        ("claude-fable-5-2", False),
        ("claude-opus-4-6", True),
        ("claude-sonnet-4-6", True),
        ("claude-haiku-4-5", True),
    ],
)
def test_sampling_params_only_sent_to_models_that_accept_them(
    model: str, sends_sampling: bool
) -> None:
    provider = AnthropicProvider(api_key="test-key")
    body = provider._build_request_body(
        [Message(role=Role.USER, content="hi")], None, LLMConfig(model=model)
    )
    assert ("temperature" in body) is sends_sampling
    assert ("top_p" in body) is sends_sampling


def test_thinking_only_assistant_turn_is_not_replayed() -> None:
    """A turn with only thinking would end the assistant message on `thinking` (HTTP 400)."""
    thinking = {"type": "thinking", "thinking": "Hmm.", "signature": "sig-1"}
    messages = [
        Message(role=Role.SYSTEM, content="sys"),
        Message(role=Role.USER, content="Do the task"),
        Message(role=Role.ASSISTANT, content="", reasoning_blocks=[thinking]),
        Message(role=Role.USER, content="You stopped without a change. Continue."),
        Message(
            role=Role.ASSISTANT,
            content="",
            tool_calls=[ToolCall(id="t1", name="read_file", arguments={"path": "a.py"})],
            reasoning_blocks=[thinking],
        ),
        Message(role=Role.TOOL, content="x = 1", tool_call_id="t1"),
    ]
    _system, api_messages = AnthropicProvider._messages_to_anthropic(messages)

    assert [m["role"] for m in api_messages] == ["user", "user", "assistant", "user"]
    for message in api_messages:
        if message["role"] == "assistant":
            assert message["content"][-1]["type"] != "thinking"
    # Thinking still precedes a tool call, as the API requires.
    assert [b["type"] for b in api_messages[2]["content"]] == ["thinking", "tool_use"]


class TestCurrentModelBehaviour:
    """Refusals, truncated tool calls, batched tool results, thinking-off forms."""

    def test_harness_note_follows_tool_results_as_its_own_text(self) -> None:
        call = ToolCall(id="c1", name="read_file", arguments={})
        call2 = ToolCall(id="c2", name="read_file", arguments={})
        _system, api = AnthropicProvider._messages_to_anthropic(
            [
                Message(role=Role.USER, content="go"),
                Message(role=Role.ASSISTANT, content="", tool_calls=[call, call2]),
                Message(role=Role.TOOL, content="one", tool_call_id="c1"),
                Message(role=Role.TOOL, content="two", tool_call_id="c2", note="[Run status] x"),
            ]
        )
        blocks = api[-1]["content"]
        assert [b["type"] for b in blocks] == ["tool_result", "tool_result", "text"]
        assert blocks[1]["content"] == "two"
        assert blocks[2]["text"] == "[Run status] x"

    """Refusals, truncated tool calls, batched tool results, thinking-off forms."""

    @respx.mock
    @pytest.mark.asyncio
    async def test_refusal_raises(self) -> None:
        respx.post(_MESSAGES_URL).respond(
            200,
            json={
                "content": [],
                "stop_reason": "refusal",
                "stop_details": {"type": "refusal", "category": "cyber", "explanation": ""},
                "usage": {"input_tokens": 10, "output_tokens": 0},
            },
        )
        provider = AnthropicProvider(api_key="test-key")
        with pytest.raises(LLMRefusalError, match="cyber"):
            await provider.complete(
                [Message(role=Role.USER, content="hi")],
                config=LLMConfig(model="claude-sonnet-5-5"),
            )

    @respx.mock
    @pytest.mark.asyncio
    async def test_tool_call_cut_off_at_max_tokens_is_not_returned(self) -> None:
        body = _tool_use_response("write_file", {"path": "a.py"})
        body["stop_reason"] = "max_tokens"
        respx.post(_MESSAGES_URL).respond(200, json=body)
        provider = AnthropicProvider(api_key="test-key")
        resp = await provider.complete(
            [Message(role=Role.USER, content="hi")], config=LLMConfig(model=_MODEL)
        )
        assert resp.tool_calls == []
        assert resp.finish_reason == "length"

    @respx.mock
    @pytest.mark.asyncio
    async def test_parallel_tool_results_share_one_user_message(self) -> None:
        respx.post(_MESSAGES_URL).respond(200, json=_text_response("ok"))
        provider = AnthropicProvider(api_key="test-key")
        messages = [
            Message(role=Role.USER, content="Read both"),
            Message(
                role=Role.ASSISTANT,
                content="",
                tool_calls=[
                    ToolCall(id="t1", name="read_file", arguments={"path": "a"}),
                    ToolCall(id="t2", name="read_file", arguments={"path": "b"}),
                ],
            ),
            Message(role=Role.TOOL, content="A", tool_call_id="t1"),
            Message(role=Role.TOOL, content="B", tool_call_id="t2"),
        ]
        await provider.complete(messages, config=LLMConfig(model=_MODEL))
        sent = json.loads(respx.calls[0].request.content)["messages"]
        assert len(sent) == 3
        assert [b["tool_use_id"] for b in sent[2]["content"]] == ["t1", "t2"]

    @respx.mock
    @pytest.mark.asyncio
    async def test_thinking_off_uses_the_form_each_model_accepts(self) -> None:
        respx.post(_MESSAGES_URL).respond(200, json=_text_response("ok"))
        provider = AnthropicProvider(api_key="test-key")
        for model, expected in (
            ("claude-sonnet-5-5", {"type": "between_tools"}),
            # Opus 5.5 always thinks; it still sends its progress notes.
            ("claude-opus-5-5", {"type": "adaptive", "display": "updates"}),
            # The 5.6 models reject ``disabled`` and ``between_tools`` alike.
            *(
                (
                    model,
                    {
                        "type": "adaptive",
                        "display": "updates",
                        "block_binding": {"prefix_mismatch_behavior": "drop_block"},
                    },
                )
                for model in ("claude-sonnet-5-6", "claude-opus-5-6")
            ),
            ("claude-haiku-5-5", {"type": "disabled"}),
        ):
            await provider.complete(
                [Message(role=Role.USER, content="hi")],
                config=LLMConfig(model=model, thinking_mode="disabled"),
            )
            body = json.loads(respx.calls[-1].request.content)
            assert body.get("thinking") == expected

    @respx.mock
    @pytest.mark.asyncio
    async def test_progress_notes_are_requested_only_where_supported(self) -> None:
        route = respx.post(_MESSAGES_URL).respond(200, json=_text_response("ok"))
        provider = AnthropicProvider(api_key="test-key")
        for model, wants in (
            ("claude-sonnet-5-5", True),
            ("claude-opus-5-5", True),
            ("claude-fable-5-2", True),
            ("claude-sonnet-5-6", True),
            ("claude-opus-5-6", True),
            ("claude-haiku-5-5", False),
        ):
            await provider.complete(
                [Message(role=Role.USER, content="hi")], config=LLMConfig(model=model)
            )
            request = route.calls.last.request
            body = json.loads(request.content)
            assert (body.get("thinking", {}).get("display") == "updates") is wants, model
            betas = request.headers.get("anthropic-beta", "").split(",")
            assert ("thinking-display-updates-2026-08-18" in betas) is wants

        gateway = AnthropicProvider(api_key="k", base_url="https://gateway.example/v1")
        respx.post("https://gateway.example/v1/messages").respond(200, json=_text_response("ok"))
        await gateway.complete(
            [Message(role=Role.USER, content="hi")], config=LLMConfig(model="claude-sonnet-5-5")
        )
        assert "anthropic-beta" not in respx.calls.last.request.headers

    @respx.mock
    @pytest.mark.asyncio
    async def test_history_bound_models_drop_stale_thinking_instead_of_failing(self) -> None:
        route = respx.post(_MESSAGES_URL).respond(200, json=_text_response("ok"))
        provider = AnthropicProvider(api_key="test-key")
        for model, bound in (
            ("claude-sonnet-5-6", True),
            ("claude-opus-5-6", True),
            ("claude-fable-5-2", True),
            ("claude-sonnet-5-5", False),
            ("claude-opus-5-5", False),
            ("claude-haiku-5-5", False),
        ):
            await provider.complete(
                [Message(role=Role.USER, content="hi")], config=LLMConfig(model=model)
            )
            request = route.calls.last.request
            thinking = json.loads(request.content).get("thinking", {})
            assert ("block_binding" in thinking) is bound, model
            betas = request.headers.get("anthropic-beta", "").split(",")
            assert ("thinking-binding-controls-2026-08-01" in betas) is bound, model

        gateway = AnthropicProvider(api_key="k", base_url="https://gateway.example/v1")
        respx.post("https://gateway.example/v1/messages").respond(200, json=_text_response("ok"))
        await gateway.complete(
            [Message(role=Role.USER, content="hi")], config=LLMConfig(model="claude-opus-5-6")
        )
        request = respx.calls.last.request
        assert "anthropic-beta" not in request.headers
        assert "thinking" not in json.loads(request.content)

    @respx.mock
    @pytest.mark.asyncio
    @pytest.mark.parametrize("max_tokens", [1_000, 32_000])  # plain and streamed
    async def test_output_that_misses_its_schema_is_an_error(self, max_tokens: int) -> None:
        reason = "schema_enforcement_failed"
        if max_tokens > 16_000:
            events = [
                {"type": "message_start", "message": {"id": "m", "usage": {"input_tokens": 1}}},
                {
                    "type": "content_block_start",
                    "index": 0,
                    "content_block": {"type": "text", "text": ""},
                },
                {
                    "type": "content_block_delta",
                    "index": 0,
                    "delta": {"type": "text_delta", "text": '{"a": '},
                },
                {"type": "message_delta", "delta": {"stop_reason": reason}, "usage": {}},
            ]
            text = "".join(f"data: {json.dumps(event)}\n\n" for event in events)
            respx.post(_MESSAGES_URL).respond(200, text=text)
        else:
            body = {**_text_response('{"a": '), "stop_reason": reason}
            respx.post(_MESSAGES_URL).respond(200, json=body)
        provider = AnthropicProvider(api_key="test-key")
        with pytest.raises(LLMResponseError, match=reason):
            await provider.complete(
                [Message(role=Role.USER, content="hi")],
                config=LLMConfig(
                    model="claude-sonnet-5-6",
                    max_tokens=max_tokens,
                    response_schema={"type": "object"},
                ),
            )

    @respx.mock
    @pytest.mark.asyncio
    async def test_progress_notes_stream_without_the_interrupted_stand_in(self) -> None:
        def thinking_block(index: int, text: str) -> list[dict[str, Any]]:
            return [
                {
                    "type": "content_block_start",
                    "index": index,
                    "content_block": {"type": "thinking", "thinking": ""},
                },
                {
                    "type": "content_block_delta",
                    "index": index,
                    "delta": {"type": "thinking_delta", "thinking": text},
                },
                {
                    "type": "content_block_delta",
                    "index": index,
                    "delta": {"type": "signature_delta", "signature": f"s{index}"},
                },
                {"type": "content_block_stop", "index": index},
            ]

        events = [
            {"type": "message_start", "message": {"id": "m", "model": "claude-sonnet-5-5"}},
            *thinking_block(0, ""),
            *thinking_block(1, "The parser misses continuations; fixing it next."),
            *thinking_block(2, "This part of the response was interrupted before it finished."),
            {"type": "message_delta", "delta": {"stop_reason": "end_turn"}, "usage": {}},
            {"type": "message_stop"},
        ]
        sse = "".join(f"event: {e['type']}\ndata: {json.dumps(e)}\n\n" for e in events)
        respx.post(_MESSAGES_URL).respond(200, text=sse)
        provider = AnthropicProvider(api_key="test-key")
        chunks = [
            c
            async for c in provider.stream(
                [Message(role=Role.USER, content="hi")],
                config=LLMConfig(model="claude-sonnet-5-5"),
            )
        ]
        assert [c.progress for c in chunks if c.progress] == [
            "The parser misses continuations; fixing it next."
        ]
        final = chunks[-1]
        assert final.content is None
        assert len(final.reasoning_blocks) == 3  # every block goes back unchanged

    @respx.mock
    @pytest.mark.asyncio
    async def test_latest_message_is_cached(self) -> None:
        respx.post(_MESSAGES_URL).respond(200, json=_text_response("ok"))
        provider = AnthropicProvider(api_key="test-key")
        await provider.complete(
            [Message(role=Role.SYSTEM, content="sys"), Message(role=Role.USER, content="hi")],
            config=LLMConfig(model=_MODEL, cache_key="run-1"),
        )
        sent = json.loads(respx.calls[0].request.content)["messages"]
        assert sent[-1]["content"][-1]["cache_control"] == {"type": "ephemeral"}


@respx.mock
@pytest.mark.asyncio
async def test_full_context_window_is_not_a_finished_answer() -> None:
    respx.post(_MESSAGES_URL).respond(
        200, json={**_text_response("Partial"), "stop_reason": "model_context_window_exceeded"}
    )
    provider = AnthropicProvider(api_key="test-key")

    with pytest.raises(LLMResponseError, match="model_context_window_exceeded"):
        await provider.complete(
            [Message(role=Role.USER, content="hi")], config=LLMConfig(model=_MODEL)
        )


@respx.mock
@pytest.mark.asyncio
async def test_full_context_window_raises_when_streamed() -> None:
    events = [
        {"type": "message_start", "message": {"id": "msg_1", "usage": {"input_tokens": 40}}},
        {"type": "message_delta", "delta": {"stop_reason": "model_context_window_exceeded"}},
        {"type": "message_stop"},
    ]
    sse_body = "".join(f"event: {ev['type']}\ndata: {json.dumps(ev)}\n\n" for ev in events)
    respx.post(_MESSAGES_URL).respond(200, text=sse_body)
    provider = AnthropicProvider(api_key="test-key")

    with pytest.raises(LLMResponseError, match="model_context_window_exceeded"):
        async for _ in provider.stream(
            [Message(role=Role.USER, content="hi")], config=LLMConfig(model=_MODEL)
        ):
            pass
