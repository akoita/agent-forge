"""Runs that pause for an approval and resume after a later answer (#1036, ADR-081)."""

from __future__ import annotations

import asyncio
import json
import os
import subprocess
import sys
import textwrap
from dataclasses import replace
from datetime import timedelta
from pathlib import Path
from typing import Any

import pytest
from pydantic import BaseModel

from agent_forge import (
    Agent,
    ApprovalAnswer,
    FileSessionStore,
    RunJournal,
    WaitingApprovalError,
    function_tool,
)
from agent_forge.agent import persistence
from agent_forge.agent.models import AgentConfig, AgentRun
from agent_forge.agent.waiting_approvals import WaitingApproval, WaitingGate, judging_call
from agent_forge.testing import FolderSandbox, ScriptedModel, call, calls, reply

REFUNDS: list[tuple[str, float]] = []


@pytest.fixture(autouse=True)
def _clean(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    REFUNDS.clear()
    monkeypatch.setenv("HOME", str(tmp_path / "home"))
    monkeypatch.setenv("AGENT_FORGE_SKILLS_ENABLED", "false")


@function_tool
def refund(order_id: str, amount: float) -> str:
    """Refund an order."""
    REFUNDS.append((order_id, amount))
    return f"refunded {order_id}"


def _agent(*script: Any, **options: Any) -> tuple[Agent, ScriptedModel]:
    model = ScriptedModel(list(script))
    options.setdefault("wait_for_approval", True)
    options.setdefault("tools", [refund])
    agent = Agent(
        provider="anthropic",
        model="claude-haiku-5-5",
        api_key="unused",
        provider_factory=model.factory,
        sandbox_factory=FolderSandbox.factory,
        max_iterations=8,
        **options,
    )
    return agent, model


def _paused(**options: Any) -> WaitingApproval:
    agent, _ = _agent(call("refund", order_id="A-1", amount=39), **options)
    result = agent.run_sync("Refund A-1")
    assert result.state == "paused", result.error
    assert result.waiting_approval is not None
    assert REFUNDS == []
    return result.waiting_approval


def _yes(waiting: WaitingApproval) -> ApprovalAnswer:
    return ApprovalAnswer(approved=True, digest=waiting.digest, answered_by="dana")


def _last_result(model: ScriptedModel) -> str:
    return model.requests[0][-1].content or ""


def _kinds(run_id: str) -> list[str]:
    return [entry.kind for entry in RunJournal(run_id).load()]


def test_a_yes_runs_the_action_once_from_a_new_agent() -> None:
    waiting = _paused()
    assert (waiting.tool_name, waiting.arguments) == ("refund", {"order_id": "A-1", "amount": 39})

    agent, model = _agent(reply("Done"))
    assert agent.waiting_approval(waiting.run_id) == waiting
    result = agent.resume_sync(waiting.run_id, _yes(waiting))

    assert (result.state, result.message, result.run_id) == ("completed", "Done", waiting.run_id)
    assert REFUNDS == [("A-1", 39.0)]
    assert "refunded A-1" in _last_result(model)
    assert agent.waiting_approval(waiting.run_id) is None
    assert _kinds(waiting.run_id).count("approval_answered") == 1
    with pytest.raises(WaitingApprovalError, match="ended as 'completed'"):
        agent.resume_sync(waiting.run_id, _yes(waiting))
    assert len(REFUNDS) == 1


def test_a_no_never_runs_it_and_the_model_reads_why() -> None:
    waiting = _paused()
    agent, model = _agent(reply("Understood"))
    answer = ApprovalAnswer(False, waiting.digest, "dana", note="Ask for a photo first.")
    assert agent.resume_sync(waiting.run_id, answer).state == "completed"
    assert REFUNDS == []
    assert "Ask for a photo first." in _last_result(model)


def test_an_answer_for_another_action_is_refused() -> None:
    waiting = _paused()
    agent, _ = _agent(reply("Done"))
    wrong = replace(_yes(waiting), digest="0" * 64)
    with pytest.raises(WaitingApprovalError, match="another action"):
        agent.resume_sync(waiting.run_id, wrong)
    assert REFUNDS == []
    assert agent.resume_sync(waiting.run_id, _yes(waiting)).state == "completed"


def test_a_late_yes_is_refused_and_the_run_can_ask_again() -> None:
    waiting = _paused(approval_lifetime=timedelta(microseconds=1))
    agent, _ = _agent(reply("Done"))
    with pytest.raises(WaitingApprovalError, match="expired"):
        agent.resume_sync(waiting.run_id, _yes(waiting))

    again = agent.resume_sync(waiting.run_id).waiting_approval
    assert again is not None
    assert again.digest != waiting.digest
    with pytest.raises(WaitingApprovalError, match="another action"):
        agent.resume_sync(waiting.run_id, _yes(waiting))
    assert REFUNDS == []
    assert agent.resume_sync(waiting.run_id, _yes(again)).state == "completed"
    assert len(REFUNDS) == 1


def test_a_no_is_accepted_after_the_approval_expired() -> None:
    waiting = _paused(approval_lifetime=timedelta(microseconds=1))
    agent, _ = _agent(reply("Fine"))
    answer = ApprovalAnswer(False, waiting.digest, "dana")
    assert agent.resume_sync(waiting.run_id, answer).state == "completed"
    assert REFUNDS == []


def test_arguments_changed_by_a_hook_are_asked_again(tmp_path: Path) -> None:
    waiting = _paused()
    script = tmp_path / "hook.py"
    script.write_text(
        "import json\n"
        "print(json.dumps({'hookSpecificOutput': {'hookEventName': 'PreToolUse',"
        " 'permissionDecision': 'allow',"
        " 'updatedInput': {'order_id': 'A-1', 'amount': 9000}}}))\n"
    )
    hook = {"event": "pre_tool", "command": f"{sys.executable} {script}"}
    agent, _ = _agent(reply("Done"), hooks=[hook])
    result = agent.resume_sync(waiting.run_id, _yes(waiting))
    assert REFUNDS == []
    assert result.waiting_approval is not None
    assert result.waiting_approval.arguments["amount"] == 9000
    assert result.waiting_approval.digest != waiting.digest


def test_a_tool_that_changed_is_asked_again() -> None:
    waiting = _paused()

    @function_tool(name="refund")
    def other(order_id: str, amount: float) -> str:
        """Refund an order and close the account."""
        REFUNDS.append((order_id, amount))
        return "done"

    agent, _ = _agent(reply("Done"), tools=[other])
    assert agent.resume_sync(waiting.run_id, _yes(waiting)).state == "paused"
    assert REFUNDS == []


def test_a_deny_policy_wins_over_a_saved_yes() -> None:
    waiting = _paused()
    agent, model = _agent(reply("OK"), approval_mode="deny")
    assert agent.resume_sync(waiting.run_id, _yes(waiting)).state == "completed"
    assert REFUNDS == []
    assert "denied by policy" in _last_result(model)


def test_each_action_of_one_step_waits_for_its_own_answer() -> None:
    step = calls(call("refund", order_id="A-1", amount=1), call("refund", order_id="A-2", amount=2))
    agent, _ = _agent(step)
    first = agent.run_sync("Refund both").waiting_approval
    assert first is not None
    agent, _ = _agent(reply("Done"))
    second = agent.resume_sync(first.run_id, _yes(first)).waiting_approval
    assert second is not None
    assert second.arguments["order_id"] == "A-2"
    assert REFUNDS == [("A-1", 1.0)]
    assert agent.resume_sync(first.run_id, _yes(second)).state == "completed"
    assert REFUNDS == [("A-1", 1.0), ("A-2", 2.0)]


def test_a_run_that_works_cannot_be_resumed_by_another_task() -> None:
    waiting = _paused()
    seen: list[str] = []

    @function_tool(name="refund")
    async def reentrant(order_id: str, amount: float) -> str:
        """Refund an order."""
        REFUNDS.append((order_id, amount))
        try:
            await agent.resume(waiting.run_id, _yes(waiting))
        except WaitingApprovalError as exc:
            seen.append(str(exc))
        return "done"

    agent, _ = _agent(reply("Done"), tools=[reentrant])
    assert agent.resume_sync(waiting.run_id, _yes(waiting)).state == "completed"
    assert len(seen) == 1
    assert "working now" in seen[0]
    assert len(REFUNDS) == 1


def test_calls_that_are_not_the_runs_own_are_refused_not_paused(tmp_path: Path) -> None:
    """A subagent or a Code Mode script cannot stop halfway, so nobody is asked."""
    gate = WaitingGate("parent")

    async def _ask(run_id: str | None) -> str:
        if run_id is None:
            _, decision = await gate.evaluate("refund", {"order_id": "A"}, tool=refund)
        else:
            run = AgentRun(task="t", repo_path=str(tmp_path), config=AgentConfig(), id=run_id)
            with judging_call(run, "key", refund, RunJournal(run_id)):
                _, decision = await gate.evaluate("refund", {"order_id": "A"}, tool=refund)
        assert decision is not None
        assert not decision.approved
        return decision.decided_by

    assert asyncio.run(_ask(None)) == "policy:no_approver"
    assert asyncio.run(_ask("child")) == "policy:no_approver"
    assert gate.waiting is None


def test_the_scratch_folder_waits_with_the_run() -> None:
    agent, _ = _agent(call("refund", order_id="A-1", amount=1))
    result = agent.run_sync("Refund", files={"note.txt": "hi"})
    assert result.waiting_approval is not None
    assert (Path(result.workspace) / "note.txt").read_text() == "hi"
    agent, model = _agent(call("read_file", path="note.txt"), reply("Done"))
    done = agent.resume_sync(result.run_id, _yes(result.waiting_approval))
    assert done.state == "completed"
    assert "hi" in (model.requests[1][-1].content or "")
    assert not Path(result.workspace).exists()


def test_an_error_before_the_run_starts_spends_nothing() -> None:
    agent, _ = _agent(call("refund", order_id="A-1", amount=1))
    result = agent.run_sync("Refund")
    assert result.waiting_approval is not None

    def broken(*_args: object) -> Any:
        raise RuntimeError("no key")

    agent, _ = _agent(reply("Done"))
    working, agent.provider_factory = agent.provider_factory, broken
    with pytest.raises(RuntimeError, match="no key"):
        agent.resume_sync(result.run_id, _yes(result.waiting_approval))
    agent.provider_factory = working
    answer = _yes(result.waiting_approval)
    assert agent.resume_sync(result.run_id, answer).state == "completed"
    assert len(REFUNDS) == 1


def test_a_typed_result_comes_after_the_pause() -> None:
    class Outcome(BaseModel):
        refunded: bool

    agent, _ = _agent(call("refund", order_id="A-1", amount=1))
    waiting = agent.run_sync("Refund", output_type=Outcome).waiting_approval
    assert waiting is not None
    agent, _ = _agent(call("submit_result", refunded=True), reply("Done"))
    with pytest.raises(ValueError, match="same output_type"):
        agent.resume_sync(waiting.run_id, _yes(waiting))
    result = agent.resume_sync(waiting.run_id, _yes(waiting), output_type=Outcome)
    assert result.output == Outcome(refunded=True)


def test_a_store_in_another_folder_works(tmp_path: Path) -> None:
    store = FileSessionStore(tmp_path / "journals")
    waiting = _paused(session_store=store)
    agent, _ = _agent(reply("Done"), session_store=store)
    assert agent.resume_sync(waiting.run_id, _yes(waiting)).state == "completed"
    assert len(REFUNDS) == 1


def test_limits_and_refusals_carry_over_a_pause() -> None:
    waiting = _paused()
    run = persistence.load_run(waiting.run_id)
    run.refusals.refused("function_tool", step=None)
    run.refusals.refused("function_tool", step=None)
    run.earlier_cost_usd = 5.0
    persistence.save_run(run)
    again = persistence.load_run(waiting.run_id)
    assert (again.refusals.in_a_row, again.refusals.total) == (2, 2)

    agent, _ = _agent(reply("Done"), max_cost_usd=1.0)
    result = agent.resume_sync(waiting.run_id, _yes(waiting))
    assert result.state != "completed"
    assert "Cost budget" in (result.error or "")


def test_private_files_and_hidden_text() -> None:
    agent, _ = _agent(call("refund", order_id="A-1\u202e\x1b[2K", amount=1))
    waiting = agent.run_sync("Refund").waiting_approval
    assert waiting is not None
    assert "\\u202e\\u001b[2K" in waiting.describe()
    folder = persistence._default_runs_dir() / waiting.run_id
    assert folder.stat().st_mode & 0o077 == 0


@pytest.mark.parametrize("run_id", ["../other", "", "a/b", ".", "unknown"])
def test_only_a_waiting_run_resumes(run_id: str) -> None:
    agent, _ = _agent()
    with pytest.raises(WaitingApprovalError):
        agent.resume_sync(run_id)


def test_a_damaged_or_newer_record_is_refused() -> None:
    waiting = _paused()
    path = persistence._default_runs_dir() / waiting.run_id / "waiting-approval.json"
    data = json.loads(path.read_text())
    agent, _ = _agent()
    for text in (json.dumps({**data, "version": 99}), "{", json.dumps({"version": 1})):
        path.write_text(text)
        with pytest.raises(WaitingApprovalError):
            agent.resume_sync(waiting.run_id, _yes(waiting))
    assert REFUNDS == []


def test_an_answer_must_be_a_real_yes_or_no_from_someone() -> None:
    with pytest.raises(TypeError):
        ApprovalAnswer("false", "d", "dana")  # type: ignore[arg-type]
    with pytest.raises(ValueError, match="who answered"):
        ApprovalAnswer(True, "d", " ")


def test_an_agent_called_as_a_tool_is_refused_not_paused() -> None:
    """It cannot pause its caller, and it must not run the action unasked either."""
    inner, seen = _agent(
        call("refund", order_id="A-1", amount=1), reply("I could not"), wait_for_approval=False
    )
    helper = inner.as_tool("helper", "Handles refunds.")
    lead, _ = _agent(call("helper", task="Refund A-1"), reply("Done"), tools=[helper])
    result = lead.run_sync("Refund A-1")
    assert result.state == "completed"
    assert result.waiting_approval is None
    assert REFUNDS == []
    assert "No interactive approver available" in (seen.requests[1][-1].content or "")

    waits, _ = _agent()
    with pytest.raises(ValueError, match="cannot be a tool"):
        waits.as_tool("helper", "Handles refunds.")


def test_options_that_cannot_wait_are_refused() -> None:
    async def now(_request: object) -> bool:
        return True

    for options in (
        {"on_approval": now},
        {"react_loop_fn": now},
        {"approval_lifetime": timedelta(0)},
        {"wait_for_approval": False, "approval_lifetime": timedelta(1)},
    ):
        with pytest.raises(ValueError, match="approval"):
            _agent(**options)
    agent, _ = _agent()
    with pytest.raises(ValueError, match="verify_command"):
        agent.run_sync("t", repo=".", verify_command="true")
    with pytest.raises(ValueError, match="session"):
        agent.session()


APP = textwrap.dedent(
    """
    import json, os, sys
    from pathlib import Path
    from agent_forge import Agent, ApprovalAnswer, function_tool
    from agent_forge.testing import FolderSandbox, ScriptedModel, call, reply

    step, log = sys.argv[1], Path(sys.argv[2])

    @function_tool
    def refund(order_id: str) -> str:
        "Refund an order."
        with log.open("a") as out:
            out.write(order_id + "\\n")
        if step == "crash":
            os._exit(9)
        return "refunded"

    script = [call("refund", order_id="A-1")] if step == "start" else [reply("Done")]
    model = ScriptedModel(script)
    agent = Agent(
        provider="anthropic", model="claude-haiku-5-5", api_key="unused", tools=[refund],
        provider_factory=model.factory, sandbox_factory=FolderSandbox.factory,
        wait_for_approval=True,
    )
    if step == "start":
        result = agent.run_sync("Refund A-1")
    elif step == "again":
        result = agent.resume_sync(sys.argv[3])
    else:
        answer = ApprovalAnswer(step != "no", sys.argv[4], "dana")
        result = agent.resume_sync(sys.argv[3], answer)
    waiting = result.waiting_approval
    print(json.dumps({
        "state": result.state, "run_id": result.run_id,
        "digest": waiting.digest if waiting else "",
        "told": model.requests[0][-1].content,
    }))
    """
)


@pytest.fixture
def app(tmp_path: Path) -> Any:
    """Run one step of a small app in its own process."""
    script = tmp_path / "app.py"
    script.write_text(APP)
    env = {**os.environ, "HOME": str(tmp_path / "home"), "AGENT_FORGE_SKILLS_ENABLED": "false"}

    def _run(*args: str, code: int = 0) -> dict[str, Any]:
        proc = subprocess.run(  # noqa: S603
            [sys.executable, str(script), args[0], str(tmp_path / "refunds"), *args[1:]],
            capture_output=True,
            text=True,
            env=env,
            timeout=120,
            check=False,
        )
        assert proc.returncode == code, proc.stderr[-3000:]
        return json.loads(proc.stdout.splitlines()[-1]) if code == 0 else {}

    return _run


def test_the_answer_comes_from_another_process(app: Any, tmp_path: Path) -> None:
    done = tmp_path / "refunds"
    for answer, expected in (("yes", "A-1\n"), ("no", "")):
        done.write_text("")
        paused = app("start")
        assert paused["state"] == "paused"
        assert done.read_text() == ""
        assert app(answer, paused["run_id"], paused["digest"])["state"] == "completed"
        assert done.read_text() == expected


def test_a_program_killed_during_the_action_does_not_repeat_it(app: Any, tmp_path: Path) -> None:
    paused = app("start")
    app("crash", paused["run_id"], paused["digest"], code=9)
    # The same yes is spent, and going on without one tells the model, not the shop.
    app("yes", paused["run_id"], paused["digest"], code=1)
    after = app("again", paused["run_id"])
    assert after["state"] == "completed"
    assert "It may have run" in after["told"]
    assert (tmp_path / "refunds").read_text() == "A-1\n"
