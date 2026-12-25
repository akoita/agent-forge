"""Stop ends a running tool call and keeps what it printed (#901)."""

from __future__ import annotations

import asyncio
import os
import signal
import time
from typing import TYPE_CHECKING, Any

import pytest

from agent_forge.agent.budget import CancellationToken, stop_on_cancel
from agent_forge.agent.chat_stop import ctrl_c_stops_the_turn
from agent_forge.agent.core import react_loop
from agent_forge.agent.models import AgentConfig, AgentRun, RunState
from agent_forge.agent.open_calls import UNFINISHED_STEP_TEXT
from agent_forge.agent.session import DevSession, SessionStore
from agent_forge.llm.base import Message, Role, ToolCall
from agent_forge.sandbox.base import ExecResult, Sandbox, SandboxConfig
from agent_forge.sandbox.output_stream import current_sink
from agent_forge.testing import ScriptedModel, call, calls, reply
from agent_forge.tools import create_default_registry
from agent_forge.tools.base import Tool, ToolRegistry, ToolResult

if TYPE_CHECKING:
    from pathlib import Path

    from agent_forge.agent.verification import VerificationResult


class _HangingSandbox(Sandbox):
    """Prints one line, then never returns; remembers whether it was cut off."""

    def __init__(self) -> None:
        self.running = asyncio.Event()
        self.cut_off = 0

    async def start(self, repo_path: str, config: SandboxConfig | None = None) -> None: ...

    async def exec(self, command: str, *, timeout_seconds: int = 30) -> ExecResult:
        sink = current_sink()
        if sink is not None:
            sink("compiling 1 of 90\n")
        self.running.set()
        try:
            await asyncio.sleep(3600)
        except asyncio.CancelledError:
            self.cut_off += 1
            raise
        raise AssertionError("unreachable")

    async def read_file(self, path: str) -> str:
        return ""

    async def write_file(self, path: str, content: str) -> None: ...

    async def stop(self) -> None: ...

    async def is_alive(self) -> bool:
        return True


class _SlowWrite(Tool):
    """Takes a moment and must not be cut off halfway."""

    name = "slow_write"
    description = "Write slowly."
    parameters: dict[str, Any] = {"type": "object", "properties": {}}  # noqa: RUF012
    stop_grace_seconds = 5.0

    def __init__(self) -> None:
        self.running = asyncio.Event()

    async def execute(self, arguments: dict[str, Any], sandbox: Sandbox) -> ToolResult:
        self.running.set()
        await asyncio.sleep(0.2)
        return ToolResult(output="written")


def _run(tmp_path: Path) -> AgentRun:
    return AgentRun(task="build", repo_path=str(tmp_path), config=AgentConfig())


async def _stop_when(event: asyncio.Event, token: CancellationToken) -> None:
    await asyncio.wait_for(event.wait(), timeout=5)
    token.cancel("Stopped at your request.")


@pytest.mark.asyncio
async def test_stop_ends_the_command_and_records_its_output(tmp_path: Path) -> None:
    sandbox, token, run = _HangingSandbox(), CancellationToken(), _run(tmp_path)
    model = ScriptedModel([call("run_shell", command="make"), reply("never reached")])

    began = time.monotonic()
    await asyncio.gather(
        react_loop(run, model, create_default_registry(), sandbox, cancellation_token=token),
        _stop_when(sandbox.running, token),
    )

    assert time.monotonic() - began < 3
    assert sandbox.cut_off == 1
    assert run.state is RunState.CANCELLED
    assert run.messages[-1].is_error
    assert "compiling 1 of 90" in run.messages[-1].content
    assert "Stopped before it finished" in run.messages[-1].content


@pytest.mark.asyncio
async def test_stop_lets_a_write_finish(tmp_path: Path) -> None:
    token, run, tool = CancellationToken(), _run(tmp_path), _SlowWrite()
    tools = ToolRegistry()
    tools.register(tool)
    model = ScriptedModel([call("slow_write"), reply("never reached")])

    await asyncio.gather(
        react_loop(run, model, tools, _HangingSandbox(), cancellation_token=token),
        _stop_when(tool.running, token),
    )

    assert run.state is RunState.CANCELLED
    assert run.messages[-1].content == "written"


@pytest.mark.asyncio
async def test_stop_ends_the_final_check(tmp_path: Path) -> None:
    token, run, checking = CancellationToken(), _run(tmp_path), asyncio.Event()

    async def verify() -> VerificationResult:
        checking.set()
        await asyncio.sleep(3600)
        raise AssertionError("unreachable")

    await asyncio.gather(
        react_loop(
            run,
            ScriptedModel([reply("Done.")]),
            create_default_registry(),
            _HangingSandbox(),
            verify=verify,
            cancellation_token=token,
        ),
        _stop_when(checking, token),
    )

    assert run.state is RunState.CANCELLED


@pytest.mark.asyncio
async def test_the_next_message_has_a_result_for_every_call(tmp_path: Path) -> None:
    """Providers refuse a conversation with an unanswered tool call."""
    sandbox, token, run = _HangingSandbox(), CancellationToken(), _run(tmp_path)
    model = ScriptedModel(
        [calls(call("run_shell", command="make"), call("run_shell", command="make test"))]
    )
    await asyncio.gather(
        react_loop(run, model, create_default_registry(), sandbox, cancellation_token=token),
        _stop_when(sandbox.running, token),
    )

    session = DevSession(repo_path=str(tmp_path))
    session.record_turn(prompt="build", run=run)

    asked = [c.id for m in session.messages for c in m.tool_calls or ()]
    answered = [m.tool_call_id for m in session.messages if m.role is Role.TOOL]
    assert len(asked) == 2
    assert answered == asked
    assert session.messages[-1].content == UNFINISHED_STEP_TEXT
    assert session.turns[0].message_end_index == len(session.messages)


def test_a_session_saved_with_an_open_call_is_repaired(tmp_path: Path) -> None:
    session = DevSession(repo_path=str(tmp_path))
    open_call = ToolCall(id="c1", name="run_shell", arguments={"command": "make"})
    first = _run(tmp_path)
    first.messages = [
        Message(role=Role.USER, content="one"),
        Message(role=Role.ASSISTANT, content="", tool_calls=[open_call]),
    ]
    session.record_turn(prompt="one", run=first)
    session.messages.pop()  # as versions before this one saved it
    session.turns[0].message_end_index = 2
    second = _run(tmp_path)
    second.messages = [*session.messages, Message(role=Role.USER, content="two")]
    session.messages = second.messages
    session.turns.append(type(session.turns[0]).from_dict(session.turns[0].to_dict()))
    session.turns[1].message_start_index, session.turns[1].message_end_index = 2, 3

    run = session.prepare_next_run("three", config=AgentConfig())

    assert [m.role.value for m in run.messages] == ["user", "assistant", "tool", "user", "user"]
    ranges = [(t.message_start_index, t.message_end_index) for t in session.turns]
    assert ranges == [(0, 3), (3, 4)]


@pytest.mark.asyncio
async def test_cancelling_a_worker_stops_its_run_through_the_token(tmp_path: Path) -> None:
    sandbox, run = _HangingSandbox(), _run(tmp_path)
    model = ScriptedModel([call("run_shell", command="make")])
    worker = asyncio.create_task(
        stop_on_cancel(
            lambda token: react_loop(
                run, model, create_default_registry(), sandbox, cancellation_token=token
            ),
            "The thread was stopped",
        )
    )
    await asyncio.wait_for(sandbox.running.wait(), timeout=5)

    worker.cancel()
    with pytest.raises(asyncio.CancelledError):
        await worker

    assert run.state is RunState.CANCELLED
    assert "compiling 1 of 90" in run.messages[-1].content


@pytest.mark.asyncio
async def test_ctrl_c_stops_the_turn_and_a_second_one_is_passed_on() -> None:
    passed_on: list[int] = []
    shown: list[str] = []
    before = signal.signal(signal.SIGINT, lambda signum, _frame: passed_on.append(signum))
    try:
        with ctrl_c_stops_the_turn(shown.append) as token:
            os.kill(os.getpid(), signal.SIGINT)
            await asyncio.sleep(0.05)
            assert token.is_cancelled
            assert "Ctrl+C again" in shown[0]
            assert passed_on == []
            os.kill(os.getpid(), signal.SIGINT)
            await asyncio.sleep(0.05)
        assert passed_on == [signal.SIGINT]
        os.kill(os.getpid(), signal.SIGINT)
        assert len(passed_on) == 2
    finally:
        signal.signal(signal.SIGINT, before)


@pytest.mark.asyncio
async def test_the_terminal_chat_goes_on_after_ctrl_c(tmp_path: Path) -> None:
    from agent_forge.agent.chat import ChatSessionRuntime, run_chat_repl
    from agent_forge.config import ForgeConfig

    sandbox = _HangingSandbox()
    model = ScriptedModel([call("run_shell", command="make"), reply("Hello again.")])
    session = DevSession(repo_path=str(tmp_path))
    runtime = ChatSessionRuntime(
        ForgeConfig(),
        session,
        SessionStore(base_dir=tmp_path / "sessions"),
        sandbox_factory=lambda _cfg: sandbox,
        provider_factory=lambda *_args: model,
        api_key_resolver=lambda *_args: "unused",
    )
    typed = iter(["build it", "are you there?", "/exit"])
    shown: list[str] = []

    async def press_ctrl_c() -> None:
        await asyncio.wait_for(sandbox.running.wait(), timeout=10)
        os.kill(os.getpid(), signal.SIGINT)

    pressed = asyncio.create_task(press_ctrl_c())
    await run_chat_repl(
        runtime,
        input_fn=lambda _prompt: next(typed),
        output_fn=shown.append,
        history_path=tmp_path / "history",
    )
    await pressed

    assert any("[stopped]" in line for line in shown)
    assert "Hello again." in shown
    assert [t.state for t in session.turns] == ["cancelled", "completed"]
