"""Ask more once a session has read text from outside the project.

A web page, the answer of a connected service or the output of a command that
had network access can carry instructions. From then on, a request that would
send data out goes to a person, whatever the access level, the approval mode or
an earlier "always allow" would have allowed.

The mark is kept on the run and on its session, and is never cleared.
"""

from __future__ import annotations

from contextlib import contextmanager
from contextvars import ContextVar
from typing import TYPE_CHECKING, Any

if TYPE_CHECKING:
    from collections.abc import Iterator

    from agent_forge.agent.models import AgentRun
    from agent_forge.agent.session import DevSession

#: Session metadata key. The landing rules read it too.
METADATA_KEY = "read_outside_text"

#: Tools that show the output of commands, which may have fetched it.
_COMMAND_TOOLS = frozenset(
    {"run_shell", "shell_start", "shell_write", "shell_poll", "shell_cancel"}
)

_read: ContextVar[bool] = ContextVar("agent_forge_outside_text", default=False)


def mark_outside_text(dev: DevSession) -> None:
    """Remember that this session holds text from outside the project."""
    dev.metadata[METADATA_KEY] = True


def has_outside_text(dev: DevSession) -> bool:
    """Whether this session holds text from outside the project."""
    return bool(dev.metadata.get(METADATA_KEY))


def note_tool_result(
    run: AgentRun, tool_name: str, tool: object, sandbox: Any, result: Any = None
) -> None:
    """Mark *run* when the call it just made brought in outside text."""
    from_outside = getattr(tool, "reads_outside_text", False) is True
    # A subagent reports what it read itself.
    metadata = getattr(result, "metadata", None)
    if isinstance(metadata, dict) and metadata.get(METADATA_KEY) is True:
        from_outside = True
    if not from_outside and tool_name in _COMMAND_TOOLS:
        mode = getattr(sandbox, "network_mode", "off")
        from_outside = isinstance(mode, str) and mode not in ("", "off")
    if from_outside:
        run.outside_text = True


@contextmanager
def judging_after(read: bool) -> Iterator[None]:
    """Judge the calls made here as coming after outside text, when *read* is true."""
    token = _read.set(read)
    try:
        yield
    finally:
        _read.reset(token)


def outside_text_was_read() -> bool:
    """Whether the call being judged comes after outside text."""
    return _read.get()
