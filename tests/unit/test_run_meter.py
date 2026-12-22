"""The live run meter: totals match the run journal, and reach ACP clients."""

from __future__ import annotations

from datetime import UTC, datetime
from typing import TYPE_CHECKING, Any
from unittest.mock import AsyncMock, MagicMock

import pytest

from agent_forge.acp.protocol import USAGE_NOTIFICATION, build_usage_notification
from agent_forge.agent.core import react_loop
from agent_forge.agent.journal import RunJournal
from agent_forge.agent.models import AgentConfig, AgentRun
from agent_forge.llm.base import LLMResponse, TokenUsage, ToolCall, ToolDefinition
from agent_forge.orchestration.event_stream import StreamEvent
from agent_forge.orchestration.events import Event, EventBus, EventType
from agent_forge.tools.base import ToolResult

if TYPE_CHECKING:
    from pathlib import Path


def _tools() -> MagicMock:
    registry = MagicMock()
    registry.list_definitions.return_value = [
        ToolDefinition(name="read_file", description="Read", parameters={"type": "object"}),
    ]
    tool = AsyncMock()
    tool.execute.return_value = ToolResult(output="content", exit_code=0)
    registry.get.return_value = tool
    return registry


@pytest.mark.asyncio
async def test_meter_values_match_the_run_journal(tmp_path: Path) -> None:
    run = AgentRun(
        task="Fix it",
        repo_path=str(tmp_path),
        config=AgentConfig(max_iterations=5, max_tokens_per_run=10_000, max_cost_usd=2.0),
    )
    llm = AsyncMock()
    llm.complete.side_effect = [
        LLMResponse(
            content="Reading.",
            tool_calls=[ToolCall(id="c1", name="read_file", arguments={"path": "a.py"})],
            usage=TokenUsage(1200, 80, 1280),
            finish_reason="tool_calls",
            model="claude-haiku-5-5",
        ),
        LLMResponse(
            content="Done.",
            tool_calls=[],
            usage=TokenUsage(1500, 40, 1540, cached_prompt_tokens=1000),
            finish_reason="stop",
            model="claude-haiku-5-5",
        ),
    ]
    bus = EventBus()
    meters: list[dict[str, Any]] = []

    async def _on(event: Event) -> None:
        meters.append(event.data["run"])

    await bus.subscribe(EventType.TOKEN_USAGE, _on)
    journal = RunJournal(run.id, base_dir=tmp_path / "runs")

    await react_loop(run, llm, _tools(), AsyncMock(), event_bus=bus, journal=journal)

    assert len(meters) == 2
    usage = [e.data["usage"] for e in journal.load() if e.kind == "llm_response"]
    last = meters[-1]
    assert last["prompt_tokens"] == sum(u["prompt_tokens"] for u in usage) == 2700
    assert last["completion_tokens"] == sum(u["completion_tokens"] for u in usage) == 120
    assert last["total_tokens"] == sum(u["total_tokens"] for u in usage) == 2820
    # 1,000 cached prompt tokens count as 100 against the budget.
    assert last["budget_tokens"] == 2820 - 1000 + 100
    assert last["llm_calls"] == len(usage) == 2
    # The context fill is the latest prompt, not the running total.
    assert last["context_tokens"] == 1500
    assert last["max_tokens"] == 10_000
    assert last["max_cost_usd"] == 2.0
    assert last["model"] == "claude-haiku-5-5"
    assert last["cost_usd"] >= meters[0]["cost_usd"] >= 0
    assert last["elapsed_seconds"] >= meters[0]["elapsed_seconds"] >= 0


def _stream(etype: str, data: dict[str, Any]) -> StreamEvent:
    return StreamEvent(
        seq=1, type=etype, run_id="r-1", timestamp=datetime.now(UTC).isoformat(), data=data
    )


def test_usage_notification_carries_the_meter() -> None:
    meter = {"total_tokens": 10, "cost_usd": 0.01}
    params = build_usage_notification(_stream("token.usage", {"run": meter}), "sess")
    assert USAGE_NOTIFICATION.startswith("_")
    assert params == {"sessionId": "sess", "runId": "r-1", "usage": meter, "cheaperModels": []}
    assert build_usage_notification(_stream("token.usage", {}), "sess") is None
    assert build_usage_notification(_stream("tool.called", {"run": meter}), "sess") is None


def test_cheaper_models_are_priced_below_the_current_one() -> None:
    from agent_forge.acp.protocol import cheaper_model_options
    from agent_forge.config import ForgeConfig, ModelProfileSettings

    config = ForgeConfig()
    config.model_profiles = {
        "fast": ModelProfileSettings(provider="anthropic", model="claude-haiku-5-5"),
        "deep": ModelProfileSettings(provider="anthropic", model="claude-opus-5-5"),
        "local": ModelProfileSettings(provider="openai", model="my-unpriced-model"),
    }
    cheaper = cheaper_model_options("claude-sonnet-5-5", "anthropic", config)
    # Haiku only: Gemini is cheaper too, but a model switch keeps the provider.
    assert [option["value"] for option in cheaper] == ["claude-haiku-5-5"]
    assert cheaper_model_options("claude-haiku-5-5", "anthropic", config) == []
    assert cheaper_model_options("my-unpriced-model", "openai", config) == []


def test_anthropic_prompt_tokens_count_cached_tokens() -> None:
    """Anthropic's input_tokens leaves out the cache; the meter and cost must not."""
    from agent_forge.llm.anthropic import _token_usage
    from agent_forge.observability.cost import _estimate_cost

    usage = _token_usage(input_tokens=119, output_tokens=50, cache_read=9_000, cache_write=1_000)
    assert usage.prompt_tokens == 10_119
    assert usage.cached_prompt_tokens == 9_000
    assert usage.total_tokens == 10_169
    # Sonnet 5.5: 1,119 uncached at $2/M, 9,000 cache reads at $0.10/M, 50 out at $10/M.
    expected = 1_119 * 2e-6 + 9_000 * 1e-7 + 50 * 1e-5
    assert _estimate_cost(usage, "claude-sonnet-5-5") == pytest.approx(expected)
