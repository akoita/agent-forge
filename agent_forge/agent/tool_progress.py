"""How far a running tool call is: time spent, time limit, output and downloads.

A command that prints nothing looks the same whether it works or hangs. This
module turns what the harness can see from outside, for any program, into one
sentence that every interface shows and the Super-Agent reads.
"""

from __future__ import annotations

import asyncio
import re
import time
from typing import TYPE_CHECKING, Any

from agent_forge.sandbox.base import mask_secrets

if TYPE_CHECKING:
    from collections.abc import Awaitable, Callable

    from agent_forge.sandbox.base import Sandbox

PROGRESS_INTERVAL_S = 2.0
"""How often a running call reports its progress."""

QUIET_AFTER_S = 60.0
"""Without output or network data for this long, a command may be stuck."""

_ARRIVING_S = 10.0
_KEPT_CHARS = 8_000
_TAIL_CHARS = 1_500
_TAIL_LINES = 12
_ESCAPES = re.compile(r"\x1b(?:\[[0-?]*[ -/]*[@-~]|\][^\x07\x1b]*(?:\x07|\x1b\\)|[@-Z\\-_])")


def format_duration(seconds: float) -> str:
    """``45s``, ``2m 10s`` or ``1h 5m``."""
    total = max(0, int(seconds))
    if total < 60:
        return f"{total}s"
    if total < 3600:
        return f"{total // 60}m {total % 60}s" if total % 60 else f"{total // 60}m"
    return f"{total // 3600}h {total % 3600 // 60}m"


def _format_bytes(count: int) -> str:
    if count < 1_000_000:
        return f"{max(1, count // 1000)} KB"
    return f"{count / 1_000_000:.1f} MB"


def _network(sandbox: Sandbox | None) -> dict[str, float]:
    reader = getattr(sandbox, "network_activity", None)
    found = reader() if callable(reader) else None
    return found if isinstance(found, dict) else {}


def _secrets(sandbox: Sandbox | None) -> tuple[str, ...]:
    reader = getattr(sandbox, "secret_values", None)
    values = reader() if callable(reader) else ()
    if not isinstance(values, (tuple, list)):
        return ()
    return tuple(v for v in values if isinstance(v, str) and v)


class ToolProgress:
    """Follows one running tool call.

    Args:
        sandbox: Where the call runs; its network counters are read from now on.
        limit_seconds: When the harness stops the call, if it does.
    """

    def __init__(self, sandbox: Sandbox | None = None, limit_seconds: float | None = None) -> None:
        self._sandbox = sandbox
        self._limit = limit_seconds
        self._started = time.monotonic()
        self._output = ""
        self._output_at: float | None = None
        self._received_before = int(_network(sandbox).get("received_bytes", 0))

    def add_output(self, text: str) -> None:
        """Record output the call just printed."""
        self._output = (self._output + text)[-_KEPT_CHARS:]
        self._output_at = time.monotonic()

    def snapshot(self) -> dict[str, Any]:
        """The call's progress now, JSON-safe and with the sandbox's secrets masked."""
        now = time.monotonic()
        network = _network(self._sandbox)
        elapsed = now - self._started
        data_age = network.get("idle_seconds")
        # Data from before this call says nothing about it.
        if data_age is not None and data_age > elapsed:
            data_age = None
        return {
            "elapsed_seconds": round(elapsed, 1),
            "limit_seconds": self._limit,
            "output_tail": _tail(mask_secrets(self._output, _secrets(self._sandbox))),
            "output_idle_seconds": (
                None if self._output_at is None else round(now - self._output_at, 1)
            ),
            "received_bytes": max(0, int(network.get("received_bytes", 0)) - self._received_before),
            "open_connections": int(network.get("open_connections", 0)),
            "network_idle_seconds": None if data_age is None else round(data_age, 1),
        }


def _tail(text: str) -> str:
    """The last lines of *text* as a terminal would show them."""
    plain = _ESCAPES.sub("", text).replace("\r\n", "\n")
    # A progress bar redraws its line with a carriage return: keep the last drawing.
    lines = [line.rstrip("\r").rsplit("\r", 1)[-1] for line in plain.split("\n")]
    shown = [line for line in lines if line.strip()][-_TAIL_LINES:]
    return "\n".join(shown)[-_TAIL_CHARS:]


async def report_progress(
    send: Callable[[dict[str, Any]], Awaitable[None]], progress: ToolProgress
) -> None:
    """Send a snapshot now and every :data:`PROGRESS_INTERVAL_S`, until cancelled."""
    while True:
        await send(progress.snapshot())
        await asyncio.sleep(PROGRESS_INTERVAL_S)


def describe_progress(progress: dict[str, Any], *, age_seconds: float = 0.0) -> str:
    """One or two sentences on a :meth:`ToolProgress.snapshot` taken *age_seconds* ago."""
    elapsed = float(progress.get("elapsed_seconds") or 0) + age_seconds
    limit = progress.get("limit_seconds")
    text = f"Running for {format_duration(elapsed)}"
    if limit:
        text += f", stops by itself at {format_duration(float(limit))}"
    parts = [text + "."]

    idles = [progress.get("output_idle_seconds"), progress.get("network_idle_seconds")]
    known = [float(idle) + age_seconds for idle in idles if idle is not None]
    quiet = min(known, default=elapsed)
    received = int(progress.get("received_bytes") or 0)
    if received:
        network_idle = progress.get("network_idle_seconds")
        arriving = (
            network_idle is not None
            and float(network_idle) + age_seconds < _ARRIVING_S
            and progress.get("open_connections")
        )
        parts.append(
            f"{_format_bytes(received)} downloaded{', still arriving' if arriving else ''}."
        )
    if quiet >= QUIET_AFTER_S:
        parts.append(
            f"No output or network data for {format_duration(quiet)}: "
            "it may be stuck, or working silently."
        )
    return " ".join(parts)
