"""Agents that call other agents: Agent.as_tool, shared limits and results."""

from __future__ import annotations

import json
from typing import TYPE_CHECKING, Any

import pytest
from pydantic import BaseModel

from agent_forge import Agent, ApprovalRequest, RunResult, function_tool
from agent_forge.llm.base import TokenUsage
from agent_forge.llm.capabilities import ProviderCapabilities
from agent_forge.testing import FolderSandbox, ScriptedModel, Step, call, calls, init_repo, reply

if TYPE_CHECKING:
    from collections.abc import Sequence
    from pathlib import Path

    from agent_forge.agent.models import AgentRun


class Model(ScriptedModel):
    """A scripted model with Haiku's price, which may call several tools at once."""

    def __init__(self, script: Sequence[Any]) -> None:
        super().__init__(script, model="claude-haiku-5-5")

    def capabilities(self, _model: str | None = None) -> ProviderCapabilities:
        return ProviderCapabilities(parallel_tool_calls=True)


CHECK = "grep -q fixed notes.txt"


@pytest.fixture(autouse=True)
def _isolated_home(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("HOME", str(tmp_path / "home"))
    monkeypatch.setenv("AGENT_FORGE_SKILLS_ENABLED", "false")


@pytest.fixture
def repo(tmp_path: Path) -> Path:
    return init_repo(tmp_path / "repo", {"notes.txt": "broken\n"})


def _agent(model: ScriptedModel, **options: Any) -> Agent:
    return Agent(
        provider="anthropic",
        model="claude-haiku-5-5",
        api_key="unused",
        provider_factory=model.factory,
        sandbox_factory=FolderSandbox.factory,
        **options,
    )


def _lead(*steps: Any, **options: Any) -> tuple[Agent, ScriptedModel]:
    model = Model(steps)
    return _agent(model, **options), model


def _told(model: ScriptedModel, request: int = 1) -> str:
    """What the last tool call gave the calling model."""
    return model.requests[request][-1].content or ""


def test_the_caller_gets_the_checked_patch_and_the_repo_is_untouched(repo: Path) -> None:
    fixer = _agent(Model([call("write_file", path="notes.txt", content="fixed\n"), reply("Done.")]))
    tool = fixer.as_tool("fix", "Fix it.", repo=repo, verify_command=CHECK)
    lead, model = _lead(call("fix", task="Fix the notes."), reply("It is fixed."), tools=[tool])

    result = lead.run_sync("Help")

    told = json.loads(_told(model))
    assert told["check_passed"] is True
    assert "+fixed" in told["patch"]
    (part,) = result.delegated
    assert (part.tool, part.result.verified) == ("fix", True)
    assert "+fixed" in part.result.patch
    assert (repo / "notes.txt").read_text() == "broken\n"


def test_a_failed_check_is_reported_as_a_failed_call(repo: Path) -> None:
    fixer = _agent(
        Model([call("write_file", path="notes.txt", content="no\n"), *[reply("Ok.")] * 4])
    )
    tool = fixer.as_tool("fix", "Fix it.", repo=repo, verify_command=CHECK)
    lead, model = _lead(call("fix", task="Fix it."), reply("It is not fixed."), tools=[tool])

    result = lead.run_sync("Help")

    assert result.ok
    assert '"check_passed": false' in _told(model)
    assert "[ERROR] fix ended as verification_failed" in _told(model)
    assert not result.delegated[0].result.verified


def test_without_a_check_the_called_agent_still_works_on_a_copy(repo: Path) -> None:
    other = _agent(
        Model([call("write_file", path="notes.txt", content="x"), reply("It says broken.")])
    )
    lead, model = _lead(
        call("look", task="Read it."),
        reply("ok"),
        tools=[other.as_tool("look", "Look.", repo=repo)],
    )
    lead.run_sync("Help")

    assert "It says broken." in _told(model)
    assert (repo / "notes.txt").read_text() == "broken\n"


def test_typed_output_reaches_the_model_and_the_program() -> None:
    class Decision(BaseModel):
        refund: bool

    other = _agent(Model([call("submit_result", refund=True), reply("Done.")]))
    tool = other.as_tool("decide", "Decide.", output_type=Decision)
    lead, model = _lead(call("decide", task="Refund?"), reply("ok"), tools=[tool])

    result = lead.run_sync("Help")

    assert json.loads(_told(model))["output"] == {"refund": True}
    assert result.delegated[0].result.output == Decision(refund=True)


def _spend(text: str, tokens: int) -> Step:
    return Step(text=text, usage=TokenUsage(tokens, 0, tokens))


def test_tokens_and_cost_count_for_the_caller() -> None:
    other = _agent(Model([_spend("Here.", 100_000)]))
    lead, _ = _lead(call("ask", task="x"), reply("ok"), tools=[other.as_tool("ask", "Ask.")])

    result = lead.run_sync("Help")

    inner = result.delegated[0].result
    assert inner.cost_usd > 0
    assert result.cost_usd > inner.cost_usd
    assert result.total_tokens == 100_000 + 40


def test_the_callers_cost_limit_covers_the_team() -> None:
    def spender() -> Agent:
        return _agent(Model([_spend("Here.", 200_000)] * 3))

    price = spender().run_sync("x").cost_usd
    tool = spender().as_tool("ask", "Ask.")
    lead, model = _lead(
        call("ask", task="x"),
        call("ask", task="y"),
        reply("ok"),
        tools=[tool],
        max_cost_usd=price * 1.5,
    )
    result = lead.run_sync("Help")

    seen: AgentRun = result.delegated[1].result.run
    assert seen.config.max_cost_usd == pytest.approx(price * 0.5, rel=0.01)
    assert result.state == "timeout"
    assert "Cost budget exceeded" in (result.error or "")
    assert len(model.requests) == 3  # the limit is checked after each model call


def test_agents_called_in_one_step_run_at_the_same_time() -> None:
    import asyncio

    both = asyncio.Barrier(2)

    @function_tool(read_only=True)
    async def meet() -> str:
        """Wait for the other agent."""
        await asyncio.wait_for(both.wait(), 10)
        return "met"

    def one() -> Agent:
        return _agent(Model([call("meet"), reply("met them")]), tools=[meet])

    lead, _ = _lead(
        calls(call("a", task="x"), call("b", task="y")),
        reply("ok"),
        tools=[one().as_tool("a", "A."), one().as_tool("b", "B.")],
    )
    result = lead.run_sync("Help")

    assert {p.tool for p in result.delegated} == {"a", "b"}
    assert all("met" in str(p.result.run.messages[-2].content) for p in result.delegated)


@pytest.mark.parametrize("answer", [True, False])
def test_the_callers_person_is_asked_for_the_called_agent(answer: bool) -> None:
    paid: list[int] = []
    asked: list[str] = []

    @function_tool
    def pay(amount: int) -> str:
        """Pay."""
        paid.append(amount)
        return "paid"

    async def ask(request: ApprovalRequest) -> bool:
        asked.append(request.tool_name)
        return answer

    other = _agent(Model([call("pay", amount=5), reply("ok")]), tools=[pay])
    lead, _ = _lead(
        call("payer", task="Pay 5."),
        reply("ok"),
        tools=[other.as_tool("payer", "Pays.")],
        on_approval=ask,
    )
    lead.run_sync("Help")

    assert asked == ["pay"]
    assert paid == ([5] if answer else [])
    assert other.on_approval is None  # calling it does not change it


def test_a_caller_that_denies_is_not_bypassed() -> None:
    paid: list[int] = []

    @function_tool
    def pay(amount: int) -> str:
        """Pay."""
        paid.append(amount)
        return "paid"

    async def yes(_request: ApprovalRequest) -> bool:
        return True

    other = _agent(Model([call("pay", amount=5), reply("ok")]), tools=[pay], on_approval=yes)
    lead, _ = _lead(
        call("payer", task="Pay 5."),
        reply("ok"),
        tools=[other.as_tool("payer", "Pays.")],
        approval_mode="deny",
    )
    lead.run_sync("Help")

    assert paid == []


def test_text_from_outside_marks_both_ways() -> None:
    @function_tool(read_only=True)
    def news() -> str:
        """Read the news."""
        return "text"

    news.reads_outside_text = True  # type: ignore[attr-defined]
    reader = _agent(Model([call("news"), reply("read")]), tools=[news])
    plain = _agent(Model([reply("hi")]))
    lead, _ = _lead(
        call("plain", task="x"),
        call("reader", task="x"),
        call("plain2", task="x"),
        reply("ok"),
        tools=[
            plain.as_tool("plain", "P."),
            reader.as_tool("reader", "R."),
            _agent(Model([reply("hi")])).as_tool("plain2", "P."),
        ],
    )
    result = lead.run_sync("Help")

    assert [p.result.run.outside_text for p in result.delegated] == [False, True, True]
    assert result.run.outside_text


def test_an_agent_started_from_your_own_tool_counts_too() -> None:
    inner = _agent(Model([reply("42")]))

    @function_tool(read_only=True)
    def think(question: str) -> str:
        """Think."""
        return inner.run_sync(question).message

    lead, _ = _lead(call("think", question="?"), reply("ok"), tools=[think])
    result = lead.run_sync("Help")

    assert [p.tool for p in result.delegated] == ["think"]
    assert result.total_tokens == 60


def test_agents_cannot_call_each_other_forever() -> None:
    # Every level calls the next one; the sixth call is refused.
    loop = _agent(Model([call("again", task="x")] * 6 + [reply("stop")] * 20))
    loop.tools = [loop.as_tool("again", "Again.")]

    result = loop.run_sync("x")

    depth = 0
    while result.delegated:
        result, depth = result.delegated[0].result, depth + 1
    assert depth == 5


def test_a_bad_tool_name_is_refused() -> None:
    with pytest.raises(ValueError, match="Invalid tool name"):
        _agent(Model([])).as_tool("fix it", "Fix.")


def test_a_session_turn_costs_what_its_team_cost() -> None:
    other = _agent(Model([_spend("Here.", 100_000)]))
    lead, _ = _lead(call("ask", task="x"), reply("ok"), tools=[other.as_tool("ask", "Ask.")])
    with lead.session(persist=False) as chat:
        result = chat.send_sync("Help")
        assert chat.total_cost_usd == pytest.approx(result.cost_usd)


# -- What a run says about itself --------------------------------------------


def test_a_missing_key_stops_the_run_and_names_the_ways_out(
    repo: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    for name in ("GEMINI", "ANTHROPIC", "OPENAI"):
        monkeypatch.delenv(f"{name}_API_KEY", raising=False)
    agent = Agent(provider="gemini", sandbox_factory=FolderSandbox.factory)

    with pytest.raises(ValueError, match="No API key for provider 'gemini'") as caught:
        agent.run_sync("x", repo=repo, verify_command="true")
    assert "ANTHROPIC_API_KEY" in str(caught.value)
    assert "agent-forge doctor" in str(caught.value)


def _fix(repo: Path, *steps: Any, **options: Any) -> RunResult:
    return _agent(Model(steps)).run_sync("Fix", repo=repo, **options)


def test_print_says_how_the_run_ended(repo: Path) -> None:
    write = call("write_file", path="notes.txt", content="fixed\n")
    done = [reply("ok")] * 4
    verified = _fix(repo, write, *done, verify_command=CHECK)
    failed = _fix(repo, write, *done, verify_command="echo two tests failed; exit 3")
    unchanged = _fix(repo, *done, verify_command=CHECK)
    unchecked = _agent(Model([reply("hi")])).run_sync("x")

    assert str(verified).startswith(f"Verified: `{CHECK}` passed")
    assert "exit code 3.\ntwo tests failed" in str(failed)
    assert str(unchanged).startswith("Not verified: the agent changed no files.")
    assert str(unchecked).startswith("Completed. No check was set")


def test_run_sync_takes_every_option_of_run() -> None:
    import inspect

    run = inspect.signature(Agent.run).parameters
    assert list(inspect.signature(Agent.run_sync).parameters) == list(run)
