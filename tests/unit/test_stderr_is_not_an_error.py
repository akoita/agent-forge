"""A command that exits 0 but writes to stderr is a success everywhere (#310)."""

from __future__ import annotations

from agent_forge.acp.protocol import _map_thought_or_terminal_event, _map_tool_completed
from agent_forge.agent.chat_status import format_tool_result_status
from agent_forge.agent.journal import format_tool_output
from agent_forge.orchestration.event_stream import StreamEvent
from agent_forge.tools.base import ToolResult


def test_stderr_of_a_passing_command_is_labelled_stderr() -> None:
    passing = ToolResult(output="", error="Ran 2 tests\nOK", exit_code=0)
    failing = ToolResult(output="", error="Ran 2 tests\nFAILED", exit_code=1)
    assert format_tool_output(passing) == "[STDERR] Ran 2 tests\nOK"
    assert format_tool_output(failing) == "[ERROR] Ran 2 tests\nFAILED"


def test_passing_command_with_stderr_is_not_failed_in_acp_or_chat() -> None:
    data = {"tool_name": "run_shell", "exit_code": 0, "error": "warning", "has_error": False}
    assert _map_tool_completed(data, "call_1")["status"] == "completed"
    assert format_tool_result_status(data).startswith("  [ok]")


def test_iteration_ticks_are_not_sent_as_thoughts() -> None:
    event = StreamEvent(
        seq=0,
        type="iteration.started",
        run_id="run_1",
        timestamp="2026-12-11T00:00:00Z",
        data={"iteration": 1, "max_iterations": 9},
    )
    assert _map_thought_or_terminal_event(event, "sess_1") == []


def test_benchmark_counts_only_nonzero_exits_as_tool_errors() -> None:
    from datetime import UTC, datetime

    from agent_forge.agent.models import AgentConfig, AgentRun, RunState, ToolInvocation
    from agent_forge.eval.benchmark import build_completed_result

    def call(exit_code: int) -> ToolInvocation:
        result = ToolResult(output="", error="stderr text", exit_code=exit_code)
        return ToolInvocation("run_shell", {}, result, 1, datetime.now(UTC), 1)

    run = AgentRun(task="t", repo_path="/tmp", config=AgentConfig(model="m", provider="p"))
    run.state = RunState.COMPLETED
    run.tool_invocations = [call(0), call(0), call(2)]
    result = build_completed_result("task", 1, run, "m", None, [], 0.1)
    assert (result.tool_calls, result.tool_errors) == (3, 1)
