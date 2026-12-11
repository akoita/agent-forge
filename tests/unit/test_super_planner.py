"""Tests for the LLM ticket planner, its fallback, journaling and replay (#298)."""

from __future__ import annotations

import json
from typing import TYPE_CHECKING, Any

import pytest

from agent_forge.config import ForgeConfig
from agent_forge.llm.base import LLMProvider, LLMResponse, TokenUsage
from agent_forge.orchestration import (
    LLMTicketPlanner,
    PlannerOutputError,
    RiskLevel,
    SuperAgentRouter,
    TicketKind,
    TicketLedger,
    TicketState,
    build_default_planner,
    parse_planner_output,
    replay_planner,
)
from agent_forge.orchestration.super_planner import PLANNER_RESPONSE_SCHEMA

if TYPE_CHECKING:
    from pathlib import Path


class _FakeLLM(LLMProvider):
    """Answers every completion with a fixed text, or raises."""

    def __init__(self, text: str = "", *, error: Exception | None = None) -> None:
        self.text = text
        self.error = error
        self.calls: list[Any] = []
        self.closed = False

    async def complete(self, messages, tools=None, config=None) -> LLMResponse:  # type: ignore[override]
        self.calls.append((messages, config))
        if self.error is not None:
            raise self.error
        return LLMResponse(
            content=self.text,
            usage=TokenUsage(prompt_tokens=1200, completion_tokens=300, total_tokens=1500),
            model=config.model if config else "",
        )

    async def stream(self, messages, tools=None, config=None):  # type: ignore[override]
        yield await self.complete(messages, tools, config)

    async def close(self) -> None:
        self.closed = True


_PLAN = {
    "tickets": [
        {
            "title": "Add input validation",
            "goal": "Validate the name field in src/app.py.",
            "kind": "implement",
            "depends_on": [],
            "scope_globs": ["src/app.py"],
            "risk": "low",
            "requires_external_action": False,
        },
        {
            "title": "Test the validation",
            "goal": "Add tests for the name validation in tests/test_app.py.",
            "kind": "test",
            "depends_on": [0],
            "scope_globs": ["tests/**"],
            "risk": "low",
        },
    ]
}


def _repo(tmp_path: Path) -> Path:
    (tmp_path / "src").mkdir(parents=True)
    (tmp_path / "src" / "app.py").write_text("x = 1\n", encoding="utf-8")
    (tmp_path / "tests").mkdir()
    return tmp_path


class TestParsePlannerOutput:
    def test_valid_plan_becomes_drafts(self) -> None:
        drafts = parse_planner_output(f"```json\n{json.dumps(_PLAN)}\n```", max_tickets=5)
        assert [d.kind for d in drafts] == [TicketKind.IMPLEMENT, TicketKind.TEST]
        assert drafts[1].depends_on_indices == [0]
        assert drafts[0].scope_globs == ["src/app.py"]
        assert drafts[0].risk_level == RiskLevel.LOW

    @pytest.mark.parametrize(
        ("text", "message"),
        [
            ("no json here", "no JSON object"),
            ('{"tickets": []}', "no tickets"),
            ('{"tickets": [{"title": "a", "goal": "b", "kind": "deploy"}]}', "ticket 0"),
            ('{"tickets": [{"title": "a", "goal": "b", "depends_on": [0]}]}', "earlier"),
            ('{"tickets": [{"title": "", "goal": "b"}]}', "ticket 0"),
            ('{"tickets": [{"title": "a", "goal": "b", "scope_globs": "src"}]}', "scope_globs"),
        ],
    )
    def test_invalid_plans_are_rejected(self, text: str, message: str) -> None:
        with pytest.raises(PlannerOutputError, match=message):
            parse_planner_output(text, max_tickets=5)

    def test_too_many_tickets_are_rejected(self) -> None:
        with pytest.raises(PlannerOutputError, match="over 1"):
            parse_planner_output(json.dumps(_PLAN), max_tickets=1)

    def test_model_cannot_clear_the_external_action_flag(self) -> None:
        plan = {
            "tickets": [
                {
                    "title": "Ship it",
                    "goal": "Run git push to the remote when tests pass.",
                    "risk": "low",
                    "requires_external_action": False,
                }
            ]
        }
        (draft,) = parse_planner_output(json.dumps(plan), max_tickets=3)
        assert draft.requires_external_action is True
        assert draft.risk_level == RiskLevel.HIGH

    def test_missing_scope_means_whole_repo(self) -> None:
        (draft,) = parse_planner_output('{"tickets": [{"title": "a", "goal": "b"}]}', max_tickets=2)
        assert draft.scope_globs == ["**"]


class TestLLMTicketPlannerRouting:
    async def test_router_uses_llm_plan_and_journals_it(self, tmp_path: Path) -> None:
        repo = _repo(tmp_path / "repo")
        fake = _FakeLLM(json.dumps(_PLAN))
        planner = LLMTicketPlanner(lambda: fake, "claude-haiku-5-5")
        ledger_dir = tmp_path / "ledger"
        router = SuperAgentRouter(
            repo_path=repo, ledger=TicketLedger(ledger_dir), planner_fn=planner
        )

        result = await router.route_input("Validate names and test it", source="cli")

        assert len(result.tickets) == 2
        assert result.tickets[1].depends_on == [result.tickets[0].ticket_id]
        assert fake.closed is True
        messages, config = fake.calls[0]
        assert config.model == "claude-haiku-5-5"
        assert config.response_schema == PLANNER_RESPONSE_SCHEMA
        assert "src/app.py" in messages[1].content
        record = result.project_input.metadata["planner"]
        assert record["planner"] == "llm"
        assert record["total_tokens"] == 1500
        assert record["response"] == json.dumps(_PLAN)
        assert record["request"][0]["role"] == "system"
        assert len(record["drafts"]) == 2
        assert all(t.metadata["planner_tokens"] == 750 for t in result.tickets)

        # The record survives recovery from the journal.
        recovered = TicketLedger.recover(ledger_dir)
        stored = recovered.get_input(result.project_input.input_id).metadata["planner"]
        assert stored["planner"] == "llm"

    async def test_invalid_answer_falls_back_to_heuristic(self, tmp_path: Path) -> None:
        repo = _repo(tmp_path / "repo")
        planner = LLMTicketPlanner(lambda: _FakeLLM("I think you should..."), "m")
        router = SuperAgentRouter(repo_path=repo, ledger=TicketLedger(), planner_fn=planner)

        result = await router.route_input("1. Fix src/app.py\n2. Add tests after 1", source="cli")

        record = result.project_input.metadata["planner"]
        assert record["planner"] == "heuristic"
        assert "no JSON object" in record["fallback_reason"]
        assert len(result.tickets) == 2

    async def test_provider_error_falls_back_to_heuristic(self, tmp_path: Path) -> None:
        repo = _repo(tmp_path / "repo")
        fake = _FakeLLM(error=RuntimeError("network down"))
        planner = LLMTicketPlanner(lambda: fake, "m")
        router = SuperAgentRouter(repo_path=repo, ledger=TicketLedger(), planner_fn=planner)

        result = await router.route_input("Fix src/app.py", source="cli")

        record = result.project_input.metadata["planner"]
        assert record["planner"] == "heuristic"
        assert "network down" in record["fallback_reason"]
        assert fake.closed is True
        assert len(result.tickets) == 1

    async def test_heuristic_router_journals_its_drafts(self, tmp_path: Path) -> None:
        router = SuperAgentRouter(repo_path=_repo(tmp_path), ledger=TicketLedger())
        result = await router.route_input("Fix src/app.py", source="cli")
        record = result.project_input.metadata["planner"]
        assert record["planner"] == "heuristic"
        assert len(record["drafts"]) == 1

    async def test_replay_rebuilds_the_same_graph_without_a_model(self, tmp_path: Path) -> None:
        repo = _repo(tmp_path / "repo")
        ledger = TicketLedger(tmp_path / "ledger")
        planner = LLMTicketPlanner(lambda: _FakeLLM(json.dumps(_PLAN)), "m")
        first = await SuperAgentRouter(
            repo_path=repo, ledger=ledger, planner_fn=planner
        ).route_input("Validate names and test it")

        replay = replay_planner(ledger, first.project_input.input_id)
        second = await SuperAgentRouter(
            repo_path=repo, ledger=TicketLedger(), planner_fn=replay
        ).route_input("Validate names and test it")

        def shape(tickets: Any) -> list[tuple[str, str, list[str], int]]:
            return [(t.title, t.kind.value, t.scope_globs, len(t.depends_on)) for t in tickets]

        assert shape(second.tickets) == shape(first.tickets)

    def test_replay_without_record_raises(self, tmp_path: Path) -> None:
        with pytest.raises(KeyError):
            replay_planner(TicketLedger(), "inp-missing")

    async def test_planner_tokens_count_against_the_run_budget(self, tmp_path: Path) -> None:
        from agent_forge.orchestration import AdmissionPolicy

        repo = _repo(tmp_path / "repo")
        planner = LLMTicketPlanner(
            lambda: _FakeLLM(json.dumps({"tickets": [_PLAN["tickets"][0]]})),
            "m",
            default_max_tokens=99_000,
        )
        router = SuperAgentRouter(
            repo_path=repo,
            ledger=TicketLedger(),
            planner_fn=planner,
            admission=AdmissionPolicy(mode="auto", max_total_tokens=100_000),
        )
        result = await router.route_input("Validate names")
        # 99,000 for the ticket plus 1,500 already spent on planning is over 100,000.
        assert result.tickets[0].state == TicketState.BLOCKED_ON_HUMAN


class TestBuildDefaultPlanner:
    def test_auto_without_key_uses_heuristic(self) -> None:
        assert build_default_planner(ForgeConfig()) is None

    def test_heuristic_mode_never_builds_a_planner(self, monkeypatch: pytest.MonkeyPatch) -> None:
        monkeypatch.setenv("GEMINI_API_KEY", "test-key")
        cfg = ForgeConfig.model_validate({"super_agent": {"planner": "heuristic"}})
        assert build_default_planner(cfg) is None

    def test_auto_with_key_builds_llm_planner(self, monkeypatch: pytest.MonkeyPatch) -> None:
        monkeypatch.setenv("ANTHROPIC_API_KEY", "test-key")
        cfg = ForgeConfig.model_validate(
            {
                "agent": {"default_provider": "anthropic", "default_model": "claude-sonnet-5-5"},
                "super_agent": {"planner_model": "claude-haiku-5-5"},
            }
        )
        planner = build_default_planner(cfg)
        assert isinstance(planner, LLMTicketPlanner)
        assert planner.model == "claude-haiku-5-5"

    def test_llm_mode_without_key_raises(self) -> None:
        cfg = ForgeConfig.model_validate({"super_agent": {"planner": "llm"}})
        with pytest.raises(RuntimeError, match="No API key"):
            build_default_planner(cfg)


def test_planner_schema_matches_the_parser() -> None:
    """Every ticket kind and risk the schema allows parses into a draft."""
    item = PLANNER_RESPONSE_SCHEMA["properties"]["tickets"]["items"]
    assert set(item["required"]) == set(item["properties"])
    assert item["additionalProperties"] is False
    tickets = [
        {
            "title": f"t{i}",
            "goal": "Do it.",
            "kind": kind,
            "depends_on": [],
            "scope_globs": ["**"],
            "check_command": "",
            "risk": risk,
            "requires_external_action": False,
        }
        for i, (kind, risk) in enumerate(
            zip(
                item["properties"]["kind"]["enum"],
                item["properties"]["risk"]["enum"] * 2,
                strict=False,
            )
        )
    ]
    drafts = parse_planner_output(json.dumps({"tickets": tickets}), max_tickets=len(tickets))
    assert [d.kind.value for d in drafts] == item["properties"]["kind"]["enum"]
    assert all(d.metadata == {} for d in drafts)
