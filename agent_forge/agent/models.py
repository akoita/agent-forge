"""Agent data models — AgentRun, RunState, ToolInvocation, and related classes."""

from __future__ import annotations

import uuid
from dataclasses import dataclass, field
from datetime import UTC, datetime
from enum import Enum
from typing import TYPE_CHECKING, Any

from agent_forge.agent.refusals import Refusals
from agent_forge.token_budget import (
    DEFAULT_RUN_STEPS,
    DEFAULT_RUN_TOKENS,
    DEFAULT_STEP_OUTPUT_TOKENS,
)

if TYPE_CHECKING:
    from agent_forge.agent.contracts import ContractEvaluation
    from agent_forge.agent.verification import VerificationResult
    from agent_forge.llm.base import ImageContent, Message, TokenUsage
    from agent_forge.observability.cost import CostTracker
    from agent_forge.tools.base import ToolResult


class RunState(Enum):
    """Lifecycle state of an agent run."""

    PENDING = "pending"
    RUNNING = "running"
    PAUSED = "paused"
    COMPLETED = "completed"
    FAILED = "failed"
    VERIFICATION_FAILED = "verification_failed"
    CANCELLED = "cancelled"
    TIMEOUT = "timeout"


@dataclass
class AgentConfig:
    """Configuration for a single agent run."""

    max_iterations: int = DEFAULT_RUN_STEPS
    max_tokens_per_run: int = DEFAULT_RUN_TOKENS
    max_output_tokens: int = DEFAULT_STEP_OUTPUT_TOKENS
    """Output cap for one model call, thinking included (``LLMConfig.max_tokens``)."""
    usage_notes: bool = True
    resume_cut_off_replies: bool = True
    """Continue a reply cut off at the output cap where it stopped (Claude), not from the start."""
    refusal_fallback: str = ""
    """Same-provider model to retry once on after a refusal; empty fails the run."""
    """Follow each step's tool results with the run's usage (#503); off in interactive sessions."""
    model: str = "gemini-helium"
    provider: str = "gemini"  # "gemini" | "openai" | "anthropic"
    temperature: float = 0.0
    system_prompt: str | None = None  # Override default system prompt
    profile_id: str | None = None  # Active agent profile for this run
    approval_mode: str = "auto"  # "auto" | "prompt" | "deny"
    execution_mode: str = "tool_calling"  # "tool_calling" | "code_mode"
    post_edit_diagnostics: bool = False
    max_cost_usd: float | None = None
    max_duration_seconds: float | None = None
    budget_action: str = "timeout"  # "timeout" | "pause"
    context_enabled: bool = True
    pricing_overrides: dict[str, dict[str, float]] = field(default_factory=dict)
    reasoning_effort: str | None = None
    thinking_mode: str | None = None
    thinking_budget_tokens: int | None = None
    thinking_level: str | None = None
    base_url: str | None = None  # OpenAI-compatible endpoint, kept so resume reuses it
    hooks: list[dict[str, Any]] = field(default_factory=list)
    """Lifecycle hook specs (``agent_forge.agent.hooks``), kept so resume reuses them."""
    otel_enabled: bool = False
    """Export the run's OpenTelemetry GenAI spans when it ends (#288)."""
    otel_capture_content: bool = False
    """Add model output and tool payloads to exported spans."""
    protected_paths: list[str] = field(default_factory=list)
    """Files the run may not change because its check relies on them (#827)."""
    allow_check_changes: bool = False
    """Let the run change its protected files; the report lists them either way."""
    compare_original_tests: bool = False
    """Check a passing change again with the original versions of the tests it edits (#828)."""
    test_paths: list[str] = field(default_factory=list)
    """Paths that hold tests, besides the usual names."""
    frozen_spec: dict[str, Any] | None = None
    """The approved spec that checks the run (``FrozenSpec.to_record``), kept for resume (#836)."""
    web_tools: bool = False
    """Offer ``web_fetch``/``web_search``: set when the profile lists ``web`` (#291)."""
    context_reset_tokens: int = 0
    """Reset the context from a handoff file past this many tokens; 0 never resets (#300)."""
    done_condition_file: str = ""
    """File fixed before the run that the completion contract checks (#300)."""
    judge_enabled: bool = False
    """Have a separate read-only judge review the change before completion (#300)."""
    judge_model: str = ""
    """Model for the judge; empty uses the run's model."""
    judge_max_iterations: int = 8
    guarded_paths: list[str] = field(default_factory=list)
    """The user's own additions to the paths where a new file needs an answer."""


@dataclass
class ToolInvocation:
    """Record of a single tool execution during an agent run."""

    tool_name: str
    arguments: dict[str, object]
    result: ToolResult
    iteration: int
    timestamp: datetime
    duration_ms: int


@dataclass
class AgentRun:
    """Full state of an agent run, including conversation history and metrics."""

    task: str
    repo_path: str
    config: AgentConfig
    id: str = field(default_factory=lambda: str(uuid.uuid4()))
    state: RunState = RunState.PENDING
    messages: list[Message] = field(default_factory=list)
    iterations: int = 0
    total_tokens: TokenUsage = field(
        default_factory=lambda: _zero_usage(),
    )
    tool_invocations: list[ToolInvocation] = field(default_factory=list)
    created_at: datetime = field(
        default_factory=lambda: datetime.now(UTC),
    )
    completed_at: datetime | None = None
    error: str | None = None
    verification: VerificationResult | None = None
    contract_evaluation: ContractEvaluation | None = None
    context_stats: dict[str, Any] = field(default_factory=dict)
    task_images: list[ImageContent] = field(default_factory=list)
    #: Actions refused in this run; not a constructor argument.
    refusals: Refusals = field(default_factory=Refusals, init=False)
    #: The run holds text from outside the project; not a constructor argument.
    outside_text: bool = field(default=False, init=False)
    #: Spent before the run last paused for an approval; not a constructor argument.
    earlier_cost_usd: float = field(default=0.0, init=False)
    #: What this run's model calls cost; set by the model loop.
    cost_tracker: CostTracker | None = field(default=None, init=False, repr=False)
    #: Runs of other agents started by this run's tools, as ``(tool name, RunResult)``.
    #: ``total_tokens`` includes their tokens.
    delegated: list[tuple[str, Any]] = field(default_factory=list, init=False, repr=False)
    delegated_tokens: TokenUsage = field(default_factory=lambda: _zero_usage(), init=False)
    delegated_cost_usd: float = field(default=0.0, init=False)

    @property
    def cost_usd(self) -> float:
        """Estimated cost so far, with the runs this one delegated."""
        own = self.cost_tracker.own_cost() if self.cost_tracker is not None else 0.0
        return own + self.delegated_cost_usd


def _zero_usage() -> TokenUsage:
    """Create a zero TokenUsage without a top-level import."""
    from agent_forge.llm.base import TokenUsage

    return TokenUsage(0, 0, 0)
