"""Tests for hypothesis swarms: investigators in throwaway worktrees, verdicts, fix thread."""

from __future__ import annotations

import asyncio
from typing import TYPE_CHECKING, Any

import pytest

from agent_forge.agent.approvals import ApprovalGate
from agent_forge.agent.models import AgentConfig, AgentRun, RunState
from agent_forge.llm.base import Message, Role, TokenUsage
from agent_forge.orchestration import (
    SubagentTicketWorker,
    SuperAgentDispatcher,
    Ticket,
    TicketExecutionContext,
    TicketKind,
    TicketLedger,
    TicketState,
    WorkerExecutionResult,
)
from agent_forge.sandbox.base import SandboxConfig
from agent_forge.super_agent.super_swarms import SwarmError
from agent_forge.super_agent.swarm_hypothesis import (
    hypothesis_detail,
    hypothesis_fix_instructions,
    investigator_instructions,
    parse_hypothesis_verdict,
)
from agent_forge.tools.base import ToolRegistry
from tests.unit.test_super_agent_dispatcher import (
    _DummyLLM,
    _DummyTool,
    _git,
    _RecordingSandbox,
)
from tests.unit.test_super_agent_dispatcher import _init_repo as _init_plain_repo
from tests.unit.test_swarm_review import _Readers, _services
from tests.unit.test_swarm_review import repo as repo

if TYPE_CHECKING:
    from pathlib import Path

    from agent_forge.sandbox.base import Sandbox


def _verdict(verdict: str, evidence: str = "ran the tests", fix: str = "") -> str:
    return (
        "I ran pytest.\n\n```json\n"
        f'{{"verdict": "{verdict}", "evidence": "{evidence}", "fix": "{fix}"}}\n```'
    )


# -- parsing -------------------------------------------------------------------


def test_parse_reads_the_verdict_and_refuses_unknown_ones() -> None:
    parsed = parse_hypothesis_verdict(_verdict("Supported", "test_ratio fails", "guard b == 0"))
    assert parsed == {
        "verdict": "supported",
        "evidence": "test_ratio fails",
        "fix": "guard b == 0",
    }
    assert parse_hypothesis_verdict('{"verdict": "probably"}') is None
    assert parse_hypothesis_verdict("No JSON here.") is None


def test_instructions_name_the_hypothesis_and_forbid_fixing() -> None:
    text = investigator_instructions("test_ratio fails", "b can be zero", "Start from calc.py.")
    assert "Your hypothesis: b can be zero" in text
    assert "Start from calc.py." in text
    assert "Do not fix anything" in text
    assert text.rstrip().endswith("```")


def test_detail_and_fix_instructions() -> None:
    rows = [
        {"title": "H1", "hypothesis": "cache", "verdict": "rejected"},
        {"title": "H2", "hypothesis": "zero", "verdict": "supported", "evidence": "e", "fix": "f"},
    ]
    assert hypothesis_detail(rows) == "1 of 2 hypotheses held up: H2."
    assert hypothesis_detail([rows[0]]).startswith("Every hypothesis was rejected")
    assert "inconclusive" in hypothesis_detail([{**rows[0], "verdict": "inconclusive"}])
    fix = hypothesis_fix_instructions("test fails", [rows[1]])
    assert "1. zero" in fix
    assert "Evidence: e" in fix
    assert "Suggested fix: f" in fix


# -- the dispatcher: a throwaway worktree, an answer, no change -----------------


def test_investigator_gets_read_tools_and_run_shell_but_no_write_tools(tmp_path: Path) -> None:
    seen: list[set[str]] = []
    sandboxes: list[_RecordingSandbox] = []

    async def fake_loop(
        run: AgentRun, _llm: Any, tools: ToolRegistry, _sb: Any, **_kw: Any
    ) -> AgentRun:
        seen.append({d.name for d in tools.list_definitions()})
        run.total_tokens = TokenUsage(prompt_tokens=1, completion_tokens=1, total_tokens=2)
        run.messages.append(Message(role=Role.ASSISTANT, content=_verdict("rejected")))
        run.state = RunState.COMPLETED
        return run

    registry = ToolRegistry()
    for name in (
        "read_file",
        "search_codebase",
        "git_diff",
        "run_shell",
        "write_file",
        "edit_file",
        "apply_patch",
        "shell_start",
        "git_commit",
        "git_push",
    ):
        registry.register(_DummyTool(name))

    def sb_factory(_cfg: SandboxConfig) -> Sandbox:
        sb = _RecordingSandbox()
        sandboxes.append(sb)
        return sb

    worker = SubagentTicketWorker(
        parent_config=AgentConfig(max_iterations=5, max_tokens_per_run=10_000),
        sandbox_config=SandboxConfig(network_enabled=True),
        llm_factory=_DummyLLM,
        sandbox_factory=sb_factory,
        parent_tools=registry,
        react_loop_fn=fake_loop,
    )
    ctx = TicketExecutionContext(
        ticket=Ticket(parent_input_id="in", title="H1", goal="g", kind=TicketKind.INVESTIGATE),
        worktree_path=tmp_path,
        branch="agent-forge/super/x",
        base_revision="HEAD",
        attempt=1,
        approval_gate=ApprovalGate(mode="auto"),
    )
    result = asyncio.run(worker(ctx))
    assert result.success
    assert seen == [{"read_file", "list_directory", "search_codebase", "git_diff", "run_shell"}]
    assert sandboxes[0].started_configs[0].network_enabled is False


def test_investigation_runs_in_a_worktree_and_discards_its_changes(tmp_path: Path) -> None:
    repo_dir = _init_plain_repo(tmp_path / "repo")
    ledger = TicketLedger(tmp_path / "ledger")
    ledger.add_ticket(
        Ticket(
            ticket_id="tkt-h1",
            parent_input_id="in-1",
            title="H1",
            goal="Why does it fail?",
            kind=TicketKind.INVESTIGATE,
            state=TicketState.ADMITTED,
        )
    )
    dirs: list[Path] = []

    async def worker(ctx: TicketExecutionContext) -> WorkerExecutionResult:
        dirs.append(ctx.worktree_path)
        (ctx.worktree_path / "shared.py").write_text("print('debug')\n", encoding="utf-8")
        (ctx.worktree_path / "scratch.txt").write_text("notes\n", encoding="utf-8")
        return WorkerExecutionResult(success=True, summary=_verdict("supported"))

    dispatcher = SuperAgentDispatcher(
        repo_path=repo_dir,
        ledger=ledger,
        worker_fn=worker,
        worktree_root=tmp_path / "wt",
    )
    batch = asyncio.run(dispatcher.run_until_idle(parent_input_id="in-1"))

    ticket = ledger.get_ticket("tkt-h1")
    assert ticket.state == TicketState.READY_FOR_REVIEW
    assert "supported" in ticket.metadata["worker_answer"]
    assert not batch.integrated_ids
    assert dirs[0] != repo_dir
    assert not dirs[0].exists()
    assert _git(repo_dir, "status", "--porcelain") == ""
    assert _git(repo_dir, "branch", "--list", "agent-forge/super/*") == ""


# -- the swarm -----------------------------------------------------------------


async def _investigate(swarms: Any, repo_dir: Path, ideas: list[str]) -> dict[str, Any]:
    members = [
        {"title": f"Hypothesis {i}", "instructions": "-", "hypothesis": idea}
        for i, idea in enumerate(ideas, start=1)
    ]
    sid = swarms.create(
        repo_dir, title="Debug", goal="test_ratio fails", pattern="hypothesis", members=members
    )["id"]
    await swarms.approve(repo_dir, sid)
    return await swarms.wait(repo_dir, sid, timeout_seconds=10)


def test_supported_hypothesis_leads_the_report_and_becomes_a_fix_thread(repo: Path) -> None:
    async def scenario() -> None:
        workers = _Readers()
        texts = {
            "Hypothesis 1": _verdict("rejected", "cache cleared, still fails"),
            "Hypothesis 2": _verdict("supported", "ZeroDivisionError at calc.py:5", "guard b"),
        }
        threads, swarms = _services(workers, texts)
        item = await _investigate(swarms, repo, ["stale cache", "b can be zero"])
        assert item["state"] == "ready", item["detail"]
        assert item["detail"] == "1 of 2 hypotheses held up: Hypothesis 2."
        assert set(workers.kinds.values()) == {TicketKind.INVESTIGATE.value}
        rows = item["report"]["hypotheses"]
        assert [r["verdict"] for r in rows] == ["rejected", "supported"]
        assert item["report"]["supported"] == 1
        assert [m["hypothesis"] for m in item["members"]] == ["stale cache", "b can be zero"]
        done = await swarms.integrate(repo, item["id"])
        assert done["state"] == "integrated"
        assert done["detail"] == "Started a fix thread for the cause found."
        fix = threads.ledger(repo).get_ticket(done["selection"]["thread_id"])
        assert "b can be zero" in fix.goal
        assert "ZeroDivisionError at calc.py:5" in fix.goal
        assert fix.kind == TicketKind.IMPLEMENT

    asyncio.run(scenario())


def test_all_hypotheses_rejected_ends_ready_with_nothing_to_fix(repo: Path) -> None:
    async def scenario() -> None:
        texts = {"Hypothesis": _verdict("rejected")}
        _threads, swarms = _services(_Readers(), texts)
        item = await _investigate(swarms, repo, ["a", "b"])
        assert item["state"] == "ready"
        assert item["detail"].startswith("Every hypothesis was rejected")
        assert item["report"]["supported"] == 0
        with pytest.raises(SwarmError, match="No hypothesis held up"):
            await swarms.start_fix_thread(repo, item["id"])

    asyncio.run(scenario())


def test_unreadable_and_failed_investigators(repo: Path) -> None:
    async def scenario() -> None:
        texts = {"Hypothesis 1": "I could not decide.", "Hypothesis 2": _verdict("inconclusive")}
        _threads, swarms = _services(_Readers(fail={"Hypothesis 3"}), texts)
        item = await _investigate(swarms, repo, ["a", "b", "c"])
        assert item["state"] == "ready"
        statuses = [r["status"] for r in item["report"]["hypotheses"]]
        assert statuses == ["unreadable", "ok", "failed"]

        _threads, swarms = _services(_Readers(), {"Hypothesis": "No verdict."})
        item = await _investigate(swarms, repo, ["a"])
        assert item["state"] == "failed"
        assert item["detail"].startswith("No investigator finished with a readable verdict.")

    asyncio.run(scenario())


def test_supervisor_plans_one_investigator_per_hypothesis(repo: Path) -> None:
    from agent_forge.super_agent.supervisor import NullSandbox, create_supervisor_registry

    async def scenario() -> None:
        texts = {
            "Hypothesis 2": _verdict("supported", "zero", "guard"),
            "Hypothesis": _verdict("rejected"),
        }
        _threads, swarms = _services(_Readers(), texts)
        tools = create_supervisor_registry(_threads, repo, swarms=swarms)
        box = NullSandbox()
        started = await tools.get("start_swarm").execute(
            {
                "title": "Debug ratio",
                "goal": "test_ratio fails",
                "pattern": "hypothesis",
                "hypotheses": ["stale cache", "b can be zero"],
            },
            box,
        )
        assert started.error is None, started.error
        sid = swarms.list_swarms(repo)[0]["id"]
        digest = await tools.get("wait_for_swarm").execute(
            {"swarm_id": sid, "timeout_seconds": 10}, box
        )
        assert "- [supported] b can be zero" in digest.output
        assert "Suggested fix: guard" in digest.output
        assert digest.output.index("[supported]") < digest.output.index("[rejected]")
        fixed = await tools.get("integrate_swarm").execute({"swarm_id": sid}, box)
        assert "Started fix thread" in fixed.output

    asyncio.run(scenario())
