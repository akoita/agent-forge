"""Tests for the best-of-N judge: the tournament, the selection record, and select modes."""

from __future__ import annotations

import asyncio
import re
from typing import TYPE_CHECKING, Any

import pytest

from agent_forge.config import ForgeConfig, ProviderSettings, SuperAgentSettings
from agent_forge.llm.credentials import ResolvedKey
from agent_forge.orchestration.decisions import (
    ChoiceQuestion,
    Decision,
    DecisionPolicy,
    FallbackDecisionPolicy,
    LLMDecisionPolicy,
    unanswered,
)
from agent_forge.super_agent.super_swarms import SwarmError
from agent_forge.super_agent.supervisor import NullSandbox, create_supervisor_registry
from agent_forge.super_agent.swarm_judge import JudgeCandidate, build_judge_policy, run_tournament
from tests.unit.test_super_swarms import (
    _init_repo,
    _Members,
    _members,
    _services,
    _thread_id,
)

if TYPE_CHECKING:
    from pathlib import Path


_TITLE = re.compile(r"\((.*)\)")


@pytest.fixture
def repo(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Path:
    monkeypatch.setattr(
        "agent_forge.orchestration.super_agent_store.USER_CONFIG_DIR",
        tmp_path / "user-cfg",
    )
    return _init_repo(tmp_path / "repo")


class _Judge(DecisionPolicy):
    """Scripted judge: prefers members by title, with a fixed probability.

    ``rank`` lists titles best first. ``p`` is the probability given to the
    preferred side. ``biased`` always answers "A", whatever is shown.
    """

    name = "scripted"

    def __init__(
        self,
        rank: list[str] | None = None,
        *,
        p: float = 0.8,
        biased: bool = False,
        fail: bool = False,
    ) -> None:
        self.rank = rank or []
        self.p = p
        self.biased = biased
        self.fail = fail
        self.shown: list[tuple[str, str]] = []
        self.closed = False

    async def decide(self, question: ChoiceQuestion, state: dict[str, Any] | str) -> Decision:
        a = _TITLE.search(question.options["A"]).group(1)  # type: ignore[union-attr]
        b = _TITLE.search(question.options["B"]).group(1)  # type: ignore[union-attr]
        self.shown.append((a, b))
        if self.fail:
            return unanswered("judge offline", policy=self.name)
        prefers_a = self.biased or self.rank.index(a) < self.rank.index(b)
        pick = "A" if prefers_a else "B"
        other = "B" if pick == "A" else "A"
        return Decision(
            answer=pick,
            probabilities={pick: self.p, other: 1 - self.p},
            confidence=self.p,
            policy=self.name,
            reason=f"{a if pick == 'A' else b} is cleaner.",
        )

    async def aclose(self) -> None:
        self.closed = True


def _cand(title: str, *, checked: bool = True, lines: int = 2) -> JudgeCandidate:
    return JudgeCandidate(
        thread_id=f"t-{title}",
        title=title,
        checked=checked,
        diff_stat={"files": 1, "insertions": lines, "deletions": 0},
        diff=f"+ change by {title}",
    )


# -- tournament ----------------------------------------------------------------


def test_tournament_picks_the_preferred_member_and_logs_every_vote() -> None:
    judge = _Judge(["C", "A", "B"])
    record = asyncio.run(run_tournament(judge, "G", [_cand("A"), _cand("B"), _cand("C")], votes=3))
    assert record["recommended"] == "t-C"
    assert record["title"] == "C"
    assert record["confidence"] == 0.8
    assert record["policies"] == ["scripted"]
    # Round 1: A vs B; C has a bye. Round 2: A vs C.
    assert [c["members"] for c in record["comparisons"]] == [["t-A", "t-B"], ["t-A", "t-C"]]
    assert [c["winner"] for c in record["comparisons"]] == ["t-A", "t-C"]
    assert all(len(c["votes"]) == 3 for c in record["comparisons"])
    assert record["reason"] == "C is cleaner."
    assert record["unanswered"] == 0


def test_tournament_swaps_the_order_so_position_bias_cancels_out() -> None:
    judge = _Judge(biased=True, p=0.9)
    record = asyncio.run(run_tournament(judge, "G", [_cand("A"), _cand("B", lines=1)], votes=2))
    assert judge.shown == [("A", "B"), ("B", "A")]
    match = record["comparisons"][0]
    assert match["score"] == {"t-A": 0.5, "t-B": 0.5}
    # A tie goes to the smaller change.
    assert record["recommended"] == "t-B"
    assert record["confidence"] == 0.5


def test_tournament_tie_without_answers_uses_the_check_then_size_then_order() -> None:
    judge = _Judge(fail=True)
    record = asyncio.run(run_tournament(judge, "G", [_cand("A"), _cand("B")], votes=1))
    assert record["recommended"] == "t-A"
    assert record["unanswered"] == 1
    assert record["error"] == "judge offline"
    assert record["policies"] == []


def test_tournament_only_compares_members_that_passed_their_check() -> None:
    judge = _Judge(["A", "B", "C"])
    record = asyncio.run(
        run_tournament(judge, "G", [_cand("A", checked=False), _cand("B"), _cand("C")])
    )
    assert record["considered"] == ["t-B", "t-C"]
    assert record["recommended"] == "t-B"


def test_tournament_with_one_member_needs_no_judge() -> None:
    judge = _Judge(["A", "B"])
    record = asyncio.run(run_tournament(judge, "G", [_cand("A", checked=False), _cand("B")]))
    assert record["recommended"] == "t-B"
    assert record["confidence"] == 1.0
    assert judge.shown == []
    assert record["reason"] == "The only member with a passing check."


def test_judge_reads_summaries_and_a_cut_diff_not_transcripts() -> None:
    big = _cand("A")
    big.diff = "x" * 20_000
    big.note = "  I changed   it.  "
    summary = big.summary()
    assert set(summary) == {"check", "change_size", "worker_note", "diff"}
    assert summary["worker_note"] == "I changed it."
    assert "more characters cut" in summary["diff"]
    assert len(summary["diff"]) < 12_100


# -- policy from configuration -------------------------------------------------------


def test_judge_policy_uses_the_decision_model_with_the_llm_as_fallback(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setattr("agent_forge.super_agent.swarm_judge.remembered_model", lambda _p: None)
    monkeypatch.setenv("TEST_LLM_KEY", "k1")
    monkeypatch.setenv("TEST_OR_KEY", "k2")
    cfg = ForgeConfig(
        super_agent=SuperAgentSettings(decision_model="typesafe/jev-1.14"),
    )
    cfg.agent.default_provider = "anthropic"
    cfg.agent.default_model = "claude-haiku-5-5"
    cfg.providers["anthropic"] = ProviderSettings(api_key_env="TEST_LLM_KEY", default_model="x")
    cfg.providers["openrouter"] = ProviderSettings(
        api_key_env="TEST_OR_KEY", default_model="x", base_url="https://openrouter.test/api/v1"
    )
    policy = build_judge_policy(cfg)
    assert isinstance(policy, FallbackDecisionPolicy)
    assert policy.name == "decision_model+llm"

    cfg.super_agent.decision_model = ""
    assert isinstance(build_judge_policy(cfg), LLMDecisionPolicy)

    monkeypatch.delenv("TEST_LLM_KEY")
    no_key = ResolvedKey("", "")
    monkeypatch.setattr("agent_forge.llm.credentials.resolve_api_key", lambda _env: no_key)
    monkeypatch.setattr(
        "agent_forge.orchestration.super_agent_runtime.resolve_api_key", lambda _env: no_key
    )
    assert build_judge_policy(cfg) is None


# -- swarm service -------------------------------------------------------------


async def _judged(
    repo: Path, judge: DecisionPolicy | None, *, select: str = "judge_then_user", **create: Any
) -> tuple[Any, Any, str]:
    workers = _Members(repo, edits={"A": "VALUE = 2\n", "B": "VALUE = 3\n"})
    threads, swarms = _services(workers, judge_policy=lambda _cfg: judge)
    sid = swarms.create(
        repo,
        title="T",
        goal="Set VALUE",
        pattern="best_of_n",
        members=_members("A", "B"),
        select=select,
        **create,
    )["id"]
    await swarms.approve(repo, sid)
    item = await swarms.wait(repo, sid, timeout_seconds=10)
    assert item["state"] in ("selecting", "ready")
    assert item["judging"] is False
    return threads, swarms, sid


def test_finished_swarm_gets_a_judgment_and_the_user_still_chooses(repo: Path) -> None:
    async def scenario() -> None:
        judge = _Judge(["B", "A"])
        _threads, swarms, sid = await _judged(repo, judge)
        item = swarms.detail(repo, sid)
        assert item["state"] == "selecting"
        assert item["selection"] == {}
        record = item["judgment"]
        assert record["recommended"] == _thread_id(item, "B")
        assert record["policy"] == "scripted"
        assert judge.closed
        found = await swarms.candidates(repo, sid)
        assert [c["recommended"] for c in found] == [False, True]

    asyncio.run(scenario())


def test_auto_select_chooses_when_the_judge_is_confident(repo: Path) -> None:
    async def scenario() -> None:
        _threads, swarms, sid = await _judged(repo, _Judge(["B", "A"], p=0.9), select="auto")
        item = swarms.detail(repo, sid)
        assert item["state"] == "ready"
        assert item["selection"]["thread_id"] == _thread_id(item, "B")
        assert item["selection"]["by"] == "judge"
        assert item["selection"]["reason"].startswith("Judge's pick, 90% confident.")

    asyncio.run(scenario())


def test_auto_select_leaves_the_choice_to_the_user_under_the_threshold(repo: Path) -> None:
    async def scenario() -> None:
        _threads, swarms, sid = await _judged(
            repo, _Judge(["B", "A"], p=0.7), select="auto", min_confidence=0.75
        )
        item = swarms.detail(repo, sid)
        assert item["state"] == "selecting"
        assert item["selection"] == {}
        assert "70% confident, under the 75% needed" in item["detail"]

    asyncio.run(scenario())


def test_no_judge_model_still_lets_the_user_choose(repo: Path) -> None:
    async def scenario() -> None:
        _threads, swarms, sid = await _judged(repo, None, select="auto")
        item = swarms.detail(repo, sid)
        assert item["state"] == "selecting"
        assert item["judgment"]["recommended"] == ""
        assert "No model can judge" in item["judgment"]["error"]
        assert "could not recommend" in item["detail"]

    asyncio.run(scenario())


def test_selection_log_compares_the_judge_with_the_users_pick(repo: Path) -> None:
    async def scenario() -> None:
        _threads, swarms, sid = await _judged(repo, _Judge(["B", "A"]))
        assert swarms.selection_log(repo)[0]["agreed"] is None
        item = swarms.detail(repo, sid)
        await swarms.select(repo, sid, _thread_id(item, "A"))
        [row] = swarms.selection_log(repo)
        assert row["judge_pick"] == _thread_id(item, "B")
        assert row["final_pick"] == _thread_id(item, "A")
        assert row["picked_by"] == "user"
        assert row["agreed"] is False
        assert row["comparisons"] == 1
        assert row["policy"] == "scripted"

    asyncio.run(scenario())


@pytest.mark.parametrize(
    "kwargs",
    [
        {"select": "vote", "pattern": "best_of_n"},
        {"select": "auto", "pattern": "review"},
        {"select": "user", "pattern": "split"},
        {"select": "auto", "pattern": "best_of_n", "min_confidence": 0.3},
    ],
)
def test_create_refuses_unknown_select_modes(repo: Path, kwargs: dict[str, Any]) -> None:
    _threads, swarms = _services(_Members(repo))
    with pytest.raises(SwarmError) as caught:
        swarms.create(repo, title="T", goal="G", members=_members("A"), **kwargs)
    assert caught.value.status_code == 400


def test_select_user_skips_the_judge(repo: Path) -> None:
    async def scenario() -> None:
        judge = _Judge(["B", "A"])
        _threads, swarms, sid = await _judged(repo, judge, select="user")
        assert swarms.detail(repo, sid)["judgment"] == {}
        assert judge.shown == []

    asyncio.run(scenario())


def test_supervisor_digest_reports_the_judges_pick(repo: Path) -> None:
    async def scenario() -> None:
        _threads, swarms, sid = await _judged(repo, _Judge(["B", "A"]))
        registry = create_supervisor_registry(_threads, repo, swarms=swarms)
        out = await registry.get("read_swarm").execute({"swarm_id": sid}, NullSandbox())
        assert out.error is None, out.error
        text = out.output
        assert "judge's pick" in text
        assert "Judge's pick: B, 80% confident (scripted)." in text
        assert "Judge's reason: B is cleaner." in text

    asyncio.run(scenario())
