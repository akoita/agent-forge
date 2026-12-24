"""``/plan`` in the terminal chat, on the plan Studio shows too (#346, ADR-063)."""

from __future__ import annotations

from typing import TYPE_CHECKING, Any
from unittest.mock import AsyncMock

import pytest

from agent_forge.agent.chat import ChatSessionRuntime, run_chat_repl
from agent_forge.agent.chat_plan import plan_command, render_for_user
from agent_forge.agent.session import DevSession, SessionStore
from agent_forge.agent.session_plan import apply_agent_update, load_plan, save_plan
from agent_forge.config import ForgeConfig
from agent_forge.llm.base import LLMResponse, Message, Role, TokenUsage, ToolCall
from agent_forge.testing import FolderSandbox
from agent_forge.tools import create_default_registry

if TYPE_CHECKING:
    from pathlib import Path

    from agent_forge.tools.base import ToolRegistry


def _use(call_id: str, name: str, **arguments: Any) -> LLMResponse:
    call = ToolCall(id=call_id, name=name, arguments=arguments)
    return LLMResponse(
        content="", tool_calls=[call], usage=TokenUsage(1, 1, 2), finish_reason="tool_calls"
    )


def _say(text: str) -> LLMResponse:
    return LLMResponse(content=text, usage=TokenUsage(1, 1, 2), finish_reason="stop")


def _tools() -> ToolRegistry:
    return create_default_registry(load_plugins=False)


async def _chat(
    tmp_path: Path, replies: list[LLMResponse], lines: list[str]
) -> tuple[Path, DevSession, list[str], list[list[Message]]]:
    """Type *lines* into a real chat whose model answers with *replies*."""
    repo = tmp_path / "repo"
    repo.mkdir()
    seen: list[list[Message]] = []
    script = list(replies)
    llm = AsyncMock()

    async def _complete(messages: list[Message], **_kwargs: Any) -> LLMResponse:
        seen.append(list(messages))
        return script.pop(0)

    llm.complete.side_effect = _complete
    cfg = ForgeConfig()
    session = DevSession(
        repo_path=str(repo), provider=cfg.agent.default_provider, model=cfg.agent.default_model
    )
    runtime = ChatSessionRuntime(
        cfg,
        session,
        SessionStore(base_dir=tmp_path / "sessions"),
        sandbox_factory=FolderSandbox.factory,
        provider_factory=lambda _c, _p, _k: llm,
        tools_factory=_tools,
        api_key_resolver=lambda _c, _p: "k",
    )
    typed = iter([*lines, "/exit"])
    printed: list[str] = []
    await run_chat_repl(
        runtime, input_fn=lambda _p: next(typed), output_fn=printed.append, stream_tokens=False
    )
    return repo, session, printed, seen


async def test_plan_then_comment_then_go(tmp_path: Path) -> None:
    steps = [{"title": "Write out.txt", "check": "test -f out.txt"}]
    started = [{"id": "s1", "title": "Write out.txt", "status": "in_progress"}]
    finished = [{"id": "s1", "title": "Write out.txt", "status": "completed"}]
    replies = [
        # Plan mode: the edits are refused, the plan is kept.
        _use("c1", "write_file", path="out.txt", content="early"),
        _use("c2", "run_shell", command="echo early > out.txt"),
        _use("c3", "update_plan", steps=steps),
        _say("Planned."),
        # Carry it out.
        _use("c4", "update_plan", steps=started),
        _use("c5", "write_file", path="out.txt", content="done"),
        _use("c6", "run_shell", command="test -f out.txt"),
        _use("c7", "update_plan", steps=finished),
        _say("Done."),
    ]

    repo, session, printed, seen = await _chat(
        tmp_path,
        replies,
        ["/plan Add 'out.txt'", "/plan comment 1 Say it's done", "/plan go"],
    )

    refusals = [m.content for m in seen[3] if m.role is Role.TOOL and "read-only mode" in m.content]
    assert len(refusals) == 2
    assert [turn.prompt for turn in session.turns][0] == "Add 'out.txt'"
    assert any("Say it's done" in m.content for m in seen[4])
    assert (repo / "out.txt").read_text() == "done"
    text = "\n".join(printed)
    assert "Plan (0 of 1 done):\n  [ ] 1. Write out.txt" in text
    assert "Plan (1 of 1 done):" in text
    assert "check: test -f out.txt (passed)" in text


async def test_an_ordinary_turn_prints_no_plan(tmp_path: Path) -> None:
    _, _, printed, seen = await _chat(tmp_path, [_say("Hello.")], ["hi"])

    assert not any("plan" in line.lower() for line in printed if line != printed[0])
    assert [m.content for m in seen[0] if m.role is Role.USER] == ["hi"]


@pytest.fixture
def planned() -> DevSession:
    session = DevSession(repo_path="/repo")
    plan = load_plan(session)
    apply_agent_update(
        plan,
        [{"title": "One", "check": "make one", "status": "completed"}, {"title": "Two"}],
    )
    save_plan(session, plan)
    return session


def test_a_step_done_without_its_check_is_flagged(planned: DevSession) -> None:
    text = render_for_user(load_plan(planned))

    assert "check: make one (not run yet; marked done without proof)" in text


@pytest.mark.parametrize(
    ("text", "expected"),
    [
        ("comment 9 hello", "The plan has no step 9."),
        ("comment 2", "A comment needs some text."),
        ("clear", "Plan cleared."),
    ],
)
def test_plan_edits_start_no_turn(planned: DevSession, text: str, expected: str) -> None:
    output, payload = plan_command(planned, text)

    assert output.startswith(expected)
    assert "prompt" not in payload


def test_a_request_that_starts_like_a_subcommand_is_a_request(planned: DevSession) -> None:
    for request in ("comment the parser", "go through the tests", "clear the cache"):
        assert plan_command(planned, request)[1] == {"prompt": request, "plan_mode": True}


def test_go_needs_an_open_plan() -> None:
    output, payload = plan_command(DevSession(repo_path="/repo"), "go")

    assert output.startswith("No plan yet")
    assert payload == {}
