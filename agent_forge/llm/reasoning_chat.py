"""Adapters for vendors whose own API is Chat Completions with visible reasoning.

DeepSeek, Moonshot AI (Kimi) and Mistral AI all serve ``/chat/completions``, but
their models always reason, and each vendor has its own rules for the request
and for sending earlier reasoning back. The shared base handles what they have
in common; each subclass states only what differs.
"""

from __future__ import annotations

import hashlib
import re
from typing import TYPE_CHECKING, Any, ClassVar

from agent_forge.llm.base import LLMResponse, Role
from agent_forge.llm.openai import OpenAIProvider

if TYPE_CHECKING:
    from collections.abc import AsyncIterator, Mapping

    import httpx

    from agent_forge.llm.base import LLMConfig, Message, ToolDefinition

#: Block type that holds a vendor's plain-text reasoning in ``Message.reasoning_blocks``.
REASONING_BLOCK_TYPE = "reasoning_content"

#: Sent where a turn has no reasoning to give back, for example one written by
#: another vendor's model. The APIs refuse a missing field, and may treat an
#: empty string as missing.
_NO_REASONING = " "

# All three vendors accept these levels only; ours map to the nearest one.
_EFFORT: Mapping[str, str] = {
    "none": "low",
    "minimal": "low",
    "low": "low",
    "medium": "high",
    "high": "high",
    "xhigh": "high",
    "max": "max",
}


def _reasoning_text(msg: Message) -> str:
    """Return the reasoning *msg* carries as plain text, ignoring other vendors' blocks."""
    return "".join(
        str(block.get("text") or "")
        for block in msg.reasoning_blocks or ()
        if isinstance(block, dict) and block.get("type") == REASONING_BLOCK_TYPE
    )


def _fill_empty_turn(item: dict[str, Any]) -> None:
    """Give an assistant turn that was cut off mid-thought some content.

    These APIs refuse an assistant message with neither content nor tool calls.
    """
    if not item["content"] and not item.get("tool_calls"):
        item["content"] = " "


def _reasoning_block(text: str) -> list[dict[str, Any]]:
    return [{"type": REASONING_BLOCK_TYPE, "text": text}] if text.strip() else []


class ReasoningChatProvider(OpenAIProvider):
    """Base for vendors that serve always-reasoning models over Chat Completions."""

    name: ClassVar[str]
    default_base_url: ClassVar[str]
    default_model: ClassVar[str]
    #: Request field that caps output tokens, reasoning included.
    max_tokens_field: ClassVar[str] = "max_tokens"
    #: Whether the API documents ``parallel_tool_calls``.
    sends_parallel_flag: ClassVar[bool] = False

    def __init__(
        self,
        api_key: str = "",
        *,
        base_url: str | None = None,
        capability_overrides: dict[str, Any] | None = None,
    ) -> None:
        super().__init__(
            api_key=api_key,
            base_url=(base_url or "").strip() or self.default_base_url,
            api_mode="chat_completions",
            capability_overrides=capability_overrides,
            provider_name=self.name,
        )

    def _build_request_body(
        self,
        messages: list[Message],
        tools: list[ToolDefinition] | None,
        config: LLMConfig,
    ) -> dict[str, Any]:
        body = super()._build_request_body(messages, tools, config)
        # Sampling is fixed or ignored while a model reasons.
        for field_name in ("temperature", "top_p", "max_tokens"):
            body.pop(field_name, None)
        body[self.max_tokens_field] = config.max_tokens
        if not self.sends_parallel_flag:
            body.pop("parallel_tool_calls", None)
        effort = (config.reasoning_effort or "").strip().lower()
        if effort:
            body["reasoning_effort"] = _EFFORT.get(effort, effort)
        return body

    @staticmethod
    def _messages_to_openai(messages: list[Message]) -> list[dict[str, Any]]:
        """Convert messages, giving every assistant turn its reasoning back.

        DeepSeek and Kimi answer HTTP 400 when a tool-calling history lacks it.
        """
        converted = OpenAIProvider._messages_to_openai(messages)
        for msg, item in zip(messages, converted, strict=True):
            if msg.role == Role.ASSISTANT:
                _fill_empty_turn(item)
                item["reasoning_content"] = _reasoning_text(msg) or _NO_REASONING
        return converted

    def _parse_stream_chunk(self, data: dict[str, Any], model: str) -> LLMResponse:
        parsed = super()._parse_stream_chunk(data, model)
        parsed.reported_model = data.get("model")
        parsed.response_id = data.get("id")
        choices = data.get("choices") or [{}]
        text = (choices[0].get("delta") or {}).get("reasoning_content")
        if isinstance(text, str) and text:
            parsed.reasoning_blocks = [{"type": REASONING_BLOCK_TYPE, "text": text}]
        return parsed

    async def _iter_chat_stream(
        self, response: httpx.Response, model: str
    ) -> AsyncIterator[LLMResponse]:
        """Yield chunks, holding reasoning fragments back to send them as one block."""
        reasoning: list[str] = []
        async for chunk in super()._iter_chat_stream(response, model):
            reasoning.extend(str(block["text"]) for block in chunk.reasoning_blocks)
            chunk.reasoning_blocks = []
            yield chunk
        blocks = _reasoning_block("".join(reasoning))
        if blocks:
            yield LLMResponse(content=None, model=model, reasoning_blocks=blocks)


class DeepSeekProvider(ReasoningChatProvider):
    """DeepSeek's own API (https://api-docs.deepseek.com)."""

    name = "deepseek"
    label = "DeepSeek"
    key_env = "DEEPSEEK_API_KEY"
    default_base_url = "https://api.deepseek.com"
    default_model = "deepseek-flash"

    def _build_request_body(
        self,
        messages: list[Message],
        tools: list[ToolDefinition] | None,
        config: LLMConfig,
    ) -> dict[str, Any]:
        body = super()._build_request_body(messages, tools, config)
        if config.response_schema and not tools and "response_format" not in body:
            # No JSON Schema mode: the schema is in the prompt, and this keeps the
            # reply a JSON object.
            body["response_format"] = {"type": "json_object"}
        return body


class MoonshotProvider(ReasoningChatProvider):
    """Moonshot AI's Kimi API (https://platform.kimi.ai)."""

    name = "moonshot"
    label = "Moonshot AI"
    key_env = "MOONSHOT_API_KEY"
    default_base_url = "https://api.moonshot.ai/v1"
    default_model = "kimi-k3.1-pro"
    max_tokens_field = "max_completion_tokens"


_MISTRAL_CALL_ID_RE = re.compile(r"^[A-Za-z0-9]{9}$")


def _mistral_call_id(call_id: str) -> str:
    """Return *call_id*, or a stable stand-in in the only shape Mistral accepts.

    Ids from another vendor's model, earlier in the same conversation, are longer.
    """
    if _MISTRAL_CALL_ID_RE.match(call_id):
        return call_id
    return hashlib.sha256(call_id.encode()).hexdigest()[:9]


def _split_mistral_content(content: Any) -> tuple[str | None, str]:
    """Split Mistral content, a string or a list of chunks, into answer and reasoning."""
    if not isinstance(content, list):
        return content, ""
    answer: list[str] = []
    reasoning: list[str] = []
    for chunk in content:
        if not isinstance(chunk, dict):
            continue
        if chunk.get("type") == "text":
            answer.append(str(chunk.get("text") or ""))
        elif chunk.get("type") == "thinking":
            inner = chunk.get("thinking")
            parts = inner if isinstance(inner, list) else [{"text": inner}]
            reasoning.extend(str(p.get("text") or "") for p in parts if isinstance(p, dict))
    return "".join(answer) or None, "".join(reasoning)


def _plain_mistral_message(message: dict[str, Any]) -> dict[str, Any]:
    """Return *message* in the ``content`` plus ``reasoning_content`` shape."""
    answer, reasoning = _split_mistral_content(message.get("content"))
    return {**message, "content": answer, "reasoning_content": reasoning}


class MistralProvider(ReasoningChatProvider):
    """Mistral AI's own API (https://docs.mistral.ai)."""

    name = "mistral"
    label = "Mistral AI"
    key_env = "MISTRAL_API_KEY"
    default_base_url = "https://api.mistral.ai/v1"
    default_model = "mistral-5-nano"
    sends_parallel_flag = True
    # Undocumented there; streams end with the usage anyway.
    stream_usage_option = False

    def _build_request_body(
        self,
        messages: list[Message],
        tools: list[ToolDefinition] | None,
        config: LLMConfig,
    ) -> dict[str, Any]:
        body = super()._build_request_body(messages, tools, config)
        if config.cache_key:
            body["prompt_cache_key"] = config.cache_key
        return body

    @staticmethod
    def _messages_to_openai(messages: list[Message]) -> list[dict[str, Any]]:
        """Convert messages to Mistral's shape.

        Reasoning goes back as a ``thinking`` chunk, call ids are nine letters or
        digits, and an assistant turn separates a tool result from a user turn.
        """
        converted: list[dict[str, Any]] = []
        for msg, item in zip(messages, OpenAIProvider._messages_to_openai(messages), strict=True):
            if msg.role == Role.TOOL:
                item["tool_call_id"] = _mistral_call_id(item["tool_call_id"])
            elif msg.role == Role.USER and converted and converted[-1]["role"] == "tool":
                converted.append({"role": "assistant", "content": " "})
            elif msg.role == Role.ASSISTANT:
                _fill_empty_turn(item)
                for call in item.get("tool_calls", ()):
                    call["id"] = _mistral_call_id(call["id"])
                thinking = _reasoning_text(msg)
                if thinking:
                    chunks: list[dict[str, Any]] = [
                        {"type": "thinking", "thinking": [{"type": "text", "text": thinking}]}
                    ]
                    if item["content"]:
                        chunks.append({"type": "text", "text": item["content"]})
                    item["content"] = chunks
            converted.append(item)
        return converted

    def _parse_response(self, data: dict[str, Any], model: str) -> LLMResponse:
        choices = [
            {**choice, "message": _plain_mistral_message(choice.get("message") or {})}
            for choice in data.get("choices") or ()
        ]
        return super()._parse_response({**data, "choices": choices}, model)

    def _parse_stream_chunk(self, data: dict[str, Any], model: str) -> LLMResponse:
        choices = [
            {**choice, "delta": _plain_mistral_message(choice.get("delta") or {})}
            for choice in data.get("choices") or ()
        ]
        return super()._parse_stream_chunk({**data, "choices": choices}, model)
