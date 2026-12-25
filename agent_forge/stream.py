"""Stream a run's events (#573).

:meth:`agent_forge.Agent.stream` yields these small, frozen events while a run
works, ending with :class:`RunFinished`. They are a view over the run's
:class:`~agent_forge.orchestration.events.EventBus` (ADR-050); each has
``to_dict()`` for JSON transports such as server-sent events.
"""

from __future__ import annotations

import asyncio
import contextlib
from dataclasses import asdict, dataclass, field
from typing import TYPE_CHECKING, Any

from agent_forge.orchestration.events import Event, EventBus, EventType

if TYPE_CHECKING:
    from collections.abc import AsyncIterator, Awaitable, Callable

    from agent_forge.sdk import RunResult

__all__ = [
    "Progress",
    "RunFinished",
    "RunStarted",
    "StreamEvent",
    "TextDelta",
    "ToolFinished",
    "ToolStarted",
    "Usage",
]


@dataclass(frozen=True)
class StreamEvent:
    """Base class of every streamed event."""

    run_id: str

    @property
    def kind(self) -> str:
        """Event name, such as ``tool_started``."""
        return _KINDS[type(self)]

    def to_dict(self) -> dict[str, Any]:
        """JSON-ready form with a ``kind`` field."""
        return {"kind": self.kind, **asdict(self)}


@dataclass(frozen=True)
class RunStarted(StreamEvent):
    """The run started."""

    task: str = ""
    model: str = ""


@dataclass(frozen=True)
class TextDelta(StreamEvent):
    """A piece of the model's reply, as it is written."""

    text: str = ""


@dataclass(frozen=True)
class Progress(StreamEvent):
    """A short progress note the model wrote between tool calls."""

    text: str = ""


@dataclass(frozen=True)
class ToolStarted(StreamEvent):
    """The agent called a tool."""

    tool: str = ""
    call_id: str = ""
    arguments: dict[str, Any] = field(default_factory=dict)


@dataclass(frozen=True)
class ToolFinished(StreamEvent):
    """A tool call returned."""

    tool: str = ""
    call_id: str = ""
    output: str = ""
    error: str | None = None
    exit_code: int = 0
    duration_ms: int = 0

    @property
    def ok(self) -> bool:
        """Whether the tool succeeded."""
        return self.exit_code == 0


@dataclass(frozen=True)
class Usage(StreamEvent):
    """Run totals after a model call."""

    total_tokens: int = 0
    cost_usd: float = 0.0


@dataclass(frozen=True)
class RunFinished(StreamEvent):
    """The run ended. Always the last event."""

    result: RunResult | None = None

    def to_dict(self) -> dict[str, Any]:
        """JSON-ready summary of the result (not the full run)."""
        r = self.result
        summary: dict[str, Any] = {"kind": self.kind, "run_id": self.run_id}
        if r is not None:
            summary.update(
                state=r.state,
                verified=r.verified,
                message=r.message,
                error=r.error,
                iterations=r.iterations,
                total_tokens=r.total_tokens,
            )
        return summary


_KINDS: dict[type, str] = {
    RunStarted: "run_started",
    TextDelta: "text_delta",
    Progress: "progress",
    ToolStarted: "tool_started",
    ToolFinished: "tool_finished",
    Usage: "usage",
    RunFinished: "run_finished",
}


def _int(value: Any) -> int:
    return value if isinstance(value, int) and not isinstance(value, bool) else 0


def to_stream_event(event: Event) -> StreamEvent | None:
    """Translate a bus event, or ``None`` for events the stream does not show."""
    data = event.data
    rid = event.run_id
    match event.type:
        case EventType.RUN_STARTED:
            return RunStarted(rid, task=str(data.get("task", "")), model=str(data.get("model", "")))
        case EventType.ASSISTANT_DELTA:
            return TextDelta(rid, text=str(data.get("delta", "")))
        case EventType.ASSISTANT_PROGRESS:
            return Progress(rid, text=str(data.get("text", "")))
        case EventType.PROTECTED_FILES_STUCK:
            return Progress(rid, text=str(data.get("text", "")))
        case EventType.TOOL_CALLED:
            args = data.get("arguments")
            return ToolStarted(
                rid,
                tool=str(data.get("tool_name", "")),
                call_id=str(data.get("tool_call_id", "")),
                arguments=dict(args) if isinstance(args, dict) else {},
            )
        case EventType.TOOL_COMPLETED:
            error = data.get("error")
            return ToolFinished(
                rid,
                tool=str(data.get("tool_name", "")),
                call_id=str(data.get("tool_call_id", "")),
                output=str(data.get("output") or ""),
                error=str(error) if error else None,
                exit_code=_int(data.get("exit_code")),
                duration_ms=_int(data.get("duration_ms")),
            )
        case EventType.TOKEN_USAGE:
            raw = data.get("run")
            meter: dict[str, Any] = raw if isinstance(raw, dict) else {}
            cost = meter.get("cost_usd", 0.0)
            return Usage(
                rid,
                total_tokens=_int(meter.get("total_tokens", data.get("total_tokens"))),
                cost_usd=float(cost) if isinstance(cost, (int, float)) else 0.0,
            )
    return None


_STREAMED = (
    EventType.RUN_STARTED,
    EventType.ASSISTANT_DELTA,
    EventType.ASSISTANT_PROGRESS,
    EventType.PROTECTED_FILES_STUCK,
    EventType.TOOL_CALLED,
    EventType.TOOL_COMPLETED,
    EventType.TOKEN_USAGE,
)


async def stream_run(
    start: Callable[[EventBus], Awaitable[RunResult]],
) -> AsyncIterator[StreamEvent]:
    """Run ``start(bus)`` and yield its events, then :class:`RunFinished`.

    Closing the iterator early cancels the run.
    """
    bus = EventBus()
    queue: asyncio.Queue[StreamEvent] = asyncio.Queue()

    async def _forward(event: Event) -> None:
        translated = to_stream_event(event)
        if translated is not None:
            queue.put_nowait(translated)

    for event_type in _STREAMED:
        await bus.subscribe(event_type, _forward)
    task = asyncio.ensure_future(start(bus))
    try:
        while True:
            getter = asyncio.ensure_future(queue.get())
            done, _ = await asyncio.wait({getter, task}, return_when=asyncio.FIRST_COMPLETED)
            if getter in done:
                yield getter.result()
                continue
            getter.cancel()
            break
        while not queue.empty():
            yield queue.get_nowait()
        result = task.result()
        yield RunFinished(result.run_id, result=result)
    finally:
        if not task.done():
            task.cancel()
            with contextlib.suppress(asyncio.CancelledError, Exception):
                await task
