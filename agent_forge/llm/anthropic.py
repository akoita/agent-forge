"""Anthropic LLM provider adapter.

Uses the Anthropic Messages REST API via httpx. Handles tool mapping
(``tool_use`` / ``tool_result`` content blocks), streaming, and retry
logic per spec § 4.1 and § 7.2.
"""

from __future__ import annotations

import asyncio
import json
import random
import re
from typing import TYPE_CHECKING, Any

if TYPE_CHECKING:
    from collections.abc import AsyncIterator

    from agent_forge.llm.base import ToolDefinition
    from agent_forge.llm.capabilities import ProviderCapabilities

import httpx

from agent_forge.llm.anthropic_resume import (
    CUT_OFF_REASONS,
    RESUMPTION_BETA,
    enable_resumption,
    resuming_body,
    resumption_token,
)
from agent_forge.llm.base import (
    LLMConfig,
    LLMProvider,
    LLMResponse,
    Message,
    Role,
    TokenUsage,
    ToolCall,
)
from agent_forge.llm.capabilities import resolve_capabilities
from agent_forge.llm.errors import (
    LLMAuthError,
    LLMError,
    LLMRateLimitError,
    LLMRefusalError,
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

logger = get_logger("anthropic")

_ANTHROPIC_BASE_URL = "https://api.anthropic.com/v1"
_DEFAULT_MODEL = "claude-sonnet-5-6"
#: Above this output cap, ``complete`` streams the request so a long reply
#: does not hit the request timeout.
_NON_STREAMING_MAX_TOKENS = 16_000
_ANTHROPIC_VERSION = "2023-06-01"

# Retry config per spec § 7.2
_MAX_RETRIES = 5
_BACKOFF_BASE = 2.0  # seconds
_BACKOFF_MAX = 30.0  # cap delay at 30s
_RETRYABLE_STATUS_CODES = {429, 500, 502, 503, 529}  # 529 = overloaded
_EMPTY_ERROR_RESULT = "[ERROR] The tool failed and returned no output."


# Models that reject ``temperature``/``top_p`` (removed, or non-default values
# refused): Fable/Mythos, Opus 4.7+, and the Sonnet and Haiku 5 families.
_NO_SAMPLING_PARAMS_RE = re.compile(
    r"^claude-(?:fable|mythos|opus-5|opus-4-[7-9]|sonnet-5|haiku-5)(?:[.\-_]|$)"
)


# Models that return a 400 for ``thinking: {"type": "disabled"}``: thinking is
# always on (Fable, Mythos, Opus 5.5 and 5.6, Sonnet 5.6), or turns off only with
# ``between_tools`` (Sonnet 5.5).
_THINKING_ALWAYS_ON_RE = re.compile(r"^claude-(?:fable|mythos|opus-5-[56]|sonnet-5-6)(?:[.\-_]|$)")
_BETWEEN_TOOLS_RE = re.compile(r"^claude-sonnet-5-5(?:[.\-_]|$)")
#: Models that write progress notes between tool calls as thinking blocks,
#: empty unless the request asks for ``thinking.display: "updates"``.
_PROGRESS_UPDATES_RE = re.compile(r"^claude-(?:fable|mythos|opus-5-[56]|sonnet-5-[56])(?:[.\-_]|$)")
_PROGRESS_UPDATES_BETA = "thinking-display-updates-2026-08-18"
#: Models that refuse, on every account, a thinking block sent back after the
#: system prompt, the tools or an earlier message changed. A run changes them
#: when it compacts its history or when a chat switches agents, so the request
#: asks the API to drop such blocks instead of failing.
_BOUND_THINKING_RE = re.compile(r"^claude-(?:fable-5-2|mythos-5-2|opus-5-6|sonnet-5-6)(?:[.\-_]|$)")
_BLOCK_BINDING_BETA = "thinking-binding-controls-2026-08-01"
#: Text of a progress block that stands in for work cut off by a stop.
_INTERRUPTED_PROGRESS = "This part of the response was interrupted before it finished."
# Models that accept ``disabled`` only at effort ``high`` or below.
_DISABLED_UP_TO_HIGH_RE = re.compile(r"^claude-(?:opus-5(?![.\-_][56])|haiku-5-5)(?:[.\-_]|$)")


def _refusal_message(stop_details: dict[str, Any] | None) -> str:
    category = (stop_details or {}).get("category") or "unspecified"
    explanation = (stop_details or {}).get("explanation") or ""
    message = f"Claude declined this request (refusal category: {category})."
    return f"{message} {explanation}".strip()


def _token_usage(
    *, input_tokens: int, output_tokens: int, cache_read: int, cache_write: int
) -> TokenUsage:
    """Map Anthropic usage to :class:`TokenUsage`.

    Anthropic's ``input_tokens`` leaves out cache reads and cache writes, while
    ``TokenUsage.prompt_tokens`` counts every prompt token (cached ones in
    ``cached_prompt_tokens``), as the OpenAI and Gemini adapters do. Cost
    estimates and the context meter both rely on that.
    """
    prompt = input_tokens + cache_read + cache_write
    return TokenUsage(
        prompt_tokens=prompt,
        completion_tokens=output_tokens,
        total_tokens=prompt + output_tokens,
        cached_prompt_tokens=cache_read,
    )


def _accepts_sampling_params(model: str) -> bool:
    """Return whether the model still accepts ``temperature`` and ``top_p``."""
    return _NO_SAMPLING_PARAMS_RE.match(model.strip().lower()) is None


class AnthropicProvider(LLMProvider):
    """Anthropic adapter using the Messages REST API with httpx."""

    def __init__(
        self,
        api_key: str,
        *,
        base_url: str | None = None,
        capability_overrides: dict[str, Any] | None = None,
    ) -> None:
        self._api_key = api_key
        self._base_url = base_url or _ANTHROPIC_BASE_URL
        self._capability_overrides = dict(capability_overrides or {})
        # Beta features are only sent to Anthropic's own API; a gateway or
        # compatible endpoint may reject an unknown beta value.
        self._first_party = self._base_url.rstrip("/") == _ANTHROPIC_BASE_URL.rstrip("/")
        self._client = httpx.AsyncClient(
            base_url=self._base_url,
            timeout=httpx.Timeout(120.0),
            headers={
                "x-api-key": api_key,
                "anthropic-version": _ANTHROPIC_VERSION,
                "Content-Type": "application/json",
            },
        )

    def capabilities(self, model: str | None = None) -> ProviderCapabilities:
        """Return declared capabilities for Anthropic Messages API."""
        return resolve_capabilities(
            "anthropic",
            model or _DEFAULT_MODEL,
            overrides=self._capability_overrides or None,
        )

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
        """Send a completion request and return the full response.

        A request whose output cap is above ``_NON_STREAMING_MAX_TOKENS`` is
        streamed and assembled here: a long reply on one non-streamed request
        can outlast the request timeout. So is one that may be resumed.
        """
        cfg = config or LLMConfig(model=_DEFAULT_MODEL)
        if cfg.max_tokens > _NON_STREAMING_MAX_TOKENS:
            return await self._complete_streamed(messages, tools, cfg)
        body = self._build_request_body(messages, tools, cfg)
        if "resumption" in body:
            return await self._complete_streamed(messages, tools, cfg)

        data = await self._post_with_retry("/messages", body, cfg)
        return self._parse_response(data, cfg.model)

    async def _complete_streamed(
        self,
        messages: list[Message],
        tools: list[ToolDefinition] | None,
        cfg: LLMConfig,
    ) -> LLMResponse:
        """Stream one request and return it as a single response."""
        text: list[str] = []
        final: LLMResponse | None = None
        async for chunk in self.stream(messages, tools=tools, config=cfg):
            if chunk.finish_reason:
                final = chunk
            elif chunk.content:
                text.append(chunk.content)
        if final is None:
            raise LLMResponseError("Anthropic stream ended without a message")
        final.content = "".join(text) or None
        return final

    async def stream(
        self,
        messages: list[Message],
        tools: list[ToolDefinition] | None = None,
        config: LLMConfig | None = None,
    ) -> AsyncIterator[LLMResponse]:
        """Stream partial responses as they arrive via SSE.

        A reply that stops before its end is continued with its resumption
        token while ``config.allow_resume`` agrees, and arrives as one reply:
        the last chunk adds up the usage of every request.
        """
        cfg = config or LLMConfig(model=_DEFAULT_MODEL)
        first_body = self._build_request_body(messages, tools, cfg)
        first_body["stream"] = True

        body = first_body
        blocks: list[dict[str, Any]] = []
        paused: LLMResponse | None = None
        while True:
            assembler = _StreamAssembler(cfg.model, progress=_asks_for_progress_updates(body))
            try:
                async for chunk in self._stream_request(body, cfg, assembler):
                    yield chunk
            except LLMError as exc:
                if paused is None:
                    raise
                # What arrived before is paid for and shown: keep it as a cut-off reply.
                logger.warning("anthropic_resume_failed", error=str(exc))
                yield paused
                return
            final = assembler.final(self._map_finish_reason, earlier=blocks, paused=paused)
            token = resumption_token(assembler.stop_details)
            if token is None or cfg.allow_resume is None or not cfg.allow_resume(final.usage):
                yield final
                return
            logger.info("anthropic_reply_resumed", output_tokens=final.usage.completion_tokens)
            blocks = [*blocks, *assembler.complete_blocks()]
            body = resuming_body(first_body, blocks, token)
            paused = final

    async def _stream_request(
        self, body: dict[str, Any], cfg: LLMConfig, assembler: _StreamAssembler
    ) -> AsyncIterator[LLMResponse]:
        """Send one request, feed ``assembler`` and yield what to show live."""
        max_retries = _MAX_RETRIES if cfg.max_retries is None else cfg.max_retries
        try:
            for attempt in range(max_retries + 1):
                async with self._client.stream(
                    "POST",
                    "/messages",
                    json=body,
                    headers=_beta_headers(body),
                    timeout=request_timeout(cfg.timeout_seconds),
                ) as response:
                    if response.status_code >= 400:
                        await retry_stream_error(
                            response,
                            provider="Anthropic",
                            attempt=attempt,
                            max_retries=max_retries,
                            retryable=_RETRYABLE_STATUS_CODES,
                            compute_delay=self._compute_delay,
                            check_status=self._check_status,
                            logger=logger,
                        )
                        continue
                    async for line in response.aiter_lines():
                        if not line.startswith("data: "):
                            continue
                        raw = line[6:]
                        if raw.strip() == "[DONE]":
                            break
                        try:
                            event = json.loads(raw)
                        except json.JSONDecodeError:
                            continue
                        text = assembler.ingest(event)
                        if text:
                            yield LLMResponse(content=text, model=cfg.model, finish_reason="")
                        note = assembler.pop_progress()
                        if note:
                            yield LLMResponse(
                                content=None, progress=note, model=cfg.model, finish_reason=""
                            )
                    return
        except httpx.TransportError as exc:
            raise_stream_transport_error(
                exc,
                provider="Anthropic",
                base_url=self._base_url,
                timeout_seconds=cfg.timeout_seconds,
            )

    # ------------------------------------------------------------------
    # Request Building
    # ------------------------------------------------------------------

    @staticmethod
    def _apply_message_cache_breakpoint(
        api_messages: list[dict[str, Any]],
        breakpoint_index: int | None,
    ) -> None:
        if breakpoint_index is None or breakpoint_index <= 0:
            return
        # breakpoint_index counts the system message at index 0; map to api_messages index
        msg_idx = breakpoint_index - 1
        if not (0 <= msg_idx < len(api_messages)):
            return
        target = api_messages[msg_idx]
        content = target.get("content")
        if isinstance(content, str) and content:
            target["content"] = [
                {"type": "text", "text": content, "cache_control": {"type": "ephemeral"}}
            ]
        elif (
            target.get("role") == "user"
            and isinstance(content, list)
            and content
            and isinstance(content[-1], dict)
            and content[-1].get("type") in ("text", "image")
        ):
            content[-1] = {**content[-1], "cache_control": {"type": "ephemeral"}}

    @staticmethod
    def _disabled_thinking(model: str, effort: str) -> dict[str, Any] | None:
        """Return the thinking-off form the model accepts, or None to omit ``thinking``."""
        if _THINKING_ALWAYS_ON_RE.match(model):
            return None  # Thinking is always on; lower effort instead.
        high_or_below = effort in ("", "low", "medium", "high")
        if _BETWEEN_TOOLS_RE.match(model):
            return {"type": "between_tools"} if high_or_below else None
        if _DISABLED_UP_TO_HIGH_RE.match(model) and not high_or_below:
            return None
        return {"type": "disabled"}

    @staticmethod
    def _mark_latest_message_for_cache(api_messages: list[dict[str, Any]]) -> None:
        """Cache the whole conversation so far, not only the system prompt (#521).

        With the system, tools and compaction-summary breakpoints this is the
        fourth and last breakpoint a request may carry.
        """
        if not api_messages:
            return
        target = api_messages[-1]
        content = target.get("content")
        if isinstance(content, str) and content:
            target["content"] = [
                {"type": "text", "text": content, "cache_control": {"type": "ephemeral"}}
            ]
        elif isinstance(content, list) and content and isinstance(content[-1], dict):
            content[-1] = {**content[-1], "cache_control": {"type": "ephemeral"}}

    @staticmethod
    def _apply_thinking_config(body: dict[str, Any], config: LLMConfig) -> None:
        model = config.model.strip().lower()
        effort = (config.reasoning_effort or "").strip().lower()
        # Models that reject sampling parameters also reject budget_tokens.
        budget_ok = _accepts_sampling_params(model)
        thinking: dict[str, Any] | None = None
        if config.thinking_mode == "adaptive":
            thinking = {"type": "adaptive"}
        elif config.thinking_mode == "disabled":
            thinking = AnthropicProvider._disabled_thinking(model, effort)
        elif config.thinking_budget_tokens is not None and config.thinking_budget_tokens > 0:
            thinking = (
                {"type": "enabled", "budget_tokens": config.thinking_budget_tokens}
                if budget_ok
                else {"type": "adaptive"}
            )
        elif config.thinking_mode == "enabled":
            thinking = (
                {"type": "enabled", "budget_tokens": 1024} if budget_ok else {"type": "adaptive"}
            )
        if thinking is not None:
            body["thinking"] = thinking

        if effort:
            body.setdefault("output_config", {})["effort"] = effort

    def _build_request_body(
        self,
        messages: list[Message],
        tools: list[ToolDefinition] | None,
        config: LLMConfig,
    ) -> dict[str, Any]:
        """Build the Anthropic Messages API request body."""
        system_text, api_messages = self._messages_to_anthropic(messages)
        if config.cache_key:
            self._apply_message_cache_breakpoint(api_messages, config.cache_breakpoint_index)
            self._mark_latest_message_for_cache(api_messages)

        body: dict[str, Any] = {
            "model": config.model,
            "messages": api_messages,
            "max_tokens": config.max_tokens,
        }
        self._apply_thinking_config(body, config)
        if self._first_party:
            _ask_for_progress_updates(body, config.model)
            _drop_unbound_thinking(body, config.model)
        if _accepts_sampling_params(config.model):
            body["temperature"] = config.temperature
            body["top_p"] = config.top_p

        if system_text:
            body["system"] = (
                [{"type": "text", "text": system_text, "cache_control": {"type": "ephemeral"}}]
                if config.cache_key
                else system_text
            )

        if tools:
            api_tools: list[dict[str, Any]] = [
                {
                    "name": t.name,
                    "description": t.description,
                    "input_schema": t.parameters,
                }
                for t in tools
            ]
            if config.cache_key and api_tools:
                api_tools[-1]["cache_control"] = {"type": "ephemeral"}
            body["tools"] = api_tools
            if config.parallel_tool_calls is False:
                body["tool_choice"] = {"type": "auto", "disable_parallel_tool_use": True}

        if config.response_schema:
            body.setdefault("output_config", {})["format"] = {
                "type": "json_schema",
                "schema": config.response_schema,
            }
        if self._first_party:
            enable_resumption(body, config)
        return body

    @staticmethod
    def _user_content(msg: Message) -> str | list[dict[str, Any]]:
        """Return user content, as blocks when the message carries images."""
        if not msg.images:
            return msg.content
        blocks: list[dict[str, Any]] = [
            {
                "type": "image",
                "source": {"type": "base64", "media_type": img.mime_type, "data": img.data},
            }
            for img in msg.images
        ]
        if msg.content:
            blocks.append({"type": "text", "text": msg.content})
        return blocks

    @staticmethod
    def _append_tool_result(api_messages: list[dict[str, Any]], msg: Message) -> None:
        """Add a tool result, in the same user message as the rest of its batch.

        Results of one parallel batch go back in one user message; separate
        messages teach the model to stop calling tools in parallel. A
        harness note on the result follows the batch as a text block.
        """
        block: dict[str, Any] = {
            "type": "tool_result",
            "tool_use_id": msg.tool_call_id or "",
            "content": msg.content,
        }
        if msg.is_error:
            block["is_error"] = True
            if not msg.content.strip():
                # The API rejects an empty error result with HTTP 400, which
                # would end the run. Sessions saved earlier can still hold one.
                block["content"] = _EMPTY_ERROR_RESULT
        previous = api_messages[-1] if api_messages else None
        if (
            previous is not None
            and previous["role"] == "user"
            and isinstance(previous["content"], list)
            and previous["content"]
            and previous["content"][0].get("type") == "tool_result"
        ):
            content = previous["content"]
        else:
            content = []
            api_messages.append({"role": "user", "content": content})
        # Tool results come first in the message; a harness note follows them
        # as its own text block, so the model never reads it as tool output.
        first_text = next(
            (i for i, b in enumerate(content) if b.get("type") != "tool_result"), len(content)
        )
        content.insert(first_text, block)
        if msg.note:
            content.append({"type": "text", "text": msg.note})

    @staticmethod
    def _messages_to_anthropic(
        messages: list[Message],
    ) -> tuple[str | None, list[dict[str, Any]]]:
        """Convert internal messages to Anthropic format.

        Returns:
            A tuple of (system_text, api_messages).
        """
        system_text: str | None = None
        api_messages: list[dict[str, Any]] = []

        for msg in messages:
            if msg.role == Role.SYSTEM:
                system_text = msg.content
            elif msg.role == Role.USER:
                api_messages.append(
                    {
                        "role": "user",
                        "content": AnthropicProvider._user_content(msg),
                    }
                )
            elif msg.role == Role.ASSISTANT:
                if not msg.content and not msg.tool_calls:
                    # A turn that produced only thinking (for example, it stopped
                    # at max_tokens mid-thought) has nothing to replay. Sending
                    # its thinking alone is rejected: the final block of an
                    # assistant message cannot be `thinking`.
                    continue
                content: list[dict[str, Any]] = [
                    dict(block)
                    for block in (msg.reasoning_blocks or ())
                    # Another vendor's reasoning, from before a model switch, is refused.
                    if isinstance(block, dict)
                    and block.get("type") in ("thinking", "redacted_thinking")
                ]
                if msg.content:
                    content.append({"type": "text", "text": msg.content})
                if msg.tool_calls:
                    for tc in msg.tool_calls:
                        content.append(
                            {
                                "type": "tool_use",
                                "id": tc.id,
                                "name": tc.name,
                                "input": tc.arguments,
                            }
                        )
                api_messages.append(
                    {
                        "role": "assistant",
                        "content": content or msg.content,
                    }
                )
            elif msg.role == Role.TOOL:
                AnthropicProvider._append_tool_result(api_messages, msg)

        return system_text, api_messages

    # ------------------------------------------------------------------
    # Response Parsing
    # ------------------------------------------------------------------

    def _parse_response(self, data: dict[str, Any], model: str) -> LLMResponse:
        """Parse an Anthropic Messages API response."""
        content_blocks = data.get("content", [])
        stop_reason = data.get("stop_reason", "end_turn")
        if stop_reason == "refusal":
            raise LLMRefusalError(_refusal_message(data.get("stop_details")))

        text_parts: list[str] = []
        tool_calls: list[ToolCall] = []
        reasoning_blocks: list[dict[str, Any]] = []

        for block in content_blocks:
            block_type = block.get("type")
            if block_type in ("thinking", "redacted_thinking"):
                reasoning_blocks.append(dict(block))
            elif block_type == "text":
                text_parts.append(block.get("text", ""))
            elif block_type == "tool_use":
                tool_calls.append(
                    ToolCall(
                        id=block.get("id", ""),
                        name=block.get("name", ""),
                        arguments=block.get("input", {}),
                    )
                )

        usage_data = data.get("usage", {})
        usage = _token_usage(
            input_tokens=int(usage_data.get("input_tokens") or 0),
            output_tokens=int(usage_data.get("output_tokens") or 0),
            cache_read=int(usage_data.get("cache_read_input_tokens") or 0),
            cache_write=int(usage_data.get("cache_creation_input_tokens") or 0),
        )

        if stop_reason == "max_tokens":
            # A tool call cut off mid-input is incomplete: never run it.
            tool_calls = []
        mapped_reason = self._map_finish_reason(stop_reason, tool_calls)

        return LLMResponse(
            content="\n".join(text_parts) if text_parts else None,
            tool_calls=tool_calls,
            usage=usage,
            model=model,
            finish_reason=mapped_reason,
            reported_model=data.get("model"),
            response_id=data.get("id"),
            reasoning_blocks=reasoning_blocks,
        )

    @staticmethod
    def _map_finish_reason(anthropic_reason: str, tool_calls: list[ToolCall]) -> str:
        """Map Anthropic stop reason to our standard reasons.

        Raises:
            LLMResponseError: The conversation filled the model's context window,
                or the output never matched the requested schema, so the reply
                is not a finished answer.
        """
        if anthropic_reason == "model_context_window_exceeded":
            msg = f"Claude ran out of context window (stop_reason: {anthropic_reason})."
            raise LLMResponseError(msg)
        if anthropic_reason == "schema_enforcement_failed":
            msg = f"Claude's output did not match the schema (stop_reason: {anthropic_reason})."
            raise LLMResponseError(msg)
        if tool_calls:
            return "tool_calls"
        mapping = {
            "end_turn": "stop",
            "stop_sequence": "stop",
            "max_tokens": "length",
            "server_timeout": "length",
        }
        return mapping.get(anthropic_reason, "stop")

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
        # Exponential backoff with jitter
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
                    provider="Anthropic",
                    base_url=self._base_url,
                    logger=logger,
                    json=body,
                    headers=_beta_headers(body),
                    timeout=request_timeout(config.timeout_seconds),
                )
                if resp.status_code in _RETRYABLE_STATUS_CODES:
                    if attempt < max_retries and not is_quota_exhausted(resp):
                        delay = self._compute_delay(attempt, resp)
                        logger.warning(
                            "anthropic_retryable_error",
                            status_code=resp.status_code,
                            delay=round(delay, 1),
                            attempt=attempt + 1,
                            max_retries=max_retries,
                        )
                        await asyncio.sleep(delay)
                        continue
                    message = retries_exhausted_message("Anthropic", resp, max_retries)
                    if resp.status_code == 429:
                        raise LLMRateLimitError(message)
                    raise LLMResponseError(message)

                self._check_status(resp)

                try:
                    return resp.json()  # type: ignore[no-any-return]
                except (json.JSONDecodeError, ValueError) as exc:
                    if attempt < max_retries:
                        logger.warning(
                            "anthropic_malformed_response",
                            attempt=attempt + 1,
                            max_retries=max_retries,
                        )
                        await asyncio.sleep(_BACKOFF_BASE)
                        continue
                    raise LLMResponseError("Malformed JSON response from Anthropic API") from exc

            except httpx.TimeoutException as exc:
                last_exc = exc
                if attempt < max_retries:
                    logger.warning(
                        "anthropic_timeout",
                        attempt=attempt + 1,
                        max_retries=max_retries,
                    )
                    await asyncio.sleep(_BACKOFF_BASE)
                    continue
                raise LLMTimeoutError(
                    f"Anthropic request timed out after "
                    f"{config.timeout_seconds}s "
                    f"({max_retries} retries exhausted)"
                ) from last_exc

        # Should not reach here, but satisfy type checker
        msg = "Unexpected retry loop exit"
        raise LLMResponseError(msg)  # pragma: no cover

    @staticmethod
    def _check_status(resp: httpx.Response) -> None:
        """Raise specific errors for non-retryable status codes."""
        status_code = resp.status_code
        if status_code == 401:
            raise LLMAuthError(
                "Anthropic authentication failed (HTTP 401). Check your ANTHROPIC_API_KEY."
            )
        if status_code == 403:
            raise LLMAuthError(forbidden_message("Anthropic", resp, "ANTHROPIC_API_KEY"))
        if status_code >= 400:
            try:
                body = resp.json()
                detail = body.get("error", {}).get("message", resp.text[:500])
            except Exception:  # noqa: BLE001
                detail = resp.text[:500]
            logger.error(
                "anthropic_api_error",
                status_code=status_code,
                detail=detail,
            )
            raise LLMResponseError(f"Anthropic API error (HTTP {status_code}): {detail}")


def _ask_for_progress_updates(body: dict[str, Any], model: str) -> None:
    """Ask for the model's progress notes between tool calls as text.

    Only where thinking is adaptive (set or by default): an explicit off form
    such as ``between_tools`` is left alone.
    """
    if not _PROGRESS_UPDATES_RE.match(model.strip().lower()):
        return
    thinking = body.get("thinking")
    if thinking is None or thinking == {"type": "adaptive"}:
        body["thinking"] = {"type": "adaptive", "display": "updates"}


def _drop_unbound_thinking(body: dict[str, Any], model: str) -> None:
    """Ask the API to drop thinking blocks that no longer fit the history."""
    if not _BOUND_THINKING_RE.match(model.strip().lower()):
        return
    thinking = body.setdefault("thinking", {"type": "adaptive"})
    thinking["block_binding"] = {"prefix_mismatch_behavior": "drop_block"}


def _asks_for_progress_updates(body: dict[str, Any]) -> bool:
    thinking = body.get("thinking")
    return isinstance(thinking, dict) and thinking.get("display") == "updates"


def _beta_headers(body: dict[str, Any]) -> dict[str, str]:
    """Return the ``anthropic-beta`` header the request body needs, if any."""
    betas = [_PROGRESS_UPDATES_BETA] if _asks_for_progress_updates(body) else []
    if "block_binding" in (body.get("thinking") or {}):
        betas.append(_BLOCK_BINDING_BETA)
    if "resumption" in body:
        betas.append(RESUMPTION_BETA)
    return {"anthropic-beta": ",".join(betas)} if betas else {}


class _StreamAssembler:
    """Rebuild a full Anthropic message from Messages API stream events.

    Text arrives as ``text_delta`` events and is passed through live. Tool
    inputs arrive as ``input_json_delta`` fragments, thinking blocks as
    ``thinking_delta`` and ``signature_delta`` events, and usage in
    ``message_start`` and ``message_delta``. Those are only complete at the
    end of the stream, so :meth:`final` returns them in one response.
    """

    def __init__(self, model: str, *, progress: bool = False) -> None:
        self._model = model
        self._progress = progress
        self._pending_progress: str | None = None
        self._blocks: dict[int, dict[str, Any]] = {}
        self._input_json: dict[int, str] = {}
        self._incomplete: set[int] = set()
        self._input_tokens = 0
        self._cache_write_tokens = 0
        self._output_tokens = 0
        self._cached_tokens = 0
        self._stop_reason = "end_turn"
        self.stop_details: dict[str, Any] | None = None
        self._reported_model: str | None = None
        self._response_id: str | None = None

    def ingest(self, event: dict[str, Any]) -> str | None:
        """Record one stream event and return any text to show live."""
        event_type = event.get("type")
        index = event.get("index")
        if event_type == "message_start":
            message = event.get("message") or {}
            self._reported_model = message.get("model")
            self._response_id = message.get("id")
            self._record_usage(message.get("usage") or {})
        elif event_type == "content_block_start" and isinstance(index, int):
            self._blocks[index] = dict(event.get("content_block") or {})
        elif event_type == "content_block_delta" and isinstance(index, int):
            text = self._apply_delta(index, event.get("delta") or {})
            # A resumed reply repeats its unfinished block, already shown.
            return None if event.get("replayed") else text
        elif event_type == "content_block_stop" and isinstance(index, int):
            if event.get("incomplete"):
                self._incomplete.add(index)
            else:
                self._note_progress(self._blocks.get(index) or {})
        elif event_type == "message_delta":
            delta = event.get("delta") or {}
            self._stop_reason = delta.get("stop_reason") or self._stop_reason
            self.stop_details = delta.get("stop_details") or self.stop_details
            self._record_usage(event.get("usage") or {})
        elif event_type == "error":
            detail = (event.get("error") or {}).get("message") or "unknown error"
            raise LLMResponseError(f"Anthropic stream failed midway: {detail}")
        return None

    def _apply_delta(self, index: int, delta: dict[str, Any]) -> str | None:
        block = self._blocks.setdefault(index, {"type": "text", "text": ""})
        delta_type = delta.get("type")
        if delta_type == "text_delta":
            text = delta.get("text") or ""
            block["text"] = block.get("text", "") + text
            return text or None
        if delta_type == "input_json_delta":
            self._input_json[index] = self._input_json.get(index, "") + (
                delta.get("partial_json") or ""
            )
        elif delta_type == "thinking_delta":
            block["thinking"] = block.get("thinking", "") + (delta.get("thinking") or "")
        elif delta_type == "signature_delta":
            block["signature"] = delta.get("signature", "")
        return None

    def _note_progress(self, block: dict[str, Any]) -> None:
        """Keep a finished thinking block's text as a progress note.

        Under ``display: "updates"`` any non-empty thinking block is a
        progress note. The stand-in for interrupted work is not shown.
        """
        if not self._progress or block.get("type") != "thinking":
            return
        text = str(block.get("thinking") or "").strip()
        if text and text != _INTERRUPTED_PROGRESS:
            self._pending_progress = text

    def pop_progress(self) -> str | None:
        """Return the progress note finished since the last call, if any."""
        note, self._pending_progress = self._pending_progress, None
        return note

    def _record_usage(self, usage: dict[str, Any]) -> None:
        if "input_tokens" in usage:
            self._input_tokens = int(usage.get("input_tokens") or 0)
        if "output_tokens" in usage:
            self._output_tokens = int(usage.get("output_tokens") or 0)
        if "cache_read_input_tokens" in usage:
            self._cached_tokens = int(usage.get("cache_read_input_tokens") or 0)
        if "cache_creation_input_tokens" in usage:
            self._cache_write_tokens = int(usage.get("cache_creation_input_tokens") or 0)

    def complete_blocks(self) -> list[dict[str, Any]]:
        """Return the finished content blocks in order, with parsed tool inputs."""
        blocks: list[dict[str, Any]] = []
        for index in sorted(self._blocks.keys() - self._incomplete):
            block = self._blocks[index]
            raw_input = self._input_json.get(index, "")
            if block.get("type") == "tool_use" and raw_input.strip():
                try:
                    block = {**block, "input": json.loads(raw_input)}
                except json.JSONDecodeError:
                    block = {**block, "input": {}}
            blocks.append(block)
        return blocks

    def final(
        self,
        map_finish_reason: Any,
        *,
        earlier: list[dict[str, Any]] | None = None,
        paused: LLMResponse | None = None,
    ) -> LLMResponse:
        """Return the tool calls, reasoning blocks and usage collected so far.

        Args:
            map_finish_reason: Maps the stop reason and tool calls to ours.
            earlier: Complete blocks from the requests this one resumed.
            paused: The turn's response before this request, whose usage is added.
        """
        if self._stop_reason == "refusal":
            raise LLMRefusalError(_refusal_message(self.stop_details))
        tool_calls: list[ToolCall] = []
        reasoning_blocks: list[dict[str, Any]] = []
        for block in [*(earlier or []), *self.complete_blocks()]:
            block_type = block.get("type")
            if block_type in ("thinking", "redacted_thinking"):
                reasoning_blocks.append(block)
            elif block_type == "tool_use" and self._stop_reason not in CUT_OFF_REASONS:
                # A tool call in a cut-off reply may be incomplete: never run it.
                arguments = block.get("input")
                tool_calls.append(
                    ToolCall(
                        id=str(block.get("id", "")),
                        name=str(block.get("name", "")),
                        arguments=arguments if isinstance(arguments, dict) else {},
                    )
                )
        usage = _token_usage(
            input_tokens=self._input_tokens,
            output_tokens=self._output_tokens,
            cache_read=self._cached_tokens,
            cache_write=self._cache_write_tokens,
        )
        return LLMResponse(
            content=None,
            tool_calls=tool_calls,
            usage=paused.usage + usage if paused else usage,
            model=self._model,
            finish_reason=map_finish_reason(self._stop_reason, tool_calls),
            reported_model=self._reported_model,
            response_id=self._response_id,
            reasoning_blocks=reasoning_blocks,
            context_tokens=usage.prompt_tokens if paused else None,
        )
