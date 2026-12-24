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


class KeptOutput:
    """The last output of a running command, for when it is stopped before it returns."""

    def __init__(self) -> None:
        self._printed: list[str] = []
        self._size = 0

    @contextlib.contextmanager
    def collecting(self) -> Iterator[None]:
        """Keep the output of commands run in this context; the current sink gets it too."""
        outer = current_sink()

        def _add(text: str) -> None:
            self._add(text)
            if outer is not None:
                outer(text)

        with streaming(_add):
            yield

    def _add(self, text: str) -> None:
        self._printed.append(text)
        self._size += len(text)
        while len(self._printed) > 1 and self._size - len(self._printed[0]) >= _KEPT_CHARS:
            self._size -= len(self._printed.pop(0))

    def text(self) -> str:
        """What was printed, at most the last 50,000 characters."""
        return "".join(self._printed)[-_KEPT_CHARS:]


async def exec_keeping_output(
    sandbox: Sandbox, command: str, *, timeout_seconds: int
) -> ExecResult:
    """Run *command*; when it hits the time limit, keep what it printed before.

    Backends return nothing but the timeout for a command they had to stop.
    Its last output says where it stood, so this puts it in ``stdout``.
    """
    kept = KeptOutput()
    with kept.collecting():
        result = await sandbox.exec(command, timeout_seconds=timeout_seconds)
    if result.exit_code == TIMEOUT_EXIT_CODE and not result.stdout and kept.text():
        return replace(result, stdout=kept.text())
    return result


def threadsafe_sink(sink: OutputSink, loop: asyncio.AbstractEventLoop) -> OutputSink:
    """Wrap ``sink`` so a worker thread can call it; chunks run on ``loop``.

    Chunks that arrive after the loop closed are dropped.
    """

    def _push(text: str) -> None:
        with contextlib.suppress(RuntimeError):
            loop.call_soon_threadsafe(sink, text)

    return _push
