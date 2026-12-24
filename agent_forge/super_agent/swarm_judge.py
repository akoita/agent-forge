"""Judge for best-of-N swarms: a pairwise tournament through a DecisionPolicy.

The judge recommends one ready member (RFC-007, issue #395). It compares
members two at a time and the winner of each pair goes on. Each pair gets a few
votes, with the order of the two members swapped on alternate votes so the
judge's position bias cancels out. The judge sees a short summary per member
and its diff, never the raw transcript.

The result is a selection record: every comparison and vote, the policy that
answered, the recommended member, and a confidence. The user's final pick is
added later, so the record measures how often the judge agrees with the user.
"""

from __future__ import annotations

import logging
from dataclasses import dataclass, field
from datetime import UTC, datetime
from typing import TYPE_CHECKING, Any

from agent_forge.model_preference import remembered_model
from agent_forge.orchestration.decisions import (
    ChoiceQuestion,
    Decision,
    DecisionModelPolicy,
    DecisionPolicy,
    FallbackDecisionPolicy,
    LLMDecisionPolicy,
)

if TYPE_CHECKING:
    from agent_forge.config import ForgeConfig

_logger = logging.getLogger(__name__)

DIFF_CHARS = 12_000
"""Most diff characters the judge reads per member; longer diffs are cut."""
NOTE_CHARS = 600

_INSTRUCTIONS = (
    "Two attempts at the same coding goal are below. Which change better achieves "
    "the goal? Prefer a change that is correct and complete, then one that passed its "
    "check, then the smaller and clearer change. Ignore the order they are shown in."
)


@dataclass
class JudgeCandidate:
    """What the judge knows about one ready member."""

    thread_id: str
    title: str
    model: str = ""
    checked: bool = False
    check_summary: str = ""
    diff_stat: dict[str, int] | None = None
    note: str = ""
    diff: str = ""
    order: int = 0

    def summary(self) -> dict[str, Any]:
        """The member as the judge reads it."""
        stat = self.diff_stat or {}
        diff = self.diff
        if len(diff) > DIFF_CHARS:
            diff = diff[:DIFF_CHARS] + f"\n… ({len(self.diff) - DIFF_CHARS} more characters cut)"
        note = " ".join(self.note.split())
        return {
            "check": (
                f"passed: {self.check_summary}" if self.checked else "not checked or not passed"
            ),
            "change_size": (
                f"{stat.get('files', 0)} files, +{stat.get('insertions', 0)} "
                f"-{stat.get('deletions', 0)}"
                if stat
                else "unknown"
            ),
            "worker_note": note[:NOTE_CHARS],
            "diff": diff or "(no diff available)",
        }

    def lines_changed(self) -> int:
        """Inserted plus deleted lines, or a large number when unknown."""
        if not self.diff_stat:
            return 1 << 30
        return self.diff_stat.get("insertions", 0) + self.diff_stat.get("deletions", 0)


@dataclass
class _Match:
    first: JudgeCandidate
    second: JudgeCandidate
    votes: list[dict[str, Any]] = field(default_factory=list)
    score: dict[str, float] = field(default_factory=dict)


def _tiebreak_key(c: JudgeCandidate) -> tuple[int, int, int]:
    """Passing check first, then the smaller change, then member order."""
    return (0 if c.checked else 1, c.lines_changed(), c.order)


async def _vote(
    policy: DecisionPolicy, goal: str, shown: tuple[JudgeCandidate, JudgeCandidate]
) -> Decision:
    question = ChoiceQuestion(
        name="better_change",
        instructions=_INSTRUCTIONS,
        options={
            "A": f"Attempt A ({shown[0].title}) is the better change.",
            "B": f"Attempt B ({shown[1].title}) is the better change.",
        },
    )
    state = {"goal": goal, "A": shown[0].summary(), "B": shown[1].summary()}
    return await policy.decide(question, state)


async def _play(policy: DecisionPolicy, goal: str, match: _Match, votes: int) -> JudgeCandidate:
    a, b = match.first, match.second
    match.score = {a.thread_id: 0.0, b.thread_id: 0.0}
    counted = 0
    for i in range(votes):
        shown = (a, b) if i % 2 == 0 else (b, a)
        decision = await _vote(policy, goal, shown)
        row = {"shown": [shown[0].thread_id, shown[1].thread_id], **decision.to_json()}
        if decision.answered:
            counted += 1
            match.score[shown[0].thread_id] += decision.probabilities.get("A", 0.0)
            match.score[shown[1].thread_id] += decision.probabilities.get("B", 0.0)
            row["winner"] = shown[0].thread_id if decision.answer == "A" else shown[1].thread_id
        match.votes.append(row)
    if counted:
        match.score = {k: v / counted for k, v in match.score.items()}
    else:
        match.score = {a.thread_id: 0.5, b.thread_id: 0.5}
    if match.score[a.thread_id] == match.score[b.thread_id]:
        return min((a, b), key=_tiebreak_key)
    return a if match.score[a.thread_id] > match.score[b.thread_id] else b


def _record_match(
    record: dict[str, Any],
    reasons: dict[str, str],
    match: _Match,
    winner: JudgeCandidate,
    round_no: int,
) -> None:
    """Add one match, its votes, cost and policies to the selection *record*."""
    loser = match.second if winner is match.first else match.first
    for vote in match.votes:
        record["cost_usd"] += float(vote.get("cost_usd") or 0.0)
        if vote.get("answer") is None:
            record["unanswered"] += 1
            record["error"] = record["error"] or str(vote.get("error") or "")
        elif vote["policy"] not in record["policies"]:
            record["policies"].append(vote["policy"])
        if vote.get("winner") == winner.thread_id and vote.get("reason"):
            reasons[winner.thread_id] = vote["reason"]
    record["comparisons"].append(
        {
            "round": round_no,
            "members": [match.first.thread_id, match.second.thread_id],
            "winner": winner.thread_id,
            "loser": loser.thread_id,
            "score": {k: round(v, 4) for k, v in match.score.items()},
            "votes": match.votes,
        }
    )


async def run_tournament(
    policy: DecisionPolicy,
    goal: str,
    candidates: list[JudgeCandidate],
    *,
    votes: int = 3,
) -> dict[str, Any]:
    """Pick one candidate with pairwise comparisons, and return the selection record.

    Candidates meet in pairs in member order; an odd one out moves on without a
    match. The winner of each match is the member with the higher mean
    probability over the answered votes. A tie, including a match where no vote
    was answered, goes to the member that passed its check, then to the smaller
    change, then to the earlier member.

    Args:
        policy: Answers each comparison.
        goal: The swarm's goal, shown to the judge.
        candidates: Ready members. Only members that passed their check compete
            when at least one did.
        votes: Votes per pair, at least 1.

    Returns:
        ``recommended`` (thread id), ``title``, ``confidence`` (the winner's
        weakest match score), ``policies`` (which answered), ``comparisons``,
        ``votes_per_pair``, ``cost_usd``, ``unanswered`` (votes with no answer),
        ``error`` (the first reason a vote went unanswered), and ``at``.
        ``recommended`` is empty when there is no candidate.
    """
    votes = max(1, votes)
    for i, c in enumerate(candidates):
        c.order = i
    passed = [c for c in candidates if c.checked]
    field_ = passed or list(candidates)
    record: dict[str, Any] = {
        "recommended": "",
        "title": "",
        "confidence": 0.0,
        "policies": [],
        "comparisons": [],
        "votes_per_pair": votes,
        "considered": [c.thread_id for c in field_],
        "cost_usd": 0.0,
        "unanswered": 0,
        "reason": "",
        "error": "",
        "at": datetime.now(UTC).isoformat(),
    }
    if not field_:
        record["reason"] = "No ready member to judge."
        return record
    if len(field_) == 1:
        only = field_[0]
        record.update(
            recommended=only.thread_id,
            title=only.title,
            confidence=1.0,
            reason="The only member with a passing check." if passed else "The only ready member.",
        )
        return record

    weakest: dict[str, float] = {c.thread_id: 1.0 for c in field_}
    reasons: dict[str, str] = {}
    alive = list(field_)
    round_no = 0
    while len(alive) > 1:
        round_no += 1
        winners: list[JudgeCandidate] = []
        for i in range(0, len(alive) - 1, 2):
            match = _Match(alive[i], alive[i + 1])
            winner = await _play(policy, goal, match, votes)
            winners.append(winner)
            win_score = match.score[winner.thread_id]
            weakest[winner.thread_id] = min(weakest[winner.thread_id], win_score)
            _record_match(record, reasons, match, winner, round_no)
        if len(alive) % 2 == 1:
            winners.append(alive[-1])
        alive = winners
    champion = alive[0]
    record.update(
        recommended=champion.thread_id,
        title=champion.title,
        confidence=round(weakest[champion.thread_id], 4),
        reason=reasons.get(champion.thread_id, ""),
        cost_usd=round(record["cost_usd"], 6),
    )
    return record


def _llm_policy(cfg: ForgeConfig) -> LLMDecisionPolicy | None:
    """The configured LLM as a policy: the model last picked in Studio, else the default."""
    from agent_forge.llm.factory import create_provider, provider_kwargs_from_settings
    from agent_forge.orchestration.super_agent_runtime import resolve_worker_api_key

    provider, model = remembered_model(cfg.providers) or (
        cfg.agent.default_provider,
        cfg.agent.default_model,
    )
    try:
        api_key = resolve_worker_api_key(cfg, provider)
    except RuntimeError as exc:
        _logger.info("Judge has no LLM: %s", exc)
        return None
    kwargs = provider_kwargs_from_settings(provider, cfg.providers.get(provider))
    return LLMDecisionPolicy(lambda: create_provider(provider, api_key, **kwargs), model)


def _decision_model_policy(cfg: ForgeConfig) -> DecisionModelPolicy | None:
    """The configured decision model, when the openrouter provider has a key."""
    from agent_forge.llm.credentials import resolve_api_key

    model = cfg.super_agent.decision_model.strip()
    settings = cfg.providers.get("openrouter")
    if not model or settings is None or not settings.base_url or not settings.api_key_env:
        return None
    api_key = resolve_api_key(settings.api_key_env).value
    if not api_key:
        return None
    return DecisionModelPolicy(api_key=api_key, model=model, base_url=settings.base_url)


def build_judge_policy(cfg: ForgeConfig) -> DecisionPolicy | None:
    """The decision policy the judge uses, from the configuration (RFC-006).

    The decision model answers first when it is configured and has a key. The
    configured LLM answers when there is no decision model, when its call fails,
    or when it is under ``super_agent.decision_min_confidence``.

    Returns:
        The policy, or ``None`` when neither a decision model nor an LLM has a key.
    """
    llm = _llm_policy(cfg)
    deciding = _decision_model_policy(cfg)
    if deciding is not None and llm is not None:
        return FallbackDecisionPolicy(
            deciding, llm, min_confidence=cfg.super_agent.decision_min_confidence
        )
    return deciding or llm


__all__ = ["DIFF_CHARS", "JudgeCandidate", "build_judge_policy", "run_tournament"]
