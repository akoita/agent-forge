"""Default token budgets are sized from the step limit (docs/eval/token-budget-2026-12.md)."""

from __future__ import annotations

from agent_forge.agent.models import AgentConfig
from agent_forge.agent.subagent import SubagentLimits
from agent_forge.config import ForgeConfig
from agent_forge.token_budget import TOKENS_PER_STEP, tokens_for_steps


def test_measured_long_runs_fit_the_default_budget() -> None:
    # Measured on Haiku 5.5: 18 steps used 487,055 tokens, 10 steps used 244,906.
    config = AgentConfig()
    assert config.max_tokens_per_run >= 487_055
    assert config.max_tokens_per_run == tokens_for_steps(config.max_iterations)


def test_every_default_budget_allows_the_same_tokens_per_step() -> None:
    cfg = ForgeConfig()
    assert cfg.agent.max_tokens_per_run == cfg.agent.max_iterations * TOKENS_PER_STEP
    assert cfg.subagents.max_tokens == cfg.subagents.max_iterations * TOKENS_PER_STEP
    sa = cfg.super_agent
    assert sa.default_ticket_max_tokens == sa.default_ticket_max_iterations * TOKENS_PER_STEP
    assert sa.thread_max_tokens == sa.thread_max_iterations * TOKENS_PER_STEP
    assert sa.max_total_tokens >= sa.max_tickets_per_input * sa.default_ticket_max_tokens
    limits = SubagentLimits()
    assert limits.max_tokens == limits.max_iterations * TOKENS_PER_STEP


def test_project_file_matches_code_defaults() -> None:
    import tomllib
    from pathlib import Path

    data = tomllib.loads((Path(__file__).parents[2] / "agent-forge.toml").read_text())
    cfg = ForgeConfig()
    assert data["agent"]["max_tokens_per_run"] == cfg.agent.max_tokens_per_run
    assert data["subagents"]["max_tokens"] == cfg.subagents.max_tokens
    assert data["super_agent"]["thread_max_tokens"] == cfg.super_agent.thread_max_tokens
    assert data["super_agent"]["default_ticket_max_tokens"] == (
        cfg.super_agent.default_ticket_max_tokens
    )
    assert data["super_agent"]["max_total_tokens"] == cfg.super_agent.max_total_tokens
