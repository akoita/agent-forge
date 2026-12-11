"""Tests for RFC-006 decision policies: decision model, LLM, and fallback."""

from __future__ import annotations

import asyncio
import json
from typing import TYPE_CHECKING, Any

import httpx
import respx

from agent_forge.llm.base import LLMConfig, LLMProvider, LLMResponse, Message, TokenUsage
from agent_forge.orchestration.decisions import (
    ChoiceQuestion,
    Decision,
    DecisionModelPolicy,
    DecisionPolicy,
    FallbackDecisionPolicy,
    LLMDecisionPolicy,
    unanswered,
)

if TYPE_CHECKING:
    from collections.abc import AsyncIterator

    from agent_forge.llm.base import ToolDefinition

_URL = "https://openrouter.test/api/alpha/decisions"
_QUESTION = ChoiceQuestion(
    name="better_change",
    instructions="Which change is better?",
    options={"A": "Attempt A is better.", "B": "Attempt B is better."},
)


def _policy(client: httpx.AsyncClient) -> DecisionModelPolicy:
    return DecisionModelPolicy(
        api_key="test-key",
        model="typesafe/jev-1.14",
        base_url="https://openrouter.test/api/v1",
        client=client,
    )


@respx.mock
def test_decision_model_sends_a_choice_question_and_reads_probabilities() -> None:
    route = respx.post(_URL).mock(
        return_value=httpx.Response(
            200,
            json={
                "answers": {
                    "better_change": {
                        "type": "choice",
                        "choice": "B",
                        "confidence": 0.75,
                        "probabilities": {"A": 0.2, "B": 0.8},
                    }
                },
                "model": "typesafe/jev-1.14-20261101",
                "usage": {"cost": 0.00002, "input_tokens": 400, "output_tokens": 60},
            },
        )
    )

    async def scenario() -> Decision:
        async with httpx.AsyncClient() as client:
            return await _policy(client).decide(_QUESTION, {"goal": "G"})

    decision = asyncio.run(scenario())
    assert decision.answer == "B"
    assert decision.probabilities == {"A": 0.2, "B": 0.8}
    assert decision.confidence == 0.8
    assert decision.policy == "decision_model"
    assert decision.model == "typesafe/jev-1.14-20261101"
    assert decision.cost_usd == 0.00002
    sent = json.loads(route.calls.last.request.content)
    assert sent["model"] == "typesafe/jev-1.14"
    assert sent["state"] == {"goal": "G"}
    assert sent["questions"]["better_change"] == {
        "type": "choice",
        "instructions": "Which change is better?",
        "criteria": {"A": "Attempt A is better.", "B": "Attempt B is better."},
    }
    assert route.calls.last.request.headers["Authorization"] == "Bearer test-key"


@respx.mock
def test_decision_model_refusal_and_http_errors_are_unanswered() -> None:
    route = respx.post(_URL)

    async def ask() -> Decision:
        async with httpx.AsyncClient() as client:
            return await _policy(client).decide(_QUESTION, "state")

    route.mock(
        return_value=httpx.Response(200, json={"answers": {"better_change": {"type": "refusal"}}})
    )
    refused = asyncio.run(ask())
    assert refused.answer is None
    assert "refusal" in refused.error

    route.mock(return_value=httpx.Response(429, json={"error": "slow down"}))
    limited = asyncio.run(ask())
    assert limited.answer is None
    assert "429" in limited.error

    route.mock(
        return_value=httpx.Response(
            200, json={"answers": {"better_change": {"type": "choice", "choice": "C"}}}
        )
    )
    unknown = asyncio.run(ask())
    assert unknown.answer is None
    assert "unknown option" in unknown.error


class _FakeLLM(LLMProvider):
    def __init__(self, reply: str | Exception) -> None:
        self.reply = reply
        self.calls: list[list[Message]] = []
        self.configs: list[LLMConfig | None] = []
        self.closed = False

    async def complete(
        self,
        messages: list[Message],
        tools: list[ToolDefinition] | None = None,
        config: LLMConfig | None = None,
    ) -> LLMResponse:
        self.calls.append(messages)
        self.configs.append(config)
        if isinstance(self.reply, Exception):
            raise self.reply
        return LLMResponse(
            content=self.reply,
            usage=TokenUsage(prompt_tokens=1_000_000, completion_tokens=0, total_tokens=1_000_000),
            model=config.model if config else "",
        )

    async def stream(  # pragma: no cover - not used
        self,
        messages: list[Message],
        tools: list[ToolDefinition] | None = None,
        config: LLMConfig | None = None,
    ) -> AsyncIterator[LLMResponse]:
        yield await self.complete(messages, tools, config)

    async def close(self) -> None:
        self.closed = True


def test_llm_policy_reads_a_json_answer_and_splits_the_rest() -> None:
    llm = _FakeLLM('Sure. {"choice": "A", "confidence": 0.7, "reason": "Smaller and tested."}')
    policy = LLMDecisionPolicy(lambda: llm, "claude-haiku-5-5")

    async def scenario() -> Decision:
        decision = await policy.decide(_QUESTION, {"goal": "G"})
        await policy.aclose()
        return decision

    decision = asyncio.run(scenario())
    assert decision.answer == "A"
    assert decision.probabilities["A"] == 0.7
    assert round(decision.probabilities["B"], 6) == 0.3
    assert decision.reason == "Smaller and tested."
    assert decision.policy == "llm"
    assert llm.closed
    prompt = llm.calls[0][1].content
    assert "- A: Attempt A is better." in prompt
    assert '"goal": "G"' in prompt
    schema = llm.configs[0].response_schema
    assert schema["properties"]["choice"]["enum"] == ["A", "B"]
    assert schema["additionalProperties"] is False


def test_llm_policy_bad_answers_are_unanswered() -> None:
    for reply in ("no json here", '{"choice": "maybe"}', RuntimeError("boom")):
        policy = LLMDecisionPolicy(lambda reply=reply: _FakeLLM(reply), "m")
        decision = asyncio.run(policy.decide(_QUESTION, "s"))
        assert decision.answer is None
        assert decision.error


class _Fixed(DecisionPolicy):
    def __init__(self, name: str, decision: Decision) -> None:
        self.name = name
        self.decision = decision
        self.calls = 0

    async def decide(self, question: ChoiceQuestion, state: dict[str, Any] | str) -> Decision:
        self.calls += 1
        return Decision(**{**self.decision.__dict__, "policy": self.name})


def _answer(choice: str, p: float) -> Decision:
    other = "B" if choice == "A" else "A"
    return Decision(answer=choice, probabilities={choice: p, other: 1 - p}, confidence=p)


def test_fallback_uses_the_primary_when_it_is_confident() -> None:
    primary = _Fixed("decision_model", _answer("A", 0.9))
    fallback = _Fixed("llm", _answer("B", 0.9))
    policy = FallbackDecisionPolicy(primary, fallback, min_confidence=0.6)
    decision = asyncio.run(policy.decide(_QUESTION, "s"))
    assert (decision.answer, decision.policy, fallback.calls) == ("A", "decision_model", 0)
    assert policy.name == "decision_model+llm"


def test_fallback_asks_the_llm_on_failure_or_low_confidence() -> None:
    failed = FallbackDecisionPolicy(
        _Fixed("decision_model", unanswered("HTTP 503")), _Fixed("llm", _answer("B", 0.8))
    )
    decision = asyncio.run(failed.decide(_QUESTION, "s"))
    assert (decision.answer, decision.policy) == ("B", "llm")
    assert decision.error == "HTTP 503"

    unsure = FallbackDecisionPolicy(
        _Fixed("decision_model", _answer("A", 0.55)),
        _Fixed("llm", _answer("B", 0.8)),
        min_confidence=0.6,
    )
    decision = asyncio.run(unsure.decide(_QUESTION, "s"))
    assert (decision.answer, decision.policy) == ("B", "llm")
    assert "below 0.60" in decision.error


def test_fallback_keeps_a_low_confidence_answer_when_the_llm_fails() -> None:
    policy = FallbackDecisionPolicy(
        _Fixed("decision_model", _answer("A", 0.55)),
        _Fixed("llm", unanswered("no key")),
        min_confidence=0.6,
    )
    decision = asyncio.run(policy.decide(_QUESTION, "s"))
    assert (decision.answer, decision.policy) == ("A", "decision_model")
