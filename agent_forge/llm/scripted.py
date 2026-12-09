"""A scripted model for a dry run that needs no API key (#327).

The tour lists the workspace, reads one file, runs one read-only command
(the approval gate decides whether to ask), and ends with a summary. It never
writes files. Clients use it to show a first-time user a full turn before any
provider key is set.
"""

from __future__ import annotations

from pathlib import PurePosixPath
from typing import TYPE_CHECKING

from agent_forge.llm.base import (
    LLMConfig,
    LLMProvider,
    LLMResponse,
    Message,
    Role,
    TokenUsage,
    ToolCall,
    ToolDefinition,
)

if TYPE_CHECKING:
    from collections.abc import AsyncIterator

#: Model id reported by the scripted tour.
TOUR_MODEL = "scripted-tour"

#: The read-only command the tour runs.
TOUR_COMMAND = "ls -la ."

#: How the tour lists the workspace to pick a file to read.
LIST_COMMAND = "ls -p"

_PREFERRED = ("readme.md", "readme", "readme.rst", "readme.txt")
_TEXT_SUFFIXES = (".md", ".txt", ".py", ".js", ".ts", ".toml", ".json", ".yaml", ".yml")


def _pick_file(listing: str) -> str | None:
    """Choose a small text file from ``ls -p`` output."""
    paths = [line.strip() for line in listing.splitlines() if line.strip()]
    for path in paths:
        if PurePosixPath(path).name.lower() in _PREFERRED:
            return path
    for path in paths:
        if PurePosixPath(path).suffix.lower() in _TEXT_SUFFIXES:
            return path
    return None


def _calls_made(messages: list[Message]) -> list[str]:
    calls = [m.tool_calls or [] for m in messages if m.role is Role.ASSISTANT]
    return [call.name for group in calls for call in group]


def _last_tool_output(messages: list[Message]) -> str:
    from agent_forge.agent.run_limits import strip_note  # a top-level import is circular

    for message in reversed(messages):
        if message.role is Role.TOOL:
            return strip_note(message.content)
    return ""


class ScriptedTourProvider(LLMProvider):
    """Deterministic provider that walks through one read-only turn."""

    def __init__(self) -> None:
        self._read_path: str | None = None

    def _response(self, *, call: ToolCall | None = None, text: str = "") -> LLMResponse:
        return LLMResponse(
            content=text,
            tool_calls=[call] if call else [],
            usage=TokenUsage(prompt_tokens=0, completion_tokens=0, total_tokens=0),
            model=TOUR_MODEL,
            finish_reason="tool_calls" if call else "stop",
            reported_model=TOUR_MODEL,
        )

    def _next(self, messages: list[Message]) -> LLMResponse:
        made = _calls_made(messages)
        step = len(made)
        if step == 0:
            return self._response(
                call=ToolCall(id="tour_1", name="run_shell", arguments={"command": LIST_COMMAND})
            )
        if step == 1:
            self._read_path = _pick_file(_last_tool_output(messages))
            if self._read_path:
                return self._response(
                    call=ToolCall(
                        id="tour_2", name="read_file", arguments={"path": self._read_path}
                    )
                )
        if made.count("run_shell") < 2:
            return self._response(
                call=ToolCall(id="tour_3", name="run_shell", arguments={"command": TOUR_COMMAND})
            )
        read = f", read `{PurePosixPath(self._read_path).name}`" if self._read_path else ""
        return self._response(
            text=(
                "This was a dry run on a scripted model. No model was called and no API key "
                f"was used. I listed the folder{read}, and ran `{TOUR_COMMAND}`. Nothing "
                "was changed. A real agent works the same way, and asks before a command "
                "that changes files.\n\n"
                "To work on real tasks, choose a model whose provider key is set. Studio "
                "checks the key when the conversation starts."
            )
        )

    async def complete(
        self,
        messages: list[Message],
        tools: list[ToolDefinition] | None = None,
        config: LLMConfig | None = None,
    ) -> LLMResponse:
        """Return the next scripted step for this conversation."""
        del tools, config
        return self._next(messages)

    async def stream(
        self,
        messages: list[Message],
        tools: list[ToolDefinition] | None = None,
        config: LLMConfig | None = None,
    ) -> AsyncIterator[LLMResponse]:
        """Yield the next scripted step as one chunk."""
        yield await self.complete(messages, tools=tools, config=config)
