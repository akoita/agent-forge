"""OpenAI LLM provider adapter.

Uses the OpenAI Responses API (default for OpenAI endpoints) and supports the
Chat Completions API for custom OpenAI-compatible gateways via ``api_mode``.
Handles tool mapping, stateful continuation, streaming, and retry logic per
spec § 4.1 and § 7.2.
"""

from __future__ import annotations

import asyncio
import dataclasses
import json
import random
import re
import uuid
from typing import TYPE_CHECKING, Any, ClassVar, Literal

if TYPE_CHECKING:
    from collections.abc import AsyncIterator

    from agent_forge.llm.base import ToolDefinition
    from agent_forge.llm.capabilities import ProviderCapabilities

import httpx

from agent_forge.llm.base import (
    LLMConfig,
    LLMProvider,
    LLMResponse,
    Message,
    Role,
    TokenUsage,
    ToolCall,
    tool_content_with_note,
)
from agent_forge.llm.capabilities import resolve_capabilities
from agent_forge.llm.errors import (
    LLMAuthError,
    LLMRateLimitError,
    LLMResponseError,
    LLMTimeoutError,
    forbidden_message,
    is_quota_exhausted,
    retries_exhausted_message,
)
from agent_forge.llm.retry import (
    post_reaching_provider,
    raise_stream_transport_error,
    request_timeout,
    retry_stream_error,
)
from agent_forge.observability import get_logger

logger = get_logger("openai")

_OPENAI_BASE_URL = "https://api.openai.com/v1"
_DEFAULT_MODEL = "gpt-6-luna"

# Retry config per spec § 7.2
_MAX_RETRIES = 5
_BACKOFF_BASE = 2.0  # seconds
_BACKOFF_MAX = 30.0  # cap delay at 30s
_RETRYABLE_STATUS_CODES = {429, 500, 502, 503}
_EMULATED_TOOL_CALL_RE = re.compile(r"```tool_call\s*\n(.*?)\n```", re.DOTALL)


def _chat_user_content(msg: Message) -> str | list[dict[str, Any]]:
    """Return Chat Completions user content, as parts when images are attached."""
    if not msg.images:
        return msg.content
    parts: list[dict[str, Any]] = []
    if msg.content:
        parts.append({"type": "text", "text": msg.content})
    parts.extend({"type": "image_url", "image_url": {"url": img.data_url()}} for img in msg.images)
    return parts


def _responses_user_content(msg: Message) -> str | list[dict[str, Any]]:
    """Return Responses API user content, as input parts when images are attached."""
    if not msg.images:
        return msg.content
    parts: list[dict[str, Any]] = []
    if msg.content:
        parts.append({"type": "input_text", "text": msg.content})
    parts.extend({"type": "input_image", "image_url": img.data_url()} for img in msg.images)
    return parts


class ChatStreamToolBuffer:
    """Reassemble Chat Completions tool calls that arrive split across SSE chunks.

    OpenAI-style servers send a tool call's ``id`` and ``name`` in its first
    chunk and its JSON ``arguments`` as string fragments in later chunks, keyed
    by ``index``. Parsing each fragment alone loses the arguments, so the
    stream buffers them and emits whole calls once the stream ends.
    """

    def __init__(self) -> None:
        self._calls: dict[int, dict[str, str]] = {}

    def add(self, raw_calls: list[dict[str, Any]] | None) -> None:
        """Buffer the ``tool_calls`` fragments from one stream delta."""
        for position, raw in enumerate(raw_calls or ()):
            index = raw.get("index")
            key = index if isinstance(index, int) else position
            entry = self._calls.setdefault(key, {"id": "", "name": "", "arguments": ""})
            if raw.get("id"):
                entry["id"] = str(raw["id"])
            fn = raw.get("function") or {}
            if fn.get("name"):
                entry["name"] = str(fn["name"])
            args = fn.get("arguments")
            if isinstance(args, str):
                entry["arguments"] += args
            elif isinstance(args, dict):
                entry["arguments"] += json.dumps(args)

    def build(self) -> list[ToolCall]:
        """Return the complete tool calls in stream order."""
        calls: list[ToolCall] = []
        for key in sorted(self._calls):
            entry = self._calls[key]
            if not entry["name"]:
                continue
            try:
                parsed = json.loads(entry["arguments"]) if entry["arguments"].strip() else {}
            except json.JSONDecodeError:
                logger.warning(
                    "stream_tool_arguments_invalid_json",
                    tool_name=entry["name"],
                    raw_length=len(entry["arguments"]),
                )
                parsed = {}
            calls.append(
                ToolCall(
                    id=entry["id"] or f"call_{uuid.uuid4().hex[:12]}",
                    name=entry["name"],
                    arguments=parsed if isinstance(parsed, dict) else {},
                )
            )
        return calls


def _resolve_api_mode(
    api_mode: Literal["auto", "responses", "chat_completions"],
    base_url: str | None,
) -> Literal["responses", "chat_completions"]:
    if api_mode == "responses":
        return "responses"
    if api_mode == "chat_completions":
        return "chat_completions"
    normalized = (base_url or "").strip().rstrip("/")
    if not normalized or normalized.startswith("https://api.openai.com"):
        return "responses"
    return "chat_completions"


# OpenAI reasoning models reject ``temperature`` and ``top_p`` with HTTP 400
# ("Unsupported parameter"), whether or not a reasoning effort is set: the
# o-series and the GPT-5 and later families. Their ``-chat`` variants are
# non-reasoning models and still accept sampling parameters.
_NO_SAMPLING_PARAMS_RE = re.compile(r"^(?:o[1-9]|gpt-(?:[5-9]|[1-9]\d))(?:[.\-_]|$)")


def _accepts_sampling_params(model: str) -> bool:
    """Return whether an OpenAI *model* accepts ``temperature`` and ``top_p``.

    On OpenAI's own Chat Completions endpoint the same models also take
    ``max_completion_tokens`` instead of ``max_tokens``.

    Args:
        model: Model id, optionally with a routing prefix such as ``openai/``.

    Returns:
        ``False`` for OpenAI reasoning models, ``True`` otherwise.
    """
    short = model.strip().lower().rsplit("/", 1)[-1]
    if "-chat" in short:
        return True
    return _NO_SAMPLING_PARAMS_RE.match(short) is None


class OpenAIProvider(LLMProvider):
    """OpenAI adapter supporting Responses API (default) and Chat Completions."""

    #: Vendor name and key variable that error messages show.
    label: ClassVar[str] = "OpenAI"
    key_env: ClassVar[str] = "OPENAI_API_KEY"
    #: Whether a Chat Completions stream must be asked to report its token usage.
    stream_usage_option: ClassVar[bool] = True

    def __init__(
        self,
        api_key: str = "",
        *,
        base_url: str | None = None,
        api_mode: Literal["auto", "responses", "chat_completions"] = "auto",
        capability_overrides: dict[str, Any] | None = None,
        provider_name: str = "openai",
    ) -> None:
        self._api_key = api_key
        normalized_url = (base_url or "").strip().rstrip("/")
        self._base_url = normalized_url or _OPENAI_BASE_URL
        self._provider_name = provider_name
        self._capability_overrides = dict(capability_overrides) if capability_overrides else None
        effective_mode: Literal["auto", "responses", "chat_completions"] = api_mode
        if provider_name == "openai-compatible" and api_mode == "auto":
            effective_mode = (
                "responses"
                if self._base_url.startswith("https://api.openai.com")
                else "chat_completions"
            )
        self._api_mode: Literal["responses", "chat_completions"] = _resolve_api_mode(
            effective_mode, self._base_url if normalized_url else None
        )
        headers: dict[str, str] = {"Content-Type": "application/json"}
        if api_key.strip():
            headers["Authorization"] = f"Bearer {api_key}"
        self._client = httpx.AsyncClient(
            base_url=self._base_url,
            timeout=httpx.Timeout(120.0),
            headers=headers,
        )

    @property
    def api_mode(self) -> Literal["responses", "chat_completions"]:
        """Return the active wire protocol (``responses`` or ``chat_completions``)."""
        return self._api_mode

    def capabilities(self, model: str | None = None) -> ProviderCapabilities:
        """Return declared capabilities for this OpenAI provider and *model*."""
        return resolve_capabilities(
            self._provider_name,
            model or _DEFAULT_MODEL,
            api_mode=self._api_mode,
            base_url=self._base_url,
            overrides=self._capability_overrides,
        )

    async def list_models(self, *, timeout_seconds: float = 10.0) -> list[str]:
        """Query ``GET /models`` on an OpenAI-compatible endpoint and return model IDs."""
        try:
            resp = await self._client.get(
                "/models",
                timeout=httpx.Timeout(timeout_seconds),
            )
            if resp.status_code >= 400:
                return []
            payload = resp.json()
        except (httpx.HTTPError, json.JSONDecodeError, ValueError):
            return []
        raw_data = payload.get("data") if isinstance(payload, dict) else None
        if not isinstance(raw_data, list):
            return []
        return [str(item["id"]) for item in raw_data if isinstance(item, dict) and item.get("id")]

    async def close(self) -> None:
        """Close the underlying HTTP client."""
        await self._client.aclose()

    # ------------------------------------------------------------------
    # Public API
    # ------------------------------------------------------------------

    async def complete(
        self,
        messages: list[Message],
        tools: list[ToolDefinition] | None = None,
        config: LLMConfig | None = None,
    ) -> LLMResponse:
        """Send a completion request and return the full response."""
        cfg = config or LLMConfig(model=_DEFAULT_MODEL)
        if self._api_mode == "responses":
            body = self._build_responses_request_body(messages, tools, cfg)
            data = await self._post_with_retry("/responses", body, cfg)
            return self._parse_responses_response(data, cfg.model)

        body = self._build_request_body(messages, tools, cfg)
        data = await self._post_with_retry("/chat/completions", body, cfg)
        return self._parse_response(data, cfg.model)

    async def stream(
        self,
        messages: list[Message],
        tools: list[ToolDefinition] | None = None,
        config: LLMConfig | None = None,
    ) -> AsyncIterator[LLMResponse]:
        """Stream partial responses as they arrive via SSE."""
        cfg = config or LLMConfig(model=_DEFAULT_MODEL)
        endpoint = "/responses" if self._api_mode == "responses" else "/chat/completions"
        body = (
            self._build_responses_request_body(messages, tools, cfg)
            if self._api_mode == "responses"
            else self._build_request_body(messages, tools, cfg)
        )
        body["stream"] = True
        if self._api_mode != "responses" and self.stream_usage_option:
            # Without this, Chat Completions streams report no token usage, so
            # streamed turns would bypass token and cost budgets.
            body["stream_options"] = {"include_usage": True}

        max_retries = _MAX_RETRIES if cfg.max_retries is None else cfg.max_retries
        try:
            for attempt in range(max_retries + 1):
                async with self._client.stream(
                    "POST",
                    endpoint,
                    json=body,
                    timeout=request_timeout(cfg.timeout_seconds),
                ) as response:
                    if response.status_code >= 400:
                        await retry_stream_error(
                            response,
                            provider=self.label,
                            attempt=attempt,
                            max_retries=max_retries,
                            retryable=_RETRYABLE_STATUS_CODES,
                            compute_delay=self._compute_delay,
                            check_status=self._check_status,
                            logger=logger,
                        )
                        continue
                    chunks = (
                        self._iter_responses_stream(response, cfg.model)
                        if self._api_mode == "responses"
                        else self._iter_chat_stream(response, cfg.model)
                    )
                    async for parsed in chunks:
                        yield parsed
                    return
        except httpx.TransportError as exc:
            raise_stream_transport_error(
                exc,
                provider=self.label,
                base_url=self._base_url,
                timeout_seconds=cfg.timeout_seconds,
            )

    # ------------------------------------------------------------------
    # Responses API Request Building & Parsing
    # ------------------------------------------------------------------

    @staticmethod
    def _slice_after_previous_response(
        messages: list[Message],
        previous_response_id: str | None,
    ) -> list[Message]:
        if not previous_response_id:
            return messages
        for idx in range(len(messages) - 1, -1, -1):
            msg = messages[idx]
            if msg.role == Role.ASSISTANT and msg.response_id == previous_response_id:
                return messages[idx + 1 :]
        return messages

    @staticmethod
    def _assistant_to_responses_items(msg: Message) -> list[dict[str, Any]]:
        items: list[dict[str, Any]] = [
            dict(block)
            for block in (msg.reasoning_blocks or ())
            # Another vendor's reasoning, from before a model switch, is refused.
            if isinstance(block, dict) and block.get("type") == "reasoning"
        ]
        if msg.content:
            items.append({"type": "message", "role": "assistant", "content": msg.content})
        for tc in msg.tool_calls or ():
            items.append(
                {
                    "type": "function_call",
                    "call_id": tc.id,
                    "name": tc.name,
                    "arguments": json.dumps(tc.arguments),
                }
            )
        return items

    @classmethod
    def _messages_to_responses_input(
        cls,
        messages: list[Message],
        *,
        previous_response_id: str | None = None,
    ) -> tuple[str | None, list[dict[str, Any]]]:
        system_parts = [m.content for m in messages if m.role == Role.SYSTEM and m.content]
        instructions = "\n\n".join(system_parts) if system_parts else None
        tail_messages = cls._slice_after_previous_response(messages, previous_response_id)

        items: list[dict[str, Any]] = []
        for msg in tail_messages:
            if msg.role == Role.SYSTEM:
                continue
            if msg.role == Role.USER:
                items.append(
                    {"type": "message", "role": "user", "content": _responses_user_content(msg)}
                )
            elif msg.role == Role.ASSISTANT:
                items.extend(cls._assistant_to_responses_items(msg))
            elif msg.role == Role.TOOL:
                items.append(
                    {
                        "type": "function_call_output",
                        "call_id": msg.tool_call_id or "",
                        "output": tool_content_with_note(msg),
                    }
                )
        return instructions, items

    def _build_responses_request_body(
        self,
        messages: list[Message],
        tools: list[ToolDefinition] | None,
        config: LLMConfig,
    ) -> dict[str, Any]:
        """Build an OpenAI Responses API request payload."""
        instructions, items = self._messages_to_responses_input(
            messages,
            previous_response_id=config.previous_response_id,
        )
        body: dict[str, Any] = {
            "model": config.model,
            "input": items,
            "max_output_tokens": config.max_tokens,
        }
        if instructions:
            body["instructions"] = instructions
        if config.previous_response_id:
            body["previous_response_id"] = config.previous_response_id
        if config.reasoning_effort:
            body["reasoning"] = {"effort": config.reasoning_effort}
        elif _accepts_sampling_params(config.model):
            body["temperature"] = config.temperature
            body["top_p"] = config.top_p
        if tools:
            body["tools"] = [
                {
                    "type": "function",
                    "name": t.name,
                    "description": t.description,
                    "parameters": t.parameters,
                    # When unset, this API makes the model fill every optional argument.
                    "strict": False,
                }
                for t in tools
            ]
            body["tool_choice"] = "auto"
            if config.parallel_tool_calls is not None:
                body["parallel_tool_calls"] = config.parallel_tool_calls
        if config.cache_key:
            body["prompt_cache_key"] = config.cache_key
        if config.response_schema:
            body["text"] = {
                "format": {
                    "type": "json_schema",
                    "name": "structured_output",
                    "schema": config.response_schema,
                    "strict": True,
                }
            }
        return body

    @staticmethod
    def _extract_message_item_text(item: dict[str, Any]) -> list[str]:
        raw_content = item.get("content", [])
        if isinstance(raw_content, str):
            return [raw_content] if raw_content else []
        texts: list[str] = []
        for part in raw_content:
            if isinstance(part, dict) and part.get("type") in ("output_text", "text"):
                text = part.get("text")
                if isinstance(text, str):
                    texts.append(text)
        return texts

    @staticmethod
    def _parse_function_call_item(item: dict[str, Any]) -> ToolCall:
        args_raw = item.get("arguments", "{}")
        try:
            args = json.loads(args_raw) if isinstance(args_raw, str) else dict(args_raw)
        except json.JSONDecodeError:
            args = {}
        return ToolCall(
            id=str(item.get("call_id") or item.get("id", "")),
            name=str(item.get("name", "")),
            arguments=args,
        )

    @staticmethod
    def _map_responses_finish_reason(
        data: dict[str, Any],
        output: list[Any],
        tool_calls: list[ToolCall],
    ) -> str:
        if tool_calls:
            return "tool_calls"
        if not output:
            return "error"
        status = str(data.get("status", "completed"))
        if status == "incomplete":
            reason = (data.get("incomplete_details") or {}).get("reason")
            return "length" if reason == "max_output_tokens" else "error"
        if status in ("failed", "cancelled"):
            return "error"
        return "stop"

    def _parse_responses_response(self, data: dict[str, Any], model: str) -> LLMResponse:
        """Parse an OpenAI Responses API JSON payload."""
        output = data.get("output", [])
        text_parts: list[str] = []
        tool_calls: list[ToolCall] = []
        reasoning_blocks: list[dict[str, Any]] = []

        for item in output:
            if not isinstance(item, dict):
                continue
            item_type = item.get("type")
            if item_type == "message":
                text_parts.extend(self._extract_message_item_text(item))
            elif item_type == "function_call":
                tool_calls.append(self._parse_function_call_item(item))
            elif item_type == "reasoning":
                reasoning_blocks.append(dict(item))

        usage_data = data.get("usage", {})
        input_tokens = int(usage_data.get("input_tokens", 0))
        output_tokens = int(usage_data.get("output_tokens", 0))
        total_tokens = int(usage_data.get("total_tokens", input_tokens + output_tokens))
        cached = int((usage_data.get("input_tokens_details") or {}).get("cached_tokens", 0))
        reasoning_toks = int(
            (usage_data.get("output_tokens_details") or {}).get("reasoning_tokens", 0)
        )

        usage = TokenUsage(
            prompt_tokens=input_tokens,
            completion_tokens=output_tokens,
            total_tokens=total_tokens,
            cached_prompt_tokens=cached,
            reasoning_tokens=reasoning_toks,
        )
        finish_reason = self._map_responses_finish_reason(data, output, tool_calls)
        return LLMResponse(
            content="\n".join(text_parts) if text_parts else None,
            tool_calls=tool_calls,
            usage=usage,
            model=model,
            finish_reason=finish_reason,
            reported_model=data.get("model"),
            response_id=data.get("id"),
            reasoning_blocks=reasoning_blocks,
        )

    def _parse_responses_stream_event(
        self,
        event: dict[str, Any],
        model: str,
    ) -> LLMResponse | None:
        event_type = event.get("type")
        if event_type == "response.output_text.delta":
            return LLMResponse(
                content=event.get("delta"),
                model=model,
                finish_reason="",
            )
        if event_type in ("response.completed", "response.incomplete", "response.failed"):
            resp_obj = event.get("response")
            if isinstance(resp_obj, dict):
                return self._parse_responses_response(resp_obj, model)
            return LLMResponse(content=None, model=model, finish_reason="stop")
        return None

    # ------------------------------------------------------------------
    # Chat Completions Request Building & Parsing (OpenAI-compatible mode)
    # ------------------------------------------------------------------

    @staticmethod
    def _format_tool_emulation_instructions(
        tools: list[ToolDefinition],
        schema_note: str | None = None,
    ) -> str:
        tool_specs = [
            {"name": t.name, "description": t.description, "parameters": t.parameters}
            for t in tools
        ]
        blocks = [
            "## Tool Invocation Format",
            "Invoke tools by replying with one or more fenced `tool_call` JSON blocks:",
            '```tool_call\n{"name": "<tool_name>", "arguments": {<arguments>}}\n```',
            "Available tools JSON schema:",
            json.dumps(tool_specs, sort_keys=True),
        ]
        if schema_note:
            blocks.append(schema_note)
        return "\n\n".join(blocks)

    @staticmethod
    def _append_system_guidance(
        oai_messages: list[dict[str, Any]],
        note: str,
    ) -> list[dict[str, Any]]:
        updated = [dict(m) for m in oai_messages]
        for msg in updated:
            if msg.get("role") == "system":
                existing = str(msg.get("content") or "")
                msg["content"] = f"{existing}\n\n{note}" if existing else note
                return updated
        return [{"role": "system", "content": note}, *updated]

    @classmethod
    def _messages_to_prompt_emulated_openai(
        cls,
        messages: list[Message],
        tools: list[ToolDefinition],
        *,
        schema_note: str | None = None,
    ) -> list[dict[str, Any]]:
        oai_messages: list[dict[str, Any]] = []
        for msg in messages:
            if msg.role in (Role.SYSTEM, Role.USER):
                oai_messages.append({"role": msg.role.value, "content": msg.content})
            elif msg.role == Role.ASSISTANT:
                parts: list[str] = [msg.content] if msg.content else []
                for tc in msg.tool_calls or ():
                    payload = json.dumps({"name": tc.name, "arguments": tc.arguments})
                    parts.append(f"```tool_call\n{payload}\n```")
                oai_messages.append({"role": "assistant", "content": "\n\n".join(parts)})
            elif msg.role == Role.TOOL:
                call_tag = f" {msg.tool_call_id}" if msg.tool_call_id else ""
                oai_messages.append(
                    {
                        "role": "user",
                        "content": f"[Tool Result{call_tag}]\n{tool_content_with_note(msg)}",
                    }
                )
        instructions = cls._format_tool_emulation_instructions(tools, schema_note)
        return cls._append_system_guidance(oai_messages, instructions)

    @staticmethod
    def _extract_emulated_tool_calls(content: str) -> tuple[str | None, list[ToolCall]]:
        tool_calls: list[ToolCall] = []
        matches = list(_EMULATED_TOOL_CALL_RE.finditer(content))
        if not matches:
            return content, []
        for match in matches:
            raw = match.group(1).strip()
            try:
                parsed = json.loads(raw)
            except json.JSONDecodeError:
                continue
            if not isinstance(parsed, dict) or not parsed.get("name"):
                continue
            raw_args = parsed.get("arguments")
            args = dict(raw_args) if isinstance(raw_args, dict) else {}
            tool_calls.append(
                ToolCall(
                    id=f"emulated_call_{uuid.uuid4().hex[:12]}",
                    name=str(parsed["name"]),
                    arguments=args,
                )
            )
        if not tool_calls:
            return content, []
        stripped = _EMULATED_TOOL_CALL_RE.sub("", content).strip()
        return stripped or None, tool_calls

    def _build_request_body(
        self,
        messages: list[Message],
        tools: list[ToolDefinition] | None,
        config: LLMConfig,
    ) -> dict[str, Any]:
        """Build the OpenAI Chat Completions request body with capability fallbacks."""
        caps = self.capabilities(config.model)
        use_prompt_tools = bool(tools) and not caps.tool_calling
        schema_note: str | None = None
        if config.response_schema and not caps.structured_output:
            schema_json = json.dumps(config.response_schema, sort_keys=True)
            schema_note = (
                "Respond with a single valid JSON object conforming strictly to this schema:\n"
                f"{schema_json}"
            )

        if use_prompt_tools and tools is not None:
            oai_messages = self._messages_to_prompt_emulated_openai(
                messages, tools, schema_note=schema_note
            )
        else:
            oai_messages = self._messages_to_openai(messages)
            if schema_note:
                oai_messages = self._append_system_guidance(oai_messages, schema_note)

        body: dict[str, Any] = {
            "model": config.model,
            "messages": oai_messages,
        }
        accepts_sampling = _accepts_sampling_params(config.model)
        if accepts_sampling:
            body["temperature"] = config.temperature
            body["top_p"] = config.top_p
        if accepts_sampling or not self._base_url.startswith(_OPENAI_BASE_URL):
            body["max_tokens"] = config.max_tokens
        else:
            # OpenAI's reasoning models reject ``max_tokens`` on Chat Completions.
            body["max_completion_tokens"] = config.max_tokens
        if config.reasoning_effort:
            body["reasoning_effort"] = config.reasoning_effort.strip().lower()

        if config.response_schema and caps.structured_output:
            body["response_format"] = {
                "type": "json_schema",
                "json_schema": {
                    "name": "structured_output",
                    "schema": config.response_schema,
                    "strict": True,
                },
            }

        if tools and not use_prompt_tools:
            body["tools"] = [
                {
                    "type": "function",
                    "function": {
                        "name": t.name,
                        "description": t.description,
                        "parameters": t.parameters,
                    },
                }
                for t in tools
            ]
            body["tool_choice"] = "auto"
            if caps.parallel_tool_calls and config.parallel_tool_calls is not None:
                body["parallel_tool_calls"] = config.parallel_tool_calls

        return body

    @staticmethod
    def _messages_to_openai(messages: list[Message]) -> list[dict[str, Any]]:
        """Convert internal messages to OpenAI chat format."""
        oai_messages: list[dict[str, Any]] = []

        for msg in messages:
            if msg.role == Role.SYSTEM:
                oai_messages.append({"role": "system", "content": msg.content})
            elif msg.role == Role.USER:
                oai_messages.append({"role": "user", "content": _chat_user_content(msg)})
            elif msg.role == Role.ASSISTANT:
                m: dict[str, Any] = {"role": "assistant", "content": msg.content}
                if msg.tool_calls:
                    m["tool_calls"] = [
                        {
                            "id": tc.id,
                            "type": "function",
                            "function": {
                                "name": tc.name,
                                "arguments": json.dumps(tc.arguments),
                            },
                        }
                        for tc in msg.tool_calls
                    ]
                oai_messages.append(m)
            elif msg.role == Role.TOOL:
                oai_messages.append(
                    {
                        "role": "tool",
                        "tool_call_id": msg.tool_call_id or "",
                        "content": tool_content_with_note(msg),
                    }
                )

        return oai_messages

    def _parse_response(self, data: dict[str, Any], model: str) -> LLMResponse:
        """Parse an OpenAI Chat Completions response."""
        choices = data.get("choices", [])
        if not choices:
            return LLMResponse(content=None, model=model, finish_reason="error")

        choice = choices[0]
        message = choice.get("message", {})
        finish_reason = choice.get("finish_reason", "stop")

        content = message.get("content")
        tool_calls = self._parse_tool_calls(message.get("tool_calls"))
        caps = self.capabilities(model)
        if not tool_calls and not caps.tool_calling and isinstance(content, str) and content:
            content, tool_calls = self._extract_emulated_tool_calls(content)

        raw_reasoning = message.get("reasoning_content") or message.get("reasoning")
        reasoning_blocks = (
            [{"type": "reasoning_content", "text": raw_reasoning}]
            if isinstance(raw_reasoning, str) and raw_reasoning.strip()
            else []
        )

        usage_data = data.get("usage") or {}
        cached = int((usage_data.get("prompt_tokens_details") or {}).get("cached_tokens", 0))
        reasoning_toks = int(
            (usage_data.get("completion_tokens_details") or {}).get("reasoning_tokens", 0)
        )
        usage = TokenUsage(
            prompt_tokens=usage_data.get("prompt_tokens", 0),
            completion_tokens=usage_data.get("completion_tokens", 0),
            total_tokens=usage_data.get("total_tokens", 0),
            cached_prompt_tokens=cached,
            reasoning_tokens=reasoning_toks,
        )

        mapped_reason = self._map_finish_reason(finish_reason, tool_calls)
        return LLMResponse(
            content=content,
            tool_calls=tool_calls,
            usage=usage,
            model=model,
            finish_reason=mapped_reason,
            reported_model=data.get("model"),
            response_id=data.get("id"),
            reasoning_blocks=reasoning_blocks,
        )

    async def _iter_responses_stream(
        self, response: httpx.Response, model: str
    ) -> AsyncIterator[LLMResponse]:
        """Yield parsed Responses API stream events.

        ``response.completed`` repeats the whole answer. Once text deltas have
        streamed it, the final chunk carries no text, or callers that join the
        chunks would show and store the answer twice (#709).
        """
        streamed_text = False
        async for line in response.aiter_lines():
            if not line.startswith("data: "):
                continue
            raw = line[6:]
            if raw.strip() == "[DONE]":
                break
            try:
                chunk = json.loads(raw)
            except json.JSONDecodeError:
                continue
            parsed = self._parse_responses_stream_event(chunk, model)
            if parsed is None:
                continue
            if chunk.get("type") == "response.output_text.delta":
                streamed_text = streamed_text or bool(parsed.content)
            elif streamed_text and parsed.content:
                parsed = dataclasses.replace(parsed, content=None)
            yield parsed

    async def _iter_chat_stream(
        self, response: httpx.Response, model: str
    ) -> AsyncIterator[LLMResponse]:
        """Yield parsed Chat Completions chunks, emitting tool calls whole at the end."""
        tool_buffer = ChatStreamToolBuffer()
        finish_reason = ""
        async for line in response.aiter_lines():
            if not line.startswith("data: "):
                continue
            raw = line[6:]
            if raw.strip() == "[DONE]":
                break
            try:
                chunk = json.loads(raw)
            except json.JSONDecodeError:
                continue
            choices = chunk.get("choices") or []
            if choices:
                tool_buffer.add((choices[0].get("delta") or {}).get("tool_calls"))
            parsed = self._parse_stream_chunk(chunk, model)
            finish_reason = parsed.finish_reason or finish_reason
            parsed.tool_calls = []
            yield parsed
        tool_calls = tool_buffer.build()
        if tool_calls:
            yield LLMResponse(
                content=None,
                tool_calls=tool_calls,
                model=model,
                finish_reason=self._map_finish_reason(finish_reason, tool_calls),
            )

    def _parse_stream_chunk(self, data: dict[str, Any], model: str) -> LLMResponse:
        """Parse a single SSE chunk from a Chat Completions stream."""
        usage_data = data.get("usage") or {}
        usage = TokenUsage(
            prompt_tokens=int(usage_data.get("prompt_tokens", 0) or 0),
            completion_tokens=int(usage_data.get("completion_tokens", 0) or 0),
            total_tokens=int(usage_data.get("total_tokens", 0) or 0),
            cached_prompt_tokens=int(
                (usage_data.get("prompt_tokens_details") or {}).get("cached_tokens", 0) or 0
            ),
            reasoning_tokens=int(
                (usage_data.get("completion_tokens_details") or {}).get("reasoning_tokens", 0) or 0
            ),
        )
        choices = data.get("choices", [])
        if not choices:
            return LLMResponse(content=None, usage=usage, model=model, finish_reason="")

        delta = choices[0].get("delta", {})
        content = delta.get("content")
        tool_calls = self._parse_tool_calls(delta.get("tool_calls"))
        finish_reason = choices[0].get("finish_reason") or ""

        return LLMResponse(
            content=content,
            tool_calls=tool_calls,
            usage=usage,
            model=model,
            finish_reason=finish_reason,
        )

    @staticmethod
    def _parse_tool_calls(
        raw_calls: list[dict[str, Any]] | None,
    ) -> list[ToolCall]:
        """Parse OpenAI tool_calls into our ToolCall objects."""
        if not raw_calls:
            return []
        result: list[ToolCall] = []
        for tc in raw_calls:
            fn = tc.get("function", {})
            args_str = fn.get("arguments") or "{}"
            try:
                args = json.loads(args_str) if isinstance(args_str, str) else args_str
            except json.JSONDecodeError:
                args = {}
            result.append(
                ToolCall(
                    id=tc.get("id") or f"call_{uuid.uuid4().hex[:12]}",
                    name=fn.get("name", ""),
                    arguments=args if isinstance(args, dict) else {},
                )
            )
        return result

    @staticmethod
    def _map_finish_reason(oai_reason: str, tool_calls: list[ToolCall]) -> str:
        """Map OpenAI finish reason to our standard reasons."""
        if tool_calls:
            return "tool_calls"
        mapping = {
            "stop": "stop",
            "length": "length",
            "content_filter": "error",
        }
        return mapping.get(oai_reason, "stop")

    # ------------------------------------------------------------------
    # HTTP + Retry
    # ------------------------------------------------------------------

    @staticmethod
    def _compute_delay(attempt: int, resp: httpx.Response | None = None) -> float:
        """Compute the retry delay, respecting Retry-After if present."""
        if resp is not None:
            retry_after = resp.headers.get("Retry-After") or resp.headers.get("retry-after")
            if retry_after:
                try:
                    parsed: float = float(retry_after)
                    return min(parsed, _BACKOFF_MAX)
                except ValueError:
                    pass
        delay: float = _BACKOFF_BASE * (2**attempt)
        jitter = random.uniform(0, delay * 0.25)  # noqa: S311
        capped: float = min(delay + jitter, _BACKOFF_MAX)
        return capped

    async def _post_with_retry(
        self,
        url: str,
        body: dict[str, Any],
        config: LLMConfig,
    ) -> dict[str, Any]:
        """POST with exponential backoff retry on retryable errors."""
        last_exc: Exception | None = None

        max_retries = _MAX_RETRIES if config.max_retries is None else config.max_retries
        for attempt in range(max_retries + 1):
            try:
                resp = await post_reaching_provider(
                    self._client,
                    url,
                    provider=self.label,
                    base_url=self._base_url,
                    logger=logger,
                    json=body,
                    timeout=request_timeout(config.timeout_seconds),
                )
                if resp.status_code in _RETRYABLE_STATUS_CODES:
                    if attempt < max_retries and not is_quota_exhausted(resp):
                        delay = self._compute_delay(attempt, resp)
                        logger.warning(
                            "openai_retryable_error",
                            status_code=resp.status_code,
                            delay=round(delay, 1),
                            attempt=attempt + 1,
                            max_retries=max_retries,
                        )
                        await asyncio.sleep(delay)
                        continue
                    message = retries_exhausted_message(self.label, resp, max_retries)
                    if resp.status_code == 429:
                        raise LLMRateLimitError(message)
                    raise LLMResponseError(message)

                self._check_status(resp)

                try:
                    return resp.json()  # type: ignore[no-any-return]
                except (json.JSONDecodeError, ValueError) as exc:
                    if attempt < max_retries:
                        logger.warning(
                            "openai_malformed_response",
                            attempt=attempt + 1,
                            max_retries=max_retries,
                        )
                        await asyncio.sleep(_BACKOFF_BASE)
                        continue
                    raise LLMResponseError(
                        f"Malformed JSON response from {self.label} API"
                    ) from exc

            except httpx.TimeoutException as exc:
                last_exc = exc
                if attempt < max_retries:
                    logger.warning(
                        "openai_timeout",
                        attempt=attempt + 1,
                        max_retries=max_retries,
                    )
                    await asyncio.sleep(_BACKOFF_BASE)
                    continue
                raise LLMTimeoutError(
                    f"{self.label} request timed out after {config.timeout_seconds}s "
                    f"({max_retries} retries exhausted)"
                ) from last_exc

        msg = "Unexpected retry loop exit"
        raise LLMResponseError(msg)  # pragma: no cover

    def _check_status(self, resp: httpx.Response) -> None:
        """Raise specific errors for non-retryable status codes."""
        status_code = resp.status_code
        if status_code == 401:
            raise LLMAuthError(
                f"{self.label} authentication failed (HTTP 401). Check your API key."
            )
        if status_code == 403:
            raise LLMAuthError(forbidden_message(self.label, resp, self.key_env))
        if status_code >= 400:
            try:
                body = resp.json()
                detail = body.get("error", {}).get("message", resp.text[:500])
            except Exception:  # noqa: BLE001
                detail = resp.text[:500]
            logger.error("openai_api_error", status_code=status_code, detail=detail)
            raise LLMResponseError(f"{self.label} API error (HTTP {status_code}): {detail}")
