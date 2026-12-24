"""Tool calls that a turn left without a result.

Stop, a crash or a failure can end a turn between a tool call and its result.
Providers refuse a conversation that holds such a call, so the next message
would fail. Each one gets a result that says what happened.
"""

from __future__ import annotations

from agent_forge.llm.base import Message, Role

UNFINISHED_STEP_TEXT = "Did not finish: the turn ended before this step returned."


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
