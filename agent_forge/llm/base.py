"""LLM provider base classes and data models.

Defines the unified interface for interacting with multiple LLM providers
(Gemini, OpenAI, Anthropic) via a common adapter pattern.
"""

from __future__ import annotations

from abc import ABC, abstractmethod
from dataclasses import dataclass, field
from enum import Enum
from typing import TYPE_CHECKING, Any

from agent_forge.llm.capabilities import ProviderCapabilities
from agent_forge.token_budget import weighted_tokens

if TYPE_CHECKING:
    from collections.abc import AsyncIterator, Callable


class Role(Enum):
    """Message role in a conversation."""

    SYSTEM = "system"
    USER = "user"
    ASSISTANT = "assistant"
    TOOL = "tool"


@dataclass
class ToolCall:
    """A tool invocation requested by the LLM."""

    id: str
    name: str
    arguments: dict[str, object]
    thought_signature: str | None = None  # Gemini 3.x thought signatures


@dataclass
class ToolDefinition:
    """Schema describing a tool available to the LLM."""

    name: str
    description: str
    parameters: dict[str, object]  # JSON Schema object


@dataclass
class TokenUsage:
    """Token consumption for a single LLM request."""

    prompt_tokens: int
    completion_tokens: int
    total_tokens: int
    cached_prompt_tokens: int = 0
    reasoning_tokens: int = 0
    reported_cost_usd: float | None = None

    @property
    def budget_tokens(self) -> int:
        """Tokens to count against a token budget: cached prompt tokens weigh a tenth."""
        return weighted_tokens(self.total_tokens, self.cached_prompt_tokens)

    def __add__(self, other: TokenUsage) -> TokenUsage:
        """Combine two TokenUsage instances."""
        combined_cost: float | None = None
        if self.reported_cost_usd is not None or other.reported_cost_usd is not None:
            combined_cost = (self.reported_cost_usd or 0.0) + (other.reported_cost_usd or 0.0)
        return TokenUsage(
            prompt_tokens=self.prompt_tokens + other.prompt_tokens,
            completion_tokens=self.completion_tokens + other.completion_tokens,
            total_tokens=self.total_tokens + other.total_tokens,
            cached_prompt_tokens=self.cached_prompt_tokens + other.cached_prompt_tokens,
            reasoning_tokens=self.reasoning_tokens + other.reasoning_tokens,
            reported_cost_usd=combined_cost,
        )

    def __sub__(self, other: TokenUsage) -> TokenUsage:
        """Take *other*, a part of this usage, out of it."""
        reported = self.reported_cost_usd
        if reported is not None:
            reported = max(0.0, reported - (other.reported_cost_usd or 0.0))
        return TokenUsage(
            prompt_tokens=self.prompt_tokens - other.prompt_tokens,
            completion_tokens=self.completion_tokens - other.completion_tokens,
            total_tokens=self.total_tokens - other.total_tokens,
            cached_prompt_tokens=self.cached_prompt_tokens - other.cached_prompt_tokens,
            reasoning_tokens=self.reasoning_tokens - other.reasoning_tokens,
            reported_cost_usd=reported,
        )


@dataclass(frozen=True)
class ImageContent:
    """An inline image attached to a user message.

    Attributes:
        mime_type: IANA media type, for example ``image/png``.
        data: Base64-encoded image bytes, without a ``data:`` URL prefix.
    """

    mime_type: str
    data: str

    def data_url(self) -> str:
        """Return the image as a ``data:`` URL for providers that take URLs."""
        return f"data:{self.mime_type};base64,{self.data}"


@dataclass
class Message:
    """A single message in the conversation history.

    ``images`` is only meaningful on user messages; adapters for vision-capable
    models send them alongside ``content``.
    """

    role: Role
    content: str
    tool_call_id: str | None = None
    tool_calls: list[ToolCall] | None = None
    reasoning_blocks: list[dict[str, Any]] | None = None
    response_id: str | None = None
    images: list[ImageContent] | None = None
    note: str | None = None
    """Harness note, such as run usage, sent after a tool result and never part of it.

    Adapters that can send it as its own text block do; the rest append it to
    the tool result (:func:`tool_content_with_note`).
    """
    is_error: bool = False
    """True on a tool result whose tool call failed (a nonzero exit code).

    Adapters that support it flag the result as an error to the model, such as
    Anthropic's ``is_error`` on a ``tool_result`` block.
    """


def tool_content_with_note(msg: Message) -> str:
    """Return a tool result's content with its harness note appended, if any."""
    return f"{msg.content}\n\n{msg.note}" if msg.note else msg.content


@dataclass
class LLMResponse:
    """Response from an LLM completion or streaming chunk."""

    content: str | None
    tool_calls: list[ToolCall] = field(default_factory=list)
    usage: TokenUsage = field(default_factory=lambda: TokenUsage(0, 0, 0))
    model: str = ""
    finish_reason: str = ""  # "stop", "tool_calls", "length", "error"
    reported_model: str | None = None
    upstream_provider: str | None = None
    native_finish_reason: str | None = None
    response_id: str | None = None
    reasoning_blocks: list[dict[str, Any]] = field(default_factory=list)
    progress: str | None = None
    """A progress note the model wrote between tool calls, streamed for display.

    It is shown to the person and never added to the recorded reply; the
    reasoning block that carries it is kept in ``reasoning_blocks``.
    """
    context_tokens: int | None = None
    """Prompt size of the last request, when several requests produced this reply.

    ``usage`` then adds up all of them. None: ``usage.prompt_tokens`` is the size.
    """


@dataclass
class LLMConfig:
    """Configuration for a single LLM request."""

    model: str = "gemini-helium"
    temperature: float = 0.0
    max_tokens: int = 4096
    top_p: float = 1.0
    timeout_seconds: int = 120
    max_retries: int | None = None
    cache_key: str | None = None
    cache_breakpoint_index: int | None = None
    previous_response_id: str | None = None
    response_schema: dict[str, Any] | None = None
    reasoning_effort: str | None = None
    parallel_tool_calls: bool | None = None
    thinking_mode: str | None = None
    thinking_budget_tokens: int | None = None
    thinking_level: str | None = None
    allow_resume: Callable[[TokenUsage], bool] | None = None
    """Asked, with the usage so far, before each request that continues a cut-off reply.

    Each such request is billed. None: a cut-off reply is returned as it is.
    Adapters whose API cannot continue a reply ignore this.
    """


class LLMProvider(ABC):
    """Abstract base class for all LLM provider adapters."""

    def capabilities(self, model: str | None = None) -> ProviderCapabilities:
        """Return declared capabilities for this provider and optional *model*."""
        del model
        return ProviderCapabilities()

    async def close(self) -> None:  # noqa: B027 - stateless adapters need no cleanup
        """Release any resources held by the provider."""

    @abstractmethod
    async def complete(
        self,
        messages: list[Message],
        tools: list[ToolDefinition] | None = None,
        config: LLMConfig | None = None,
    ) -> LLMResponse:
        """Send a completion request and return the full response."""
        ...

    @abstractmethod
    async def stream(
        self,
        messages: list[Message],
        tools: list[ToolDefinition] | None = None,
        config: LLMConfig | None = None,
    ) -> AsyncIterator[LLMResponse]:
        """Stream partial responses as they arrive."""
        ...
        # Make this an async generator for type checkers
        yield  # type: ignore[misc]  # pragma: no cover
