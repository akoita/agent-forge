"""Typed decisions with probabilities, answered by a decision model or an LLM.

RFC-006 routes small typed choices (which option wins, which thread gets an
instruction) through one interface, :class:`DecisionPolicy`. A policy reads a
question and some state and returns a :class:`Decision`: the answer, a
probability for every option, and which policy answered.

Three policies ship:

- :class:`DecisionModelPolicy` calls a decision model through OpenRouter's
  decisions endpoint. It returns calibrated probabilities and generates no text.
- :class:`LLMDecisionPolicy` asks a chat model the same question for a JSON answer.
- :class:`FallbackDecisionPolicy` tries one policy and falls back to another when
  the first fails, refuses, or is not confident enough.
"""

from __future__ import annotations

import json
import re
import time
from abc import ABC, abstractmethod
from dataclasses import dataclass, field
from typing import TYPE_CHECKING, Any
from urllib.parse import urlsplit

import httpx

from agent_forge.llm.base import LLMConfig, Message, Role
from agent_forge.observability.cost import lookup_model_pricing

if TYPE_CHECKING:
    from collections.abc import Callable

    from agent_forge.llm.base import LLMProvider

_DECISIONS_PATH = "/api/alpha/decisions"
_JSON_OBJECT = re.compile(r"\{.*\}", re.DOTALL)


@dataclass(frozen=True)
class ChoiceQuestion:
    """A question whose answer is one of a fixed set of options.

    Attributes:
        name: Short key for the question, used in logs and API calls.
        instructions: What to decide, in plain words.
        options: Option label mapped to what that option means.
    """

    name: str
    instructions: str
    options: dict[str, str]


@dataclass
class Decision:
    """One answer to a :class:`ChoiceQuestion`.

    Attributes:
        answer: The chosen option label, or ``None`` when no policy answered.
        probabilities: Probability per option label; empty when unanswered.
        confidence: Probability of the chosen option, 0 when unanswered.
        policy: Which policy answered: ``decision_model``, ``llm``, or ``none``.
        model: The model that answered.
        reason: A short reason, when the policy gives one (LLMs do).
        cost_usd: What the call cost, when known.
        latency_ms: How long the call took.
        error: Why a policy did not answer; kept when a fallback answered instead.
    """

    answer: str | None
    probabilities: dict[str, float] = field(default_factory=dict)
    confidence: float = 0.0
    policy: str = "none"
    model: str = ""
    reason: str = ""
    cost_usd: float = 0.0
    latency_ms: int = 0
    error: str = ""

    @property
    def answered(self) -> bool:
        """Whether the decision names one of the options."""
        return self.answer is not None

    def to_json(self) -> dict[str, Any]:
        """Return the decision as a JSON-ready dict for logs."""
        return {
            "answer": self.answer,
            "probabilities": {k: round(v, 4) for k, v in self.probabilities.items()},
            "confidence": round(self.confidence, 4),
            "policy": self.policy,
            "model": self.model,
            "reason": self.reason,
            "cost_usd": round(self.cost_usd, 6),
            "latency_ms": self.latency_ms,
            "error": self.error,
        }


def unanswered(error: str, *, policy: str = "none", model: str = "") -> Decision:
    """Return a :class:`Decision` that names no option, with *error* as the reason."""
    return Decision(answer=None, policy=policy, model=model, error=error)


def _normalize(probabilities: dict[str, float], labels: list[str]) -> dict[str, float]:
    """Keep known labels, clamp to [0, 1], and make the values sum to 1."""
    kept = {label: max(0.0, min(1.0, float(probabilities.get(label, 0.0)))) for label in labels}
    total = sum(kept.values())
    if total <= 0:
        return {}
    return {label: value / total for label, value in kept.items()}


def _state_text(state: dict[str, Any] | str) -> str:
    return state if isinstance(state, str) else json.dumps(state, indent=2, ensure_ascii=False)


class DecisionPolicy(ABC):
    """Answers typed questions with probabilities (RFC-006)."""

    name: str = "policy"

    @abstractmethod
    async def decide(self, question: ChoiceQuestion, state: dict[str, Any] | str) -> Decision:
        """Answer *question* about *state*.

        A policy never raises for a failed call: it returns an unanswered
        :class:`Decision` whose ``error`` says why.
        """

    async def aclose(self) -> None:  # noqa: B027 — most policies hold nothing
        """Release anything the policy holds open."""


class DecisionModelPolicy(DecisionPolicy):
    """Ask a decision model through OpenRouter's decisions endpoint.

    Args:
        api_key: OpenRouter API key.
        model: Decision model id, for example ``typesafe/jev-1.14``.
        base_url: The OpenRouter API base URL from the provider settings. Only
            its scheme and host are used; the endpoint path is fixed.
        timeout_seconds: Request timeout.
        client: HTTP client to use instead of a new one, for tests.
    """

    name = "decision_model"

    def __init__(
        self,
        *,
        api_key: str,
        model: str,
        base_url: str,
        timeout_seconds: float = 30.0,
        client: httpx.AsyncClient | None = None,
    ) -> None:
        parts = urlsplit(base_url.strip())
        if not parts.scheme or not parts.netloc:
            raise ValueError(f"Not an absolute URL: {base_url!r}")
        self._url = f"{parts.scheme}://{parts.netloc}{_DECISIONS_PATH}"
        self._api_key = api_key
        self._model = model
        self._client = client or httpx.AsyncClient(timeout=timeout_seconds)
        self._owns_client = client is None

    async def decide(self, question: ChoiceQuestion, state: dict[str, Any] | str) -> Decision:
        """Send one ``choice`` question and read its answer and probabilities."""
        body = {
            "model": self._model,
            "state": state,
            "questions": {
                question.name: {
                    "type": "choice",
                    "instructions": question.instructions,
                    "criteria": dict(question.options),
                }
            },
        }
        started = time.monotonic()
        try:
            response = await self._client.post(
                self._url,
                json=body,
                headers={"Authorization": f"Bearer {self._api_key}"},
            )
        except httpx.HTTPError as exc:
            return unanswered(f"Decision model call failed: {exc}", policy=self.name)
        latency = int((time.monotonic() - started) * 1000)
        if response.status_code != 200:
            return unanswered(
                f"Decision model returned HTTP {response.status_code}.", policy=self.name
            )
        try:
            data = response.json()
        except ValueError:
            return unanswered("Decision model returned invalid JSON.", policy=self.name)
        return self._read(question, data, latency)

    def _read(self, question: ChoiceQuestion, data: Any, latency: int) -> Decision:
        model = str(data.get("model") or self._model) if isinstance(data, dict) else self._model
        answers = data.get("answers") if isinstance(data, dict) else None
        answer = answers.get(question.name) if isinstance(answers, dict) else None
        if not isinstance(answer, dict) or answer.get("type") != "choice":
            kind = answer.get("type") if isinstance(answer, dict) else "missing"
            return unanswered(
                f"Decision model gave no choice ({kind}).", policy=self.name, model=model
            )
        labels = list(question.options)
        raw = answer.get("probabilities")
        probs = _normalize(raw if isinstance(raw, dict) else {}, labels)
        choice = answer.get("choice")
        if choice not in question.options:
            return unanswered(
                f"Decision model chose an unknown option {choice!r}.", policy=self.name, model=model
            )
        if not probs:
            conf = float(answer.get("confidence") or 1.0)
            probs = _even_rest(labels, str(choice), conf)
        usage = data.get("usage") if isinstance(data, dict) else None
        cost = float(usage.get("cost") or 0.0) if isinstance(usage, dict) else 0.0
        return Decision(
            answer=str(choice),
            probabilities=probs,
            confidence=probs.get(str(choice), 0.0),
            policy=self.name,
            model=model,
            cost_usd=cost,
            latency_ms=latency,
        )

    async def aclose(self) -> None:
        """Close the HTTP client when the policy created it."""
        if self._owns_client:
            await self._client.aclose()


def _even_rest(labels: list[str], choice: str, confidence: float) -> dict[str, float]:
    """Give *choice* its confidence and split the rest evenly among the other labels."""
    confidence = max(0.0, min(1.0, confidence))
    others = [label for label in labels if label != choice]
    if not others:
        return {choice: 1.0}
    share = (1.0 - confidence) / len(others)
    return {label: (confidence if label == choice else share) for label in labels}


_LLM_SYSTEM = """\
You answer one multiple-choice question about the state you are given.
Reply with JSON only, no other text:
{"choice": "<one option label>", "confidence": <0 to 1>, "reason": "<one short sentence>"}
confidence is how likely your choice is the right one."""


def decision_response_schema(labels: list[str]) -> dict[str, Any]:
    """Return the JSON schema of an answer whose choice is one of *labels*.

    Sent as the request's structured-output format. The answer is still
    validated, so a provider without the feature works too.
    """
    return {
        "type": "object",
        "properties": {
            "choice": {"type": "string", "enum": list(labels)},
            "confidence": {"type": "number"},
            "reason": {"type": "string"},
        },
        "required": ["choice", "confidence", "reason"],
        "additionalProperties": False,
    }


class LLMDecisionPolicy(DecisionPolicy):
    """Ask a chat model the question and read a JSON answer.

    The model states one choice and its confidence. The other options share the
    rest of the probability evenly.

    Args:
        llm_factory: Builds the provider. Called once per policy.
        model: Model id to call.
        max_tokens: Output limit for the answer.
    """

    name = "llm"

    def __init__(
        self,
        llm_factory: Callable[[], LLMProvider],
        model: str,
        *,
        max_tokens: int = 300,
    ) -> None:
        self._factory = llm_factory
        self._llm: LLMProvider | None = None
        self._model = model
        self._max_tokens = max_tokens

    async def decide(self, question: ChoiceQuestion, state: dict[str, Any] | str) -> Decision:
        """Ask the model and parse its JSON answer."""
        options = "\n".join(f"- {label}: {meaning}" for label, meaning in question.options.items())
        prompt = (
            f"Question: {question.instructions}\n\nOptions:\n{options}\n\n"
            f"State:\n{_state_text(state)}"
        )
        started = time.monotonic()
        try:
            if self._llm is None:
                self._llm = self._factory()
            response = await self._llm.complete(
                [
                    Message(role=Role.SYSTEM, content=_LLM_SYSTEM),
                    Message(role=Role.USER, content=prompt),
                ],
                config=LLMConfig(
                    model=self._model,
                    max_tokens=self._max_tokens,
                    temperature=0.0,
                    response_schema=decision_response_schema(list(question.options)),
                ),
            )
        except Exception as exc:  # noqa: BLE001 — a failed call is an unanswered decision
            return unanswered(f"LLM call failed: {exc}", policy=self.name, model=self._model)
        latency = int((time.monotonic() - started) * 1000)
        decision = _parse_llm_answer(question, response.content or "")
        decision.policy = self.name
        decision.model = response.model or self._model
        decision.latency_ms = latency
        decision.cost_usd = _llm_cost(self._model, response.usage)
        return decision

    async def aclose(self) -> None:
        """Close the provider when one was built."""
        if self._llm is not None:
            await self._llm.close()
            self._llm = None


def _parse_llm_answer(question: ChoiceQuestion, text: str) -> Decision:
    match = _JSON_OBJECT.search(text)
    if match is None:
        return unanswered("The LLM answer had no JSON object.")
    try:
        data = json.loads(match.group(0))
    except ValueError:
        return unanswered("The LLM answer was not valid JSON.")
    choice = str(data.get("choice") or "").strip() if isinstance(data, dict) else ""
    if choice not in question.options:
        return unanswered(f"The LLM chose an unknown option {choice!r}.")
    try:
        confidence = float(data.get("confidence", 1.0))
    except (TypeError, ValueError):
        confidence = 1.0
    probs = _even_rest(list(question.options), choice, confidence)
    reason = " ".join(str(data.get("reason") or "").split())[:300]
    return Decision(answer=choice, probabilities=probs, confidence=probs[choice], reason=reason)


def _llm_cost(model: str, usage: Any) -> float:
    pricing = lookup_model_pricing(model)
    if pricing is None or usage is None:
        return 0.0
    return float(
        usage.prompt_tokens * pricing["input_cost_per_token"]
        + usage.completion_tokens * pricing["output_cost_per_token"]
    )


class FallbackDecisionPolicy(DecisionPolicy):
    """Ask *primary*; ask *fallback* when it fails, refuses, or is under *min_confidence*.

    When both answer, the fallback's answer is used only if the primary's was
    below the threshold. The returned decision keeps the primary's error, so the
    log shows why the fallback answered.
    """

    def __init__(
        self, primary: DecisionPolicy, fallback: DecisionPolicy, *, min_confidence: float = 0.0
    ) -> None:
        self._primary = primary
        self._fallback = fallback
        self._min = min_confidence
        self.name = f"{primary.name}+{fallback.name}"

    async def decide(self, question: ChoiceQuestion, state: dict[str, Any] | str) -> Decision:
        """Answer with the primary policy, or the fallback when the primary falls short."""
        first = await self._primary.decide(question, state)
        if first.answered and first.confidence >= self._min:
            return first
        why = first.error or (
            f"{first.policy} confidence {first.confidence:.2f} is below {self._min:.2f}."
        )
        second = await self._fallback.decide(question, state)
        if not second.answered:
            if first.answered:
                return first
            second.error = f"{why} {second.error}".strip()
            return second
        second.error = why
        second.cost_usd += first.cost_usd
        return second

    async def aclose(self) -> None:
        """Close both policies."""
        await self._primary.aclose()
        await self._fallback.aclose()


__all__ = [
    "ChoiceQuestion",
    "Decision",
    "DecisionModelPolicy",
    "DecisionPolicy",
    "FallbackDecisionPolicy",
    "LLMDecisionPolicy",
    "unanswered",
]
