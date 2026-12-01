"""Live output of the command a tool is running.

A tool that streams its output (``run_shell``) runs inside :func:`streaming`.
While that context is active, sandbox backends hand each chunk of stdout and
stderr to the sink as it arrives, on the event loop. Without a sink, backends
collect the output and return it at the end, as before.

The sink only observes output. The tool result still carries the full,
capped output that the model reads.
"""

from __future__ import annotations

import contextlib
from collections.abc import Callable, Iterator
from contextvars import ContextVar
from typing import TYPE_CHECKING

if TYPE_CHECKING:
    import asyncio

OutputSink = Callable[[str], None]

_SINK: ContextVar[OutputSink | None] = ContextVar("agent_forge_output_sink", default=None)


def current_sink() -> OutputSink | None:
    """Return the sink of the running tool call, or ``None`` when nobody listens."""
    return _SINK.get()


@contextlib.contextmanager
def streaming(sink: OutputSink) -> Iterator[None]:
    """Send output of commands run in this context to ``sink``."""
    token = _SINK.set(sink)
    try:
        yield
    finally:
        _SINK.reset(token)


def threadsafe_sink(sink: OutputSink, loop: asyncio.AbstractEventLoop) -> OutputSink:
    """Wrap ``sink`` so a worker thread can call it; chunks run on ``loop``.

    Chunks that arrive after the loop closed are dropped.
    """

    def _push(text: str) -> None:
        with contextlib.suppress(RuntimeError):
            loop.call_soon_threadsafe(sink, text)

    return _push
