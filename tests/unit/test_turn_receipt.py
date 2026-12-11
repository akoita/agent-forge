"""End-of-turn receipt: built from the run journal, and sent with the prompt response."""

from __future__ import annotations

from typing import TYPE_CHECKING, Any
from unittest.mock import AsyncMock, MagicMock

import pytest

from agent_forge.acp.server import ACPServer, ACPSession
from agent_forge.agent import persistence
from agent_forge.agent.core import react_loop
from agent_forge.agent.journal import RunJournal
from agent_forge.agent.models import AgentConfig, AgentRun
from agent_forge.agent.receipt import build_turn_receipt
from agent_forge.llm.base import LLMResponse, TokenUsage, ToolCall, ToolDefinition
from agent_forge.observability.cost import _estimate_cost
from agent_forge.tools.base import ToolResult

if TYPE_CHECKING:
    from pathlib import Path

_RESULTS: dict[str, ToolResult] = {
    "edit_file": ToolResult(
        output="Successfully edited /workspace/calc.py",
        metadata={
            "diff": {
                "path": "/workspace/calc.py",
                "old_text": "def add(a, b):\n    return a - b\n",
                "new_text": "def add(a, b):\n    return a + b\n\n\nSEVEN = 7\n",
            }
        },
    ),
    "apply_patch": ToolResult(
        output="applied",
        metadata={
            "changed_files": [
                {"path": "old.py", "action": "delete", "status": "applied"},
                {"path": "new.py", "action": "create", "status": "applied"},
            ],
            "diff_preview": (
                "--- a/old.py\n+++ /dev/null\n@@ -1,2 +0,0 @@\n-x = 1\n-y = 2\n"
                "--- /dev/null\n+++ b/new.py\n@@ -0,0 +1 @@\n+z = 3\n"
            ),
            "dry_run": False,
        },
    ),
    "run_shell": ToolResult(output="1 failed", exit_code=1, execution_time_ms=1500),
}


def _tools() -> MagicMock:
    registry = MagicMock()
    registry.list_definitions.return_value = [
        ToolDefinition(name=name, description=name, parameters={"type": "object"})
        for name in _RESULTS
    ]

    def _get(name: str) -> AsyncMock:
        tool = AsyncMock()
        tool.execute.return_value = _RESULTS[name]
        tool.streams_output = False
        return tool

    registry.get.side_effect = _get
    return registry


def _llm() -> AsyncMock:
    llm = AsyncMock()
    llm.complete.side_effect = [
        LLMResponse(
            content="Fixing.",
            tool_calls=[
                ToolCall(id="c1", name="edit_file", arguments={"path": "calc.py"}),
                ToolCall(id="c2", name="apply_patch", arguments={"operations": []}),
                ToolCall(id="c3", name="run_shell", arguments={"command": "pytest -q"}),
            ],
            usage=TokenUsage(2000, 100, 2100, cached_prompt_tokens=1500),
            finish_reason="tool_calls",
            model="claude-sonnet-5-5",
        ),
        LLMResponse(
            content="Done.",
            tool_calls=[],
            usage=TokenUsage(2500, 50, 2550, cached_prompt_tokens=2000),
            finish_reason="stop",
            model="claude-sonnet-5-5",
        ),
    ]
    return llm


async def _recorded_run(tmp_path: Path) -> tuple[AgentRun, RunJournal]:
    run = AgentRun(
        task="Fix add",
        repo_path=str(tmp_path),
        config=AgentConfig(max_iterations=5, max_tokens_per_run=50_000),
    )
    journal = RunJournal(run.id, base_dir=tmp_path / "runs")
    await react_loop(run, _llm(), _tools(), AsyncMock(), journal=journal)
    return run, journal


@pytest.mark.asyncio
async def test_receipt_numbers_match_the_run_journal(tmp_path: Path) -> None:
    run, journal = await _recorded_run(tmp_path)
    entries = journal.load()
    receipt = build_turn_receipt(entries)

    assert receipt["files"] == [
        {"path": "calc.py", "added": 4, "removed": 1, "edits": 1},
        {"path": "new.py", "added": 1, "removed": 0, "edits": 1},
        {"path": "old.py", "added": 0, "removed": 2, "edits": 1},
    ]
    assert receipt["commands"] == [{"command": "pytest -q", "exit_code": 1, "duration_ms": 1500}]
    assert receipt["tool_calls"] == sum(1 for e in entries if e.kind == "action_result") == 3

    usage = [e.data["usage"] for e in entries if e.kind == "llm_response"]
    assert receipt["tokens"] == {
        "prompt": sum(u["prompt_tokens"] for u in usage),
        "completion": sum(u["completion_tokens"] for u in usage),
        "total": sum(u["total_tokens"] for u in usage),
    }
    assert receipt["tokens"]["total"] == run.total_tokens.total_tokens == 4650
    # Cached prompt tokens are journaled, so the receipt prices them as the run's tracker did.
    tracked = sum(
        _estimate_cost(call.usage, "claude-sonnet-5-5") for call in _llm().complete.side_effect
    )
    assert receipt["cost_usd"] == pytest.approx(tracked, abs=1e-6)
    assert receipt["cost_usd"] > 0
    assert receipt["state"] == "completed"
    stamps = [e.timestamp for e in entries]
    assert receipt["duration_seconds"] >= 0 and stamps[0] <= stamps[-1]


def test_receipt_reports_the_last_verification() -> None:
    from agent_forge.agent.journal import JournalEntry

    def _entry(seq: int, kind: str, data: dict[str, Any]) -> JournalEntry:
        return JournalEntry(
            seq=seq,
            timestamp=f"2026-12-01T10:00:0{seq}+00:00",
            run_id="r",
            iteration=1,
            kind=kind,  # type: ignore[arg-type]
            data=data,
        )

    receipt = build_turn_receipt(
        [
            _entry(0, "verification_recorded", {"command": "pytest", "passed": False}),
            _entry(
                1, "verification_recorded", {"command": "pytest", "passed": True, "exit_code": 0}
            ),
        ]
    )
    assert receipt["verification"] == {
        "command": "pytest",
        "passed": True,
        "exit_code": 0,
        "reason": "",
    }
    assert receipt["duration_seconds"] == 1.0
    assert receipt["model_fallback"] is None

    fell_back = build_turn_receipt(
        [_entry(0, "model_fallback", {"from": "claude-sonnet-5-5", "to": "claude-opus-5-5"})]
    )
    assert fell_back["model_fallback"] == {"from": "claude-sonnet-5-5", "to": "claude-opus-5-5"}


@pytest.mark.asyncio
async def test_prompt_response_carries_the_receipt(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(persistence, "_default_runs_dir", lambda: tmp_path / "runs")
    run, _ = await _recorded_run(tmp_path)
    server = ACPServer()
    meta = server._turn_end_meta(run, ACPSession(session_id="s", cwd=str(tmp_path)), {})
    assert meta["agentForge"]["receipt"]["tool_calls"] == 3

    # A turn without a recorded journal, or without tool calls, sends none.
    other = AgentRun(task="Hi", repo_path=str(tmp_path), config=AgentConfig())
    assert server._turn_end_meta(other, ACPSession(session_id="s", cwd=str(tmp_path)), {}) == {}
