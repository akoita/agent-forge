"""Live output of running tools: sink plumbing, batching, call pairing, journal."""

from __future__ import annotations

import asyncio
import sys
from datetime import UTC, datetime
from types import SimpleNamespace
from typing import Any

import pytest

from agent_forge.acp.server import _ToolCallIds
from agent_forge.agent import tool_execution as core
from agent_forge.orchestration.event_stream import JournalEventSink
from agent_forge.orchestration.events import Event, EventBus, EventType
from agent_forge.sandbox import output_stream
from agent_forge.sandbox.bwrap import _read_streaming


def test_streaming_sets_and_restores_the_sink() -> None:
    seen: list[str] = []
    assert output_stream.current_sink() is None
    with output_stream.streaming(seen.append):
        sink = output_stream.current_sink()
        assert sink is not None
        sink("a")
    assert output_stream.current_sink() is None
    assert seen == ["a"]


async def _collect_output(bus: EventBus) -> list[dict[str, Any]]:
    events: list[dict[str, Any]] = []

    async def _on(event: Event) -> None:
        events.append(dict(event.data))

    await bus.subscribe(EventType.TOOL_OUTPUT, _on)
    return events


@pytest.mark.asyncio
async def test_live_output_is_batched_and_flushed_before_exit() -> None:
    bus = EventBus()
    events = await _collect_output(bus)
    call = SimpleNamespace(name="run_shell", id="tc-1")
    async with core._live_tool_output(bus, "run-1", call):
        sink = output_stream.current_sink()
        assert sink is not None
        sink("one\n")
        sink("two\n")
    assert events == [{"tool_name": "run_shell", "tool_call_id": "tc-1", "delta": "one\ntwo\n"}]


@pytest.mark.asyncio
async def test_live_output_stops_at_the_cap(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(core, "_LIVE_OUTPUT_MAX_CHARS", 10)
    bus = EventBus()
    events = await _collect_output(bus)
    async with core._live_tool_output(bus, "run-1", SimpleNamespace(name="run_shell", id="x")):
        sink = output_stream.current_sink()
        assert sink is not None
        sink("0123456789abcdef")
        sink("never shown")
    text = "".join(e["delta"] for e in events)
    assert text.startswith("0123456789\n")
    assert "live output capped" in text
    assert "never shown" not in text


def _event(etype: EventType, **data: Any) -> Event:
    return Event(type=etype, run_id="r", timestamp=datetime.now(UTC), data=data)


def test_parallel_calls_of_one_tool_keep_their_own_card() -> None:
    ids = _ToolCallIds()
    first = ids.resolve(_event(EventType.TOOL_CALLED, tool_name="run_shell", tool_call_id="a"), 1)
    second = ids.resolve(_event(EventType.TOOL_CALLED, tool_name="run_shell", tool_call_id="b"), 2)
    assert first != second
    out_b = _event(EventType.TOOL_OUTPUT, tool_name="run_shell", tool_call_id="b", delta="x")
    assert ids.resolve(out_b, 3) == second
    done_b = _event(EventType.TOOL_COMPLETED, tool_name="run_shell", tool_call_id="b")
    assert ids.resolve(done_b, 4) == second
    # Events without the agent's id fall back to the oldest open call of that tool.
    assert ids.resolve(_event(EventType.TOOL_COMPLETED, tool_name="run_shell"), 5) == first
    assert ids.resolve(_event(EventType.ITERATION_STARTED, tool_name="run_shell"), 6) is None


@pytest.mark.asyncio
async def test_bwrap_reader_passes_chunks_as_they_arrive() -> None:
    script = (
        "import sys,time;print('first',flush=True);time.sleep(0.3);print('late',file=sys.stderr)"
    )
    process = await asyncio.create_subprocess_exec(
        sys.executable,
        "-c",
        script,
        stdout=asyncio.subprocess.PIPE,
        stderr=asyncio.subprocess.PIPE,
    )
    seen: list[str] = []
    first_seen_while_running: list[bool] = []

    def _sink(text: str) -> None:
        seen.append(text)
        if not first_seen_while_running:
            first_seen_while_running.append(process.returncode is None)

    stdout, stderr = await _read_streaming(process, _sink)
    assert stdout == b"first\n"
    assert stderr == b"late\n"
    assert "".join(seen) == "first\nlate\n"
    assert first_seen_while_running == [True]


@pytest.mark.asyncio
async def test_run_journal_skips_live_output(tmp_path: Any) -> None:
    bus = EventBus()
    sink = JournalEventSink(base_dir=tmp_path)
    await sink.attach(bus)
    await bus.publish(_event(EventType.TOOL_OUTPUT, tool_name="run_shell", delta="x"))
    await bus.publish(_event(EventType.TOOL_COMPLETED, tool_name="run_shell", output="x"))
    stream = (tmp_path / "r" / "stream.jsonl").read_text(encoding="utf-8")
    assert "tool.output" not in stream
    assert "tool.completed" in stream


def test_tool_call_ids_differ_between_turns() -> None:
    """A later turn's first call must not update the first turn's card."""
    event = _event(EventType.TOOL_CALLED, tool_name="read_file", tool_call_id="a")
    first, second = _ToolCallIds().resolve(event, 3), _ToolCallIds().resolve(event, 3)
    assert first and second
    assert first != second
