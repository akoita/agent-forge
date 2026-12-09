"""The agent can report a problem with its task or environment (#506)."""

from __future__ import annotations

import pytest

from agent_forge.agent.journal import JournalEntry
from agent_forge.agent.receipt import build_turn_receipt
from agent_forge.tools import create_default_registry
from agent_forge.tools.report_problem import (
    REPORT_PROBLEM_TOOL,
    ReportProblemTool,
    problems_from_journal,
)


def _result_entry(tool: str, arguments: dict, error: str | None = None) -> JournalEntry:
    return JournalEntry(
        seq=1,
        run_id="r1",
        timestamp="2026-12-09T00:00:00+00:00",
        kind="action_result",
        iteration=1,
        data={
            "tool_name": tool,
            "arguments": arguments,
            "result": {"output": "", "error": error, "exit_code": 1 if error else 0},
        },
    )


def test_tool_is_registered_by_default_and_changes_nothing() -> None:
    tool = create_default_registry().get(REPORT_PROBLEM_TOOL)
    assert tool is not None
    assert tool.side_effecting is False


@pytest.mark.asyncio
async def test_execute_records_the_problem() -> None:
    result = await ReportProblemTool().execute(
        {"kind": "environment", "detail": "  pytest is\nnot installed.  "}, sandbox=None
    )
    assert result.error is None
    assert result.metadata == {
        "problem": {"kind": "environment", "detail": "pytest is not installed."}
    }


@pytest.mark.asyncio
async def test_execute_rejects_an_empty_detail_and_normalizes_kind() -> None:
    empty = await ReportProblemTool().execute({"kind": "task", "detail": "  "}, sandbox=None)
    assert empty.exit_code == 1
    odd = await ReportProblemTool().execute({"kind": "weird", "detail": "x"}, sandbox=None)
    assert odd.metadata == {"problem": {"kind": "other", "detail": "x"}}


def test_receipt_lists_reported_problems_only() -> None:
    entries = [
        _result_entry("run_shell", {"command": "ls"}),
        _result_entry(REPORT_PROBLEM_TOOL, {"kind": "task", "detail": "The issue names no file."}),
        _result_entry(REPORT_PROBLEM_TOOL, {"kind": "task", "detail": ""}, error="bad"),
    ]
    assert problems_from_journal(entries) == [
        {"kind": "task", "detail": "The issue names no file."}
    ]
    assert build_turn_receipt(entries)["problems"] == [
        {"kind": "task", "detail": "The issue names no file."}
    ]
