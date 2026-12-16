"""A failed tool call reaches the model flagged as an error."""

from __future__ import annotations

import json

from agent_forge.agent.loop_journal import _serialize_message_payload
from agent_forge.agent.persistence import deserialize_message, serialize_message
from agent_forge.llm.anthropic import AnthropicProvider
from agent_forge.llm.base import Message, Role, ToolCall
from agent_forge.llm.gemini import GeminiProvider


def _conversation(*, failed: bool) -> list[Message]:
    call = ToolCall(id="c1", name="run_shell", arguments={"command": "pytest"})
    return [
        Message(role=Role.USER, content="run the tests"),
        Message(role=Role.ASSISTANT, content="", tool_calls=[call]),
        Message(role=Role.TOOL, content="1 failed", tool_call_id="c1", is_error=failed),
    ]


def test_anthropic_flags_failed_tool_result() -> None:
    _system, api = AnthropicProvider._messages_to_anthropic(_conversation(failed=True))
    block = api[-1]["content"][0]
    assert block["type"] == "tool_result"
    assert block["is_error"] is True


def test_anthropic_omits_flag_on_success() -> None:
    _system, api = AnthropicProvider._messages_to_anthropic(_conversation(failed=False))
    assert "is_error" not in api[-1]["content"][0]


def test_gemini_sends_failed_result_under_error_key() -> None:
    provider = GeminiProvider(api_key="test-key")
    failed = provider._messages_to_contents(_conversation(failed=True))
    ok = provider._messages_to_contents(_conversation(failed=False))
    assert failed[-1]["parts"][0]["functionResponse"]["response"] == {"error": "1 failed"}
    assert ok[-1]["parts"][0]["functionResponse"]["response"] == {"result": "1 failed"}


def test_flag_survives_persistence_and_journal() -> None:
    msg = _conversation(failed=True)[-1]
    restored = deserialize_message(json.loads(json.dumps(serialize_message(msg))))
    assert restored.is_error is True
    assert _serialize_message_payload(msg, index=2)["is_error"] is True
    plain = _conversation(failed=False)[-1]
    assert "is_error" not in serialize_message(plain)
    assert deserialize_message(serialize_message(plain)).is_error is False


def test_anthropic_never_sends_empty_error_result() -> None:
    """The API rejects an empty ``tool_result`` with ``is_error`` (HTTP 400)."""
    conversation = _conversation(failed=True)
    conversation[-1].content = ""
    _system, api = AnthropicProvider._messages_to_anthropic(conversation)
    block = api[-1]["content"][0]
    assert block["is_error"] is True
    assert block["content"].strip()


def test_failed_tool_without_output_says_so() -> None:
    from agent_forge.agent.journal import format_tool_output
    from agent_forge.tools.base import ToolResult

    text = format_tool_output(ToolResult(output="", error=None, exit_code=1))
    assert text == "[ERROR] Exited with code 1 and printed no output."
    assert format_tool_output(ToolResult(output="", error=None, exit_code=0)) == ""
