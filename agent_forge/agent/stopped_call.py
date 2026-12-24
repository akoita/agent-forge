"""What a run records for a tool call that Stop cut short or never let start."""

from __future__ import annotations

from typing import TYPE_CHECKING

if TYPE_CHECKING:
    from agent_forge.tools.base import ToolResult

STOPPED_EXIT_CODE = 130
"""The shell's status for an interrupted command."""


def stopped_result(tool: object, output: str, elapsed_seconds: float) -> ToolResult:
    """The result of a call that a stop ended, with what it printed until then.

    The model reads it on the next message, so it says what may already have
    happened instead of leaving the call without an answer.
    """
    from agent_forge.tools.base import ToolResult

    outside = (
        getattr(tool, "is_mcp_tool", False) is True
        or getattr(tool, "sends_text_outside", False) is True
    )
    effect = (
        "The service may already have acted on it."
        if outside
        else "Files it changed before that stay changed."
    )
    return ToolResult(
        output=output,
        error=f"Stopped before it finished. {effect}",
        exit_code=STOPPED_EXIT_CODE,
        execution_time_ms=int(elapsed_seconds * 1000),
        metadata={"stopped": True},
    )


def was_stopped(result: ToolResult) -> bool:
    """Whether *result* came from :func:`stopped_result`."""
    return isinstance(result.metadata, dict) and result.metadata.get("stopped") is True
