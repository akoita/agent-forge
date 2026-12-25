"""Plan documents: user comments steer the agent, checks prove steps (#346)."""

from __future__ import annotations

import asyncio
import json
from typing import TYPE_CHECKING, Any
from unittest.mock import AsyncMock, MagicMock

import pytest

from agent_forge.acp import ACPServer
from agent_forge.agent.journal import JournalEntry
from agent_forge.agent.session import SessionStore
from agent_forge.agent.session_plan import (
    CHECK_FAILED,
    CHECK_MET,
    CHECK_NOT_RUN,
    PLAN_MODE_INSTRUCTIONS,
    PlanError,
    add_comment,
    apply_agent_update,
    apply_user_edit,
    empty_plan,
    record_checks,
    remove_comment,
    turn_task,
)
from agent_forge.config import ForgeConfig
from agent_forge.llm.base import LLMResponse, Message, Role, TokenUsage, ToolCall
from agent_forge.tools.base import Tool, ToolRegistry, ToolResult

if TYPE_CHECKING:
    from pathlib import Path


def _entry(seq: int, tool: str, command: str, exit_code: int) -> JournalEntry:
    return JournalEntry(
        run_id="run-1",
        seq=seq,
        iteration=1,
        kind="action_result",
        timestamp="2026-12-07T10:00:00+00:00",
        data={
            "tool_name": tool,
            "arguments": {"command": command},
            "result": {"exit_code": exit_code},
        },
    )


def _plan_with_two_steps() -> dict[str, Any]:
    plan = empty_plan()
    apply_agent_update(
        plan,
        [
            {"title": "Add greeting", "check": "pytest -q tests/test_greet.py"},
            {"title": "Update docs"},
        ],
    )
    return plan


class TestPlanDocument:
    def test_agent_update_gives_ids_and_keeps_comments_across_updates(self) -> None:
        plan = _plan_with_two_steps()
        assert [s["id"] for s in plan["steps"]] == ["s1", "s2"]
        add_comment(plan, "s1", "Use pathlib")
        apply_agent_update(plan, [{"id": "s1", "title": "Add greeting", "status": "pending"}])
        assert plan["steps"][0]["comments"][0]["text"] == "Use pathlib"
        # A step left out of the update is dropped; the check stays when omitted.
        assert len(plan["steps"]) == 1
        assert plan["steps"][0]["check"] == "pytest -q tests/test_greet.py"

    def test_starting_a_step_delivers_its_unread_comments_once(self) -> None:
        plan = _plan_with_two_steps()
        add_comment(plan, "s1", "Write to hello.txt")
        add_comment(plan, "s2", "Skip the changelog")
        text = apply_agent_update(plan, [{"id": "s1", "title": "x", "status": "in_progress"}])
        assert "Write to hello.txt" in text
        assert "Skip the changelog" not in text  # s2 was dropped and not started
        again = apply_agent_update(plan, [{"id": "s1", "title": "x", "status": "in_progress"}])
        assert "Write to hello.txt" not in again

    def test_user_edit_reorders_renames_and_cannot_set_status(self) -> None:
        plan = _plan_with_two_steps()
        apply_user_edit(
            plan,
            [
                {"id": "s2", "title": "Docs first", "check": "make docs"},
                {"id": "s1", "title": "Add greeting", "status": "completed"},
                {"title": "New step"},
            ],
        )
        assert [s["title"] for s in plan["steps"]] == ["Docs first", "Add greeting", "New step"]
        assert plan["steps"][1]["status"] == "pending"
        assert plan["steps"][0]["check"] == "make docs"
        assert plan["revision"] > plan["agentRevision"]

    def test_comment_rules(self) -> None:
        plan = _plan_with_two_steps()
        with pytest.raises(PlanError):
            add_comment(plan, "s1", "   ")
        with pytest.raises(PlanError):
            add_comment(plan, "missing", "hi")
        comment = add_comment(plan, "s1", "first")
        remove_comment(plan, "s1", comment["id"])
        assert plan["steps"][0]["comments"] == []
        read = add_comment(plan, "s1", "read me")
        apply_agent_update(plan, [{"id": "s1", "title": "x", "status": "in_progress"}])
        with pytest.raises(PlanError):
            remove_comment(plan, "s1", read["id"])

    def test_turn_task_sends_edits_and_comments_once(self) -> None:
        plan = _plan_with_two_steps()
        assert turn_task("Go", plan, plan_mode=False) == "Go"  # the agent wrote it: nothing new
        add_comment(plan, "s2", "Keep it short")
        task = turn_task("Go", plan, plan_mode=False)
        assert task.startswith("Go\n\n[Plan]")
        assert "Keep it short" in task and "s1: Add greeting" in task
        assert turn_task("Again", plan, plan_mode=False) == "Again"

    def test_plan_mode_adds_its_rules(self) -> None:
        task = turn_task("Plan the change", empty_plan(), plan_mode=True)
        assert task == f"Plan the change\n\n{PLAN_MODE_INSTRUCTIONS}"

    @pytest.mark.parametrize(
        "command",
        [
            "true # && make test",
            "true || make lint && make test",
            "echo '; make test",
            "exit 0; make test",
            "make test && true || true",
            "make\ntest",
        ],
    )
    def test_a_check_that_may_not_have_run_is_not_met(self, command: str) -> None:
        plan = empty_plan()
        apply_user_edit(plan, [{"title": "Test", "check": "make test"}])
        rows = record_checks(plan, [_entry(1, "run_shell", command, 0)], turn=1)
        assert rows[0]["result"] == CHECK_NOT_RUN

    def test_checks_met_failed_not_run_and_unproven(self) -> None:
        plan = _plan_with_two_steps()
        apply_user_edit(
            plan,
            [
                {"id": "s1", "title": "Add greeting", "check": "pytest -q tests/test_greet.py"},
                {"id": "s2", "title": "Update docs", "check": "make docs"},
                {"title": "Lint", "check": "ruff check ."},
                {"title": "Format", "check": "ruff format --check ."},
            ],
        )
        apply_agent_update(
            plan,
            [
                {"id": "s1", "title": "Add greeting", "status": "completed"},
                {"id": "s2", "title": "Update docs", "status": "completed"},
                {"id": "s3", "title": "Lint"},
                {"id": "s4", "title": "Format"},
            ],
        )
        entries = [
            _entry(1, "run_shell", "cd /workspace && pytest -q tests/test_greet.py", 1),
            _entry(2, "run_shell", "pytest -q  tests/test_greet.py", 0),
            _entry(3, "run_shell", "make docs", 2),
            _entry(4, "run_shell", "ruff check . && echo clean", 0),
        ]
        rows = {row["id"]: row for row in record_checks(plan, entries, turn=4)}
        assert rows["s1"]["result"] == CHECK_MET and not rows["s1"]["unproven"]
        assert rows["s2"]["result"] == CHECK_FAILED and rows["s2"]["unproven"]
        assert rows["s3"]["result"] == CHECK_MET  # first in an && chain counts
        assert not rows["s3"]["unproven"]
        assert rows["s4"]["result"] == CHECK_NOT_RUN
        assert plan["steps"][0]["lastCheck"] == {"result": CHECK_MET, "turn": 4, "exitCode": 0}

    def test_a_passing_check_may_write_to_stderr(self) -> None:
        # unittest prints its results there, and a result keeps stderr under "error".
        plan = _plan_with_two_steps()
        passed = _entry(1, "run_shell", "pytest -q tests/test_greet.py", 0)
        passed.data["result"]["error"] = "Ran 2 tests in 0.001s\n\nOK"
        assert record_checks(plan, [passed], turn=1)[0]["result"] == CHECK_MET
        passed.data["result"]["exit_code"] = 1
        assert record_checks(plan, [passed], turn=2)[0]["result"] == CHECK_FAILED


# --- Scripted-model run through the ACP bridge ------------------------------------------


class _QueueReader:
    def __init__(self) -> None:
        self._queue: asyncio.Queue[bytes] = asyncio.Queue()

    async def feed(self, obj: dict[str, Any]) -> None:
        await self._queue.put((json.dumps(obj) + "\n").encode("utf-8"))

    async def close(self) -> None:
        await self._queue.put(b"")

    async def readline(self) -> bytes:
        return await self._queue.get()


class _QueueWriter:
    def __init__(self) -> None:
        self.messages: asyncio.Queue[dict[str, Any]] = asyncio.Queue()
        self._buffer = bytearray()

    def write(self, data: bytes) -> None:
        self._buffer.extend(data)
        while b"\n" in self._buffer:
            line, _, rest = self._buffer.partition(b"\n")
            self._buffer = bytearray(rest)
            if line.strip():
                self.messages.put_nowait(json.loads(line))

    async def drain(self) -> None:
        await asyncio.sleep(0)

    def close(self) -> None:
        pass


class _RecordingTool(Tool):
    """A stand-in for write_file or run_shell that records its calls."""

    def __init__(self, name: str, calls: list[tuple[str, dict[str, Any]]]) -> None:
        self._name = name
        self._calls = calls

    @property
    def name(self) -> str:
        return self._name

    @property
    def description(self) -> str:
        return self._name

    @property
    def parameters(self) -> dict[str, Any]:
        return {"type": "object", "properties": {}}

    async def execute(self, arguments: dict[str, Any], sandbox: Any) -> ToolResult:
        del sandbox
        self._calls.append((self._name, arguments))
        return ToolResult(output="ok")


def _last_tool_text(messages: list[Message]) -> str:
    return next((m.content for m in reversed(messages) if m.role is Role.TOOL), "")


def _call(name: str, arguments: dict[str, Any], call_id: str) -> LLMResponse:
    return LLMResponse(
        content="",
        tool_calls=[ToolCall(id=call_id, name=name, arguments=arguments)],
        usage=TokenUsage(10, 5, 15),
        finish_reason="tool_calls",
    )


def _done(text: str) -> LLMResponse:
    return LLMResponse(
        content=text, tool_calls=[], usage=TokenUsage(10, 5, 15), finish_reason="stop"
    )


class _ScriptedPlanner:
    """Turn 1 writes the plan; turn 2 starts step 1 and acts on what update_plan returns."""

    def __init__(self, step_started: asyncio.Event, comment_posted: asyncio.Event) -> None:
        self.tasks: list[str] = []
        self._step_started = step_started
        self._comment_posted = comment_posted
        self._turn = 0
        self.target = ""

    def for_turn(self) -> AsyncMock:
        self._turn += 1
        script = self._turn1 if self._turn == 1 else self._turn2
        state = {"step": 0}
        llm = AsyncMock()

        async def _complete(messages: list[Message], **_kwargs: Any) -> LLMResponse:
            if state["step"] == 0:
                self.tasks.append([m.content for m in messages if m.role is Role.USER][-1])
            state["step"] += 1
            return await script(state["step"], messages)

        llm.complete.side_effect = _complete
        return llm

    async def _turn1(self, step: int, messages: list[Message]) -> LLMResponse:
        del messages
        if step == 1:
            steps = [
                {"title": "Write the greeting file", "check": "test -f out.txt"},
                {"title": "Summarize"},
            ]
            return _call("update_plan", {"steps": steps}, "p1")
        return _done("Plan: write the greeting file, then summarize.")

    async def _turn2(self, step: int, messages: list[Message]) -> LLMResponse:
        if step == 1:
            self._step_started.set()
            # The user comments while the turn is running, before step 1 starts.
            await self._comment_posted.wait()
            steps = [
                {"id": "s1", "title": "Write the greeting file", "status": "in_progress"},
                {"id": "s2", "title": "Summarize"},
            ]
            return _call("update_plan", {"steps": steps}, "p2")
        if step == 2:
            target = "hello.txt" if "hello.txt" in _last_tool_text(messages) else "greet.txt"
            self.target = target
            return _call("write_file", {"path": target, "content": "hi"}, "w1")
        if step == 3:
            return _call("run_shell", {"command": "test -f out.txt"}, "r1")
        if step == 4:
            steps = [
                {"id": "s1", "title": "Write the greeting file", "status": "completed"},
                {"id": "s2", "title": "Summarize", "status": "completed"},
            ]
            return _call("update_plan", {"steps": steps}, "p3")
        return _done(f"Wrote {self.target}.")


async def _until(writer: _QueueWriter, req_id: int) -> tuple[list[dict[str, Any]], dict[str, Any]]:
    seen: list[dict[str, Any]] = []
    while True:
        msg = await asyncio.wait_for(writer.messages.get(), timeout=10.0)
        if msg.get("id") == req_id:
            return seen, msg
        seen.append(msg)


async def _run_plan_then_execute(tmp_path: Path, comment: str | None) -> dict[str, Any]:
    repo = tmp_path / "repo"
    repo.mkdir()
    step_started, comment_posted = asyncio.Event(), asyncio.Event()
    planner = _ScriptedPlanner(step_started, comment_posted)
    calls: list[tuple[str, dict[str, Any]]] = []

    def _registry() -> ToolRegistry:
        reg = ToolRegistry()
        reg.register(_RecordingTool("write_file", calls))
        reg.register(_RecordingTool("run_shell", calls))
        return reg

    def _sandbox(_cfg: Any) -> AsyncMock:
        sb = AsyncMock()
        sb.exec.return_value = MagicMock(exit_code=0, stdout="", stderr="")
        sb.describe = MagicMock(return_value={"backend": "fake"})  # sync, like real sandboxes
        return sb

    cfg = ForgeConfig()
    cfg.agent.approval_mode = "auto"
    cfg.context.enabled = False
    server = ACPServer(
        config=cfg,
        approval_mode="auto",
        session_store=SessionStore(base_dir=tmp_path / "sessions"),
        sandbox_factory=_sandbox,
        provider_factory=lambda _p, _k: planner.for_turn(),
        tools_factory=_registry,
    )
    reader, writer = _QueueReader(), _QueueWriter()
    serve = asyncio.create_task(server.serve(reader, writer))
    await reader.feed({"jsonrpc": "2.0", "id": 1, "method": "initialize", "params": {}})
    await _until(writer, 1)
    await reader.feed(
        {"jsonrpc": "2.0", "id": 2, "method": "session/new", "params": {"cwd": str(repo)}}
    )
    _, created = await _until(writer, 2)
    sid = created["result"]["sessionId"]
    await reader.feed(
        {
            "jsonrpc": "2.0",
            "id": 3,
            "method": "session/set_mode",
            "params": {"sessionId": sid, "modeId": "plan"},
        }
    )
    await _until(writer, 3)
    prompt = {"type": "text", "text": "Add a greeting"}
    await reader.feed(
        {
            "jsonrpc": "2.0",
            "id": 4,
            "method": "session/prompt",
            "params": {"sessionId": sid, "prompt": [prompt]},
        }
    )
    planned, _ = await _until(writer, 4)
    plan_updates = [
        m["params"]["update"]
        for m in planned
        if m.get("params", {}).get("update", {}).get("sessionUpdate") == "plan"
    ]
    await reader.feed(
        {
            "jsonrpc": "2.0",
            "id": 5,
            "method": "session/set_mode",
            "params": {"sessionId": sid, "modeId": "code"},
        }
    )
    await _until(writer, 5)
    go = {"type": "text", "text": "Carry out the plan."}
    await reader.feed(
        {
            "jsonrpc": "2.0",
            "id": 6,
            "method": "session/prompt",
            "params": {"sessionId": sid, "prompt": [go]},
        }
    )
    await asyncio.wait_for(step_started.wait(), timeout=10.0)
    if comment is not None:
        await reader.feed(
            {
                "jsonrpc": "2.0",
                "id": 7,
                "method": "_agentforge/plan/comment",
                "params": {"sessionId": sid, "stepId": "s1", "text": comment},
            }
        )
    comment_posted.set()
    _, finished = await _until(writer, 6)
    await reader.feed(
        {"jsonrpc": "2.0", "id": 8, "method": "_agentforge/plan/get", "params": {"sessionId": sid}}
    )
    _, stored = await _until(writer, 8)
    await reader.close()
    await serve
    return {
        "calls": calls,
        "tasks": planner.tasks,
        "planUpdates": plan_updates,
        "receipt": finished["result"]["_meta"]["agentForge"]["receipt"],
        "plan": stored["result"]["plan"],
    }


class TestCommentSteersTheAgent:
    async def test_comment_on_a_step_changes_the_next_action(self, tmp_path: Path) -> None:
        result = await _run_plan_then_execute(tmp_path, "Write it to hello.txt, please")
        writes = [args["path"] for name, args in result["calls"] if name == "write_file"]
        assert writes == ["hello.txt"]
        # Plan mode told the model its rules; the plan reached the client with ids.
        assert PLAN_MODE_INSTRUCTIONS in result["tasks"][0]
        doc = result["planUpdates"][-1]["_meta"]["agentForge"]["plan"]
        assert [s["id"] for s in doc["steps"]] == ["s1", "s2"]
        # The comment is marked read; the check ran and passed, so the receipt says met.
        assert result["plan"]["steps"][0]["comments"][0]["delivered"] is True
        rows = result["receipt"]["plan"]
        assert rows == [
            {
                "id": "s1",
                "title": "Write the greeting file",
                "check": "test -f out.txt",
                "status": "completed",
                "result": CHECK_MET,
                "unproven": False,
            }
        ]

    async def test_without_a_comment_the_agent_follows_its_own_plan(self, tmp_path: Path) -> None:
        result = await _run_plan_then_execute(tmp_path, None)
        writes = [args["path"] for name, args in result["calls"] if name == "write_file"]
        assert writes == ["greet.txt"]
