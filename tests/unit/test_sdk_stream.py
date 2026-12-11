"""Tests for Agent.stream (#573)."""

from __future__ import annotations

import asyncio
import json
from typing import TYPE_CHECKING

import pytest

from agent_forge import Agent, LLMResponse
from agent_forge.stream import (
    RunFinished,
    RunStarted,
    TextDelta,
    ToolFinished,
    ToolStarted,
    Usage,
)
from agent_forge.testing import FolderSandbox, ScriptedModel, call, init_repo, reply

if TYPE_CHECKING:
    from pathlib import Path


@pytest.fixture(autouse=True)
def _isolated_home(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("HOME", str(tmp_path / "home"))
    monkeypatch.setenv("AGENT_FORGE_SKILLS_ENABLED", "false")


def _agent(model: ScriptedModel) -> Agent:
    return Agent(
        provider="anthropic",
        model="claude-haiku-5-5",
        api_key="unused",
        provider_factory=model.factory,
        sandbox_factory=FolderSandbox.factory,
        max_iterations=5,
    )


async def test_events_arrive_in_order_and_end_with_the_result(tmp_path: Path) -> None:
    repo = init_repo(tmp_path / "repo", {"notes.txt": "hello\n"})
    model = ScriptedModel([call("read_file", path="notes.txt"), reply("It says hello.")])

    events = [e async for e in _agent(model).stream("Read notes", repo=repo)]

    kinds = [e.kind for e in events]
    assert kinds[0] == "run_started"
    assert kinds[-1] == "run_finished"
    assert kinds.index("tool_started") < kinds.index("tool_finished")
    started = next(e for e in events if isinstance(e, ToolStarted))
    assert started.tool == "read_file"
    assert started.arguments == {"path": "notes.txt"}
    finished = next(e for e in events if isinstance(e, ToolFinished))
    assert finished.ok
    assert "hello" in finished.output
    assert any(isinstance(e, Usage) and e.total_tokens > 0 for e in events)
    text = "".join(e.text for e in events if isinstance(e, TextDelta))
    assert text == "It says hello."
    last = events[-1]
    assert isinstance(last, RunFinished)
    assert last.result is not None
    assert last.result.state == "completed"
    assert isinstance(events[0], RunStarted)
    assert events[0].model == "claude-haiku-5-5"
    assert {e.run_id for e in events} == {last.result.run_id}


async def test_events_serialize_to_json(tmp_path: Path) -> None:
    repo = init_repo(tmp_path / "repo", {"a.txt": "A"})
    model = ScriptedModel([call("read_file", path="a.txt"), reply("A")])
    lines = [json.dumps(e.to_dict()) async for e in _agent(model).stream("Read", repo=repo)]
    last = json.loads(lines[-1])
    assert last["kind"] == "run_finished"
    assert last["state"] == "completed"
    assert json.loads(lines[0])["kind"] == "run_started"


async def test_leaving_early_cancels_the_run(tmp_path: Path) -> None:
    repo = init_repo(tmp_path / "repo", {"a.txt": "A"})
    gate = asyncio.Event()

    async def slow(_messages: list) -> LLMResponse:  # type: ignore[type-arg]
        await gate.wait()  # never set: the run would hang without cancellation
        return LLMResponse(content="late", finish_reason="stop")

    model = ScriptedModel([call("read_file", path="a.txt"), slow])
    stream = _agent(model).stream("Read", repo=repo)
    seen = []
    async for event in stream:
        seen.append(event.kind)
        if event.kind == "tool_finished":
            break
    await asyncio.wait_for(stream.aclose(), timeout=5)
    assert "run_finished" not in seen


async def test_event_bus_argument_is_refused(tmp_path: Path) -> None:
    from agent_forge import EventBus

    model = ScriptedModel([reply("x")])
    with pytest.raises(TypeError, match="own event bus"):
        async for _ in _agent(model).stream("x", repo=tmp_path, event_bus=EventBus()):
            pass


async def test_stream_supports_typed_results_and_scratch_runs() -> None:
    model = ScriptedModel([call("submit_result", result=["a", "b"]), reply("ok")])
    events = [e async for e in _agent(model).stream("List", output_type=list[str])]
    last = events[-1]
    assert isinstance(last, RunFinished)
    assert last.result is not None
    assert last.result.output == ["a", "b"]
