"""Harness variants for the tool-set and verify-rule evals (#507, #508)."""

from __future__ import annotations

from agent_forge.agent.guidelines import AGENT_GUIDELINES, format_guidelines
from agent_forge.agent.prompts import build_system_prompt
from agent_forge.config import ModelProfileSettings
from agent_forge.eval.benchmark import (
    DEFAULT_VARIANT,
    BenchmarkReport,
    ProfileBenchmarkSummary,
    TaskAttemptResult,
    reasoning_settings,
)
from agent_forge.eval.harness_ablation import VARIANTS, render_markdown, summarize, wilson_interval
from agent_forge.tools import create_default_registry


def _prompt(**kwargs: object) -> str:
    tools = create_default_registry(load_plugins=False, overlapping_tools=True)
    for name in kwargs.pop("drop", ()):  # type: ignore[attr-defined]
        tools.unregister(name)
    return build_system_prompt("Fix it", tools.list_definitions(), **kwargs)  # type: ignore[arg-type]


def test_verify_rule_can_be_left_out_but_check_status_guidance_stays() -> None:
    with_rule = _prompt()
    without = _prompt(verify_rule=False)
    assert "After making changes, verify they work" in with_rule
    assert "After making changes, verify they work" not in without
    assert "Run each check so its own exit status" in without
    assert "7. Stay within the" in without


def test_leaving_out_the_guidelines_changes_nothing_else() -> None:
    assert VARIANTS["no_guidelines"].guidelines is False
    assert VARIANTS["no_guidelines"].verify_rule is True
    assert _prompt(guidelines=False) == _prompt().replace(format_guidelines() + "\n\n", "")
    assert AGENT_GUIDELINES not in _prompt(guidelines=False)


def test_rules_do_not_name_a_dropped_tool() -> None:
    assert "apply_patch" in _prompt()
    assert "Prefer apply_patch" not in _prompt(drop=["apply_patch"])


def test_registry_unregister_removes_a_tool() -> None:
    tools = create_default_registry(load_plugins=False, overlapping_tools=True)
    tools.unregister("search_codebase")
    tools.unregister("not-a-tool")
    assert not tools.has("search_codebase")


def test_variants_change_one_thing_each() -> None:
    assert VARIANTS["default"].drop_tools == frozenset()
    assert VARIANTS["default"].verify_rule is True
    assert VARIANTS["trimmed_tools"].verify_rule is True
    assert VARIANTS["no_verify_rule"].drop_tools == frozenset()
    for level in ("low", "medium", "high", "xhigh"):
        effort = VARIANTS[f"effort_{level}"]
        assert effort.reasoning_effort == level
        assert effort.drop_tools == frozenset()
        assert effort.verify_rule is True


def test_effort_variant_overrides_only_the_effort() -> None:
    profile = ModelProfileSettings(
        provider="anthropic", model="claude-sonnet-5-6", reasoning_effort="high"
    )
    assert reasoning_settings(profile, DEFAULT_VARIANT)["reasoning_effort"] == "high"
    settings = reasoning_settings(profile, VARIANTS["effort_medium"])
    assert settings["reasoning_effort"] == "medium"
    assert settings["thinking_mode"] is None


def _result(task: str, verified: bool, cost: float) -> TaskAttemptResult:
    return TaskAttemptResult(
        task_id=task,
        attempt=1,
        status="passed" if verified else "failed",
        verified=verified,
        latency_seconds=10.0,
        iterations=4,
        prompt_tokens=900,
        completion_tokens=100,
        total_tokens=1000,
        estimated_cost_usd=cost,
        tool_calls=5,
        tool_errors=0,
    )


def test_summarize_and_render() -> None:
    profile = ProfileBenchmarkSummary(
        profile="ablation",
        provider="anthropic",
        requested_model="m",
        reported_models=[],
        status="completed",
        temperature=0.0,
        max_iterations=15,
        max_tokens_per_run=1,
        attempts=2,
        verified_fixes=1,
        verified_rate=0.5,
        mean_latency_seconds=10,
        median_latency_seconds=10,
        total_tokens=2000,
        total_cost_usd=0.003,
        tool_error_rate=0,
        results=[_result("a", True, 0.001), _result("b", False, 0.002)],
    )
    report = BenchmarkReport(
        generated_at="t",
        harness_revision="r",
        sandbox_backend="docker",
        tasks=["a", "b"],
        profiles=[profile],
    )
    row = summarize("default", report)
    assert row["verified"] == 1
    assert row["failed_tasks"] == ["b"]
    assert row["total_cost_usd"] == 0.003
    meta = {
        "model": "m",
        "tasks": 2,
        "attempts": 1,
        "max_iterations": 15,
        "max_usd": 2.0,
        "spent_usd": 0.003,
    }
    assert "| `default` | 2 | 1 (50%) |" in render_markdown([row], meta)


def test_wilson_interval_bounds() -> None:
    low, high = wilson_interval(12, 12)
    assert 0.7 < low < 0.8
    assert high == 1.0
    assert wilson_interval(0, 0) == (0.0, 0.0)
