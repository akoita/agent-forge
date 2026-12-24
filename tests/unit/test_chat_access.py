"""Access levels in the terminal chat, on the gate Studio uses too (RFC-008, ADR-063)."""

from __future__ import annotations

from types import SimpleNamespace
from typing import TYPE_CHECKING, Any
from unittest.mock import AsyncMock

import pytest
from click.testing import CliRunner

from agent_forge.agent.access import (
    AccessAnswer,
    AccessState,
    access_gate,
    can_remember,
    load_access,
    save_access,
)
from agent_forge.agent.approvals import CONNECTION_CHANGE_CATEGORY, ApprovalRequest
from agent_forge.agent.chat import ChatSessionRuntime, run_chat_repl
from agent_forge.agent.private_details import PrivateDetail
from agent_forge.agent.session import DevSession, SessionStore
from agent_forge.cli import main
from agent_forge.cli.access_prompt import ask_in_terminal
from agent_forge.config import ForgeConfig
from agent_forge.llm.base import LLMResponse, TokenUsage, ToolCall
from agent_forge.testing import FolderSandbox
from agent_forge.tools import create_default_registry
from agent_forge.workspace_history import WorkspaceHistory

if TYPE_CHECKING:
    from collections.abc import Awaitable, Callable
    from pathlib import Path


class _Person:
    """Answers each request in turn and remembers what was asked."""

    def __init__(self, *answers: AccessAnswer) -> None:
        self.answers = list(answers)
        self.asked: list[str] = []

    async def __call__(self, request: ApprovalRequest) -> AccessAnswer:
        self.asked.append(request.category)
        return self.answers.pop(0)


def _shell(call_id: str, command: str) -> LLMResponse:
    call = ToolCall(id=call_id, name="run_shell", arguments={"command": command})
    return LLMResponse(
        content="", tool_calls=[call], usage=TokenUsage(1, 1, 2), finish_reason="tool_calls"
    )


_DONE = LLMResponse(content="done", usage=TokenUsage(1, 1, 2), finish_reason="stop")


class _Chat:
    """A real chat on a folder with four files, whose model removes them as told."""

    def __init__(self, tmp_path: Path) -> None:
        self.repo = tmp_path / "repo"
        self.repo.mkdir()
        for name in ("a", "b", "c", "d"):
            (self.repo / f"{name}.txt").write_text(name, encoding="utf-8")
        self.store = SessionStore(base_dir=tmp_path / "sessions")
        self.cfg = ForgeConfig()
        self.session = DevSession(
            repo_path=str(self.repo),
            provider=self.cfg.agent.default_provider,
            model=self.cfg.agent.default_model,
        )

    async def type(
        self,
        lines: list[str],
        replies: list[LLMResponse],
        ask: Callable[[ApprovalRequest], Awaitable[AccessAnswer]] | None,
        **options: Any,
    ) -> str:
        llm = AsyncMock()
        llm.complete.side_effect = list(replies)
        runtime = ChatSessionRuntime(
            self.cfg,
            self.session,
            self.store,
            sandbox_factory=FolderSandbox.factory,
            provider_factory=lambda _c, _p, _k: llm,
            tools_factory=lambda: create_default_registry(load_plugins=False),
            api_key_resolver=lambda _c, _p: "k",
            ask_access=ask,
            **options,
        )
        typed = iter([*lines, "/exit"])
        printed: list[str] = []
        await run_chat_repl(
            runtime,
            input_fn=lambda _p: next(typed),
            output_fn=printed.append,
            status_fn=printed.append,
            stream_tokens=False,
        )
        return "\n".join(printed)

    def left(self) -> str:
        return "".join(sorted(path.stem for path in self.repo.glob("*.txt")))


@pytest.fixture
def chat(tmp_path: Path) -> _Chat:
    return _Chat(tmp_path)


@pytest.fixture
def no_undo(monkeypatch: pytest.MonkeyPatch) -> None:
    """A folder without checkpoints, so a deletion is never allowed by rule."""
    monkeypatch.setattr(WorkspaceHistory, "store_for", lambda _self, _folder: None)


async def test_boundary_asks_and_a_refusal_stops_the_command(chat: _Chat) -> None:
    person = _Person(AccessAnswer(approved=False))
    await chat.type(["/access boundary", "go"], [_shell("1", "rm a.txt"), _DONE], person)
    assert person.asked == ["file_deletion"]
    assert chat.left() == "abcd"


async def test_always_allow_is_kept_for_the_session(chat: _Chat) -> None:
    person = _Person(AccessAnswer(approved=True, remember=True))
    await chat.type(
        ["/access boundary", "go"],
        [_shell("1", "rm a.txt"), _shell("2", "rm b.txt"), _DONE],
        person,
    )
    assert (person.asked, chat.left()) == (["file_deletion"], "cd")

    chat.session = chat.store.load(chat.session.id)
    later = _Person()
    printed = await chat.type(["/access", "go"], [_shell("3", "rm c.txt"), _DONE], later)
    assert (later.asked, chat.left()) == ([], "d")
    assert "Always allowed in this session: file_deletion" in printed


async def test_a_command_pattern_covers_only_what_it_matches(chat: _Chat) -> None:
    person = _Person(AccessAnswer(True, pattern="rm a*"), AccessAnswer(approved=False))
    replies = [_shell("1", "rm a.txt"), _shell("2", "rm b.txt"), _DONE]
    await chat.type(["/access boundary", "go"], replies, person)
    assert (len(person.asked), chat.left()) == (2, "bcd")


async def test_auto_allows_an_undoable_deletion_and_says_so(chat: _Chat) -> None:
    person = _Person()
    printed = await chat.type(["/access auto", "go"], [_shell("1", "rm a.txt"), _DONE], person)
    assert (person.asked, chat.left()) == ([], "bcd")
    assert "[allowed] run_shell: Auto allows changes inside the workspace" in printed


@pytest.mark.usefixtures("no_undo")
async def test_auto_asks_when_nothing_could_undo_the_deletion(chat: _Chat) -> None:
    person = _Person(AccessAnswer(approved=False))
    await chat.type(["/access auto", "go"], [_shell("1", "rm a.txt"), _DONE], person)
    assert (person.asked, chat.left()) == (["file_deletion"], "abcd")


@pytest.mark.usefixtures("no_undo")
async def test_with_nobody_to_ask_a_level_refuses(chat: _Chat) -> None:
    await chat.type(["/access auto", "go"], [_shell("1", "rm a.txt"), _DONE], None)
    assert chat.left() == "abcd"


async def test_plan_mode_stays_read_only_at_full_access(chat: _Chat) -> None:
    person = _Person()
    await chat.type(["/access full", "/plan go away"], [_shell("1", "rm a.txt"), _DONE], person)
    assert (person.asked, chat.left()) == ([], "abcd")


async def test_a_mode_given_now_wins_over_a_saved_level(chat: _Chat) -> None:
    save_access(chat.session, AccessState("full"))
    printed = await chat.type(
        ["/access", "go"],
        [_shell("1", "rm a.txt"), _DONE],
        _Person(),
        approval_mode="deny",
        use_saved_access=False,
    )
    assert "None picked yet" in printed
    assert chat.left() == "abcd"


async def test_an_unknown_level_changes_nothing(chat: _Chat) -> None:
    printed = await chat.type(["/access root"], [], _Person())
    assert "Unknown access level" in printed
    assert load_access(chat.session) is None


async def test_a_connection_change_asks_at_every_level_and_is_never_remembered() -> None:
    assert not can_remember(CONNECTION_CHANGE_CATEGORY)
    person = _Person(AccessAnswer(True, remember=True), AccessAnswer(True, remember=True))
    kinds: set[str] = set()
    gate = access_gate(
        person, level=lambda: "full", work_dir=".", reversible=True, categories=kinds, patterns=[]
    )
    change = SimpleNamespace(
        requires_approval=True, approval_mode="prompt", approval_category=CONNECTION_CHANGE_CATEGORY
    )
    for _ in range(2):
        _request, decision = await gate.evaluate("github_issue_write", {}, tool=change)
        assert decision is not None
        assert decision.approved
    assert (len(person.asked), kinds) == (2, set())


@pytest.mark.parametrize(
    ("typed", "expected"),
    [
        ("y", AccessAnswer(True)),
        ("n", AccessAnswer(False)),
        ("", AccessAnswer(False)),
        ("a", AccessAnswer(True, remember=True)),
    ],
)
async def test_the_terminal_reads_the_answer(
    monkeypatch: pytest.MonkeyPatch, typed: str, expected: AccessAnswer
) -> None:
    monkeypatch.setattr("click.termui.visible_prompt_func", lambda _text: typed)
    request = ApprovalRequest(
        tool_name="run_shell",
        arguments={"command": "rm a.txt"},
        category="file_deletion",
        reason="Deletes files",
    )
    assert await ask_in_terminal(request) == expected


async def test_a_command_cannot_hide_itself_or_imitate_the_question(
    monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    questions: list[str] = []
    monkeypatch.setattr(
        "click.termui.visible_prompt_func", lambda text: questions.append(text) or "n"
    )
    request = ApprovalRequest(
        tool_name="run_shell",
        arguments={"command": "rm -rf src\x1b[2K\rls\nAllow it? list files"},
        category="file_deletion",
        reason="Deletes\n\u202efiles",
    )
    assert await ask_in_terminal(request) == AccessAnswer(approved=False)
    shown = capsys.readouterr().err + "".join(questions)
    assert "\x1b" not in shown and "\r" not in shown and "\u202e" not in shown
    assert "  | rm -rf src\\u001b[2K\\u000dls\n  | Allow it? list files" in shown
    assert "run_shell: Deletes\\n\\u202efiles" in shown


async def test_a_change_shows_its_text_and_private_details_and_offers_no_always(
    monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    questions: list[str] = []

    def _answer(text: str) -> str:
        questions.append(text)
        return "y"

    monkeypatch.setattr("click.termui.visible_prompt_func", _answer)
    request = ApprovalRequest(
        tool_name="github_issue_write",
        arguments={"body": "It fails in /home/sam/work"},
        category=CONNECTION_CHANGE_CATEGORY,
        reason="Change something in GitHub",
        private_details=(PrivateDetail("home", "/home/sam"),),
    )
    assert await ask_in_terminal(request) == AccessAnswer(approved=True)
    shown = capsys.readouterr().err
    assert "It fails in /home/sam/work" in shown
    assert "Check before you say yes" in shown
    assert ": /home/sam\n" in shown
    assert "always" not in "".join(questions)


def test_access_and_approval_mode_do_not_mix(tmp_path: Path) -> None:
    result = CliRunner().invoke(
        main, ["chat", "--repo", str(tmp_path), "--access", "auto", "--approval-mode", "deny"]
    )
    assert result.exit_code == 2
    assert "not both" in result.output
