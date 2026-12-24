"""Ctrl+C in the terminal chat: stop the turn, keep the conversation."""

from __future__ import annotations

import asyncio
import contextlib
import signal
import threading
from typing import TYPE_CHECKING, Any

from agent_forge.agent.budget import CancellationToken

if TYPE_CHECKING:
    from collections.abc import Callable, Iterator

STOPPED_TEXT = "[stopped] Files changed before that stay changed; /undo takes them back."
_STOPPING_TEXT = "  Stopping. Press Ctrl+C again to leave the chat."


@contextlib.contextmanager
def ctrl_c_stops_the_turn(notify: Callable[[str], None]) -> Iterator[CancellationToken]:
    """Yield the turn's token; the first Ctrl+C cancels it, the second acts as before.

    While a question waits for an answer, the turn stops once it is answered:
    a line being read from the terminal cannot be taken back.
    """
    token = CancellationToken()
    if threading.current_thread() is not threading.main_thread():
        yield token  # only the main thread may handle signals
        return
    loop = asyncio.get_running_loop()
    previous = signal.getsignal(signal.SIGINT)

    def _on_ctrl_c(signum: int, frame: Any) -> None:
        if token.is_stop_requested:
            if callable(previous):
                previous(signum, frame)
            return
        token.cancel("Stopped at your request.")
        loop.call_soon_threadsafe(notify, _STOPPING_TEXT)

    signal.signal(signal.SIGINT, _on_ctrl_c)
    try:
        yield token
    finally:
        signal.signal(signal.SIGINT, previous)
