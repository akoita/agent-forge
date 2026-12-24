"""Tool calls of a conversation: the ones that returned, and the ones left open.

Stop, a crash or a failure can end a turn between a tool call and its result.
Providers refuse a conversation that holds such a call, so the next message
would fail. Each one gets a result that says what happened.
"""

from __future__ import annotations

from typing import Any

from agent_forge.llm.base import Message, Role

UNFINISHED_STEP_TEXT = "Did not finish: the turn ended before this step returned."


_MAX_ARG_CHARS = 90


def shorten(value: Any, limit: int = _MAX_ARG_CHARS) -> str:
    """*value* on one line, cut to *limit* characters."""
    text = " ".join(str(value).split())
    return text if len(text) <= limit else text[: limit - 1] + "…"


def describe_tool_call(name: str, arguments: dict[str, Any]) -> str:
    """Render one tool call as a short, readable step."""
    for key in ("command", "path", "pattern", "query", "url", "name"):
        if arguments.get(key):
            return f"{name} {shorten(arguments[key])}"
    return name


def finished_steps(messages: list[Message]) -> list[str]:
    """The tool calls in *messages* that returned, each as a short step."""
    returned = {
        message.tool_call_id
        for message in messages
        if message.role == Role.TOOL and message.content != UNFINISHED_STEP_TEXT
    }
    return [
        describe_tool_call(call.name, dict(call.arguments))
        for message in messages
        for call in message.tool_calls or ()
        if call.id in returned
    ]


def close_open_calls(messages: list[Message]) -> tuple[list[Message], list[int]]:
    """Answer the unanswered tool calls in *messages*.

    Returns:
        The messages with the missing results, and for each one added the index
        in *messages* it was put before.
    """
    closed: list[Message] = []
    added: list[int] = []
    waiting: list[str] = []

    def _answer(before: int) -> None:
        for call_id in waiting:
            closed.append(
                Message(
                    role=Role.TOOL,
                    content=UNFINISHED_STEP_TEXT,
                    tool_call_id=call_id,
                    is_error=True,
                )
            )
            added.append(before)
        waiting.clear()

    for index, message in enumerate(messages):
        if message.role == Role.TOOL:
            if message.tool_call_id in waiting:
                waiting.remove(message.tool_call_id)
        else:
            _answer(index)
            waiting.extend(call.id for call in message.tool_calls or () if call.id)
        closed.append(message)
    _answer(len(messages))
    return closed, added
