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
from dataclasses import replace
from typing import TYPE_CHECKING

if TYPE_CHECKING:
    import asyncio

    from agent_forge.sandbox.base import ExecResult, Sandbox

OutputSink = Callable[[str], None]

TIMEOUT_EXIT_CODE = 124
"""Exit code every backend returns for a command it stopped at the time limit."""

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


_KEPT_CHARS = 50_000


async def exec_keeping_output(
    sandbox: Sandbox, command: str, *, timeout_seconds: int
) -> ExecResult:
    """Run *command*; when it hits the time limit, keep what it printed before.

    Backends return nothing but the timeout for a command they had to stop.
    Its last output says where it stood, so this puts it in ``stdout``.
    """
    outer = current_sink()
    printed: list[str] = []
    size = 0

    def _keep(text: str) -> None:
        nonlocal size
        printed.append(text)
        size += len(text)
        while len(printed) > 1 and size - len(printed[0]) >= _KEPT_CHARS:
            size -= len(printed.pop(0))
        if outer is not None:
            outer(text)

    with streaming(_keep):
        result = await sandbox.exec(command, timeout_seconds=timeout_seconds)
    if result.exit_code == TIMEOUT_EXIT_CODE and not result.stdout and printed:
        return replace(result, stdout="".join(printed)[-_KEPT_CHARS:])
    return result


def threadsafe_sink(sink: OutputSink, loop: asyncio.AbstractEventLoop) -> OutputSink:
    """Wrap ``sink`` so a worker thread can call it; chunks run on ``loop``.

    Chunks that arrive after the loop closed are dropped.
    """

    def _push(text: str) -> None:
        with contextlib.suppress(RuntimeError):
            loop.call_soon_threadsafe(sink, text)

    return _push
