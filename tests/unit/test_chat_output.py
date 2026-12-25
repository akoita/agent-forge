"""The order of what terminal chat prints."""

from __future__ import annotations

from agent_forge.agent.chat_output import ReplOutput


def test_news_waits_for_the_end_of_the_streamed_reply() -> None:
    out: list[str] = []
    screen = ReplOutput(out.append, stream_fn=out.append, status_fn=out.append)
    screen.emit_notice("before")
    screen.emit_delta("First part.\n")
    screen.emit_notice("a thread finished")
    screen.emit_delta("Second part.")
    screen.finish_stream_line()
    screen.emit_notice("after")
    assert out == ["before", "First part.\n", "Second part.", "\n", "a thread finished", "after"]
