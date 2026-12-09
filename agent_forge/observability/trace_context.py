"""W3C trace context for runs, without any OpenTelemetry dependency (#288).

Each run gets a span id derived from its run id, so a child run (a subagent or
a Super-Agent ticket) can name its parent span before any span is exported.
The parent comes from the run that is active in this task, or from the
``TRACEPARENT`` environment variable for an outside caller.
"""

from __future__ import annotations

import contextvars
import hashlib
import os
import re
from dataclasses import dataclass

_TRACEPARENT_RE = re.compile(r"^00-([0-9a-f]{32})-([0-9a-f]{16})-[0-9a-f]{2}$")


@dataclass(frozen=True)
class RunTrace:
    """Where a run sits in a distributed trace.

    Attributes:
        trace_id: 32 hex characters.
        span_id: The run's ``invoke_agent`` span id, 16 hex characters.
        parent_span_id: The caller's span id, or ``""`` for a root run.
    """

    trace_id: str
    span_id: str
    parent_span_id: str = ""

    @property
    def traceparent(self) -> str:
        """This run's span as a W3C ``traceparent`` header value."""
        return f"00-{self.trace_id}-{self.span_id}-01"

    def to_dict(self) -> dict[str, str]:
        """Serialize for the run journal."""
        return {
            "trace_id": self.trace_id,
            "span_id": self.span_id,
            "parent_span_id": self.parent_span_id,
        }


_ACTIVE: contextvars.ContextVar[RunTrace | None] = contextvars.ContextVar(
    "agent_forge_run_trace", default=None
)


def derive_id(seed: str, *, length: int) -> str:
    """Stable non-zero hex id of *length* characters from *seed*."""
    digest = hashlib.sha256(seed.encode("utf-8")).hexdigest()[:length]
    return digest if int(digest, 16) else "1".rjust(length, "0")


def parse_traceparent(value: str) -> tuple[str, str] | None:
    """Return ``(trace_id, span_id)`` from a W3C ``traceparent``, or ``None``."""
    match = _TRACEPARENT_RE.match(value.strip().lower())
    if match is None or not int(match.group(1), 16) or not int(match.group(2), 16):
        return None
    return match.group(1), match.group(2)


def trace_for_run(run_id: str) -> RunTrace:
    """Place *run_id* under the active run, ``TRACEPARENT``, or a new trace."""
    parent = _ACTIVE.get()
    span_id = derive_id(f"span:{run_id}", length=16)
    if parent is not None:
        return RunTrace(parent.trace_id, span_id, parent.span_id)
    outside = parse_traceparent(os.environ.get("TRACEPARENT", ""))
    if outside is not None:
        return RunTrace(outside[0], span_id, outside[1])
    return RunTrace(derive_id(f"trace:{run_id}", length=32), span_id)


def activate(trace: RunTrace) -> contextvars.Token[RunTrace | None]:
    """Make *trace* the parent of runs started from this task."""
    return _ACTIVE.set(trace)


def deactivate(token: contextvars.Token[RunTrace | None]) -> None:
    """Restore the previously active run trace."""
    _ACTIVE.reset(token)


def active_trace() -> RunTrace | None:
    """The run trace active in this task, if any."""
    return _ACTIVE.get()


__all__ = [
    "RunTrace",
    "activate",
    "active_trace",
    "deactivate",
    "derive_id",
    "parse_traceparent",
    "trace_for_run",
]
