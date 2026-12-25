"""Text typed into a running shell is checked like a command."""

from __future__ import annotations

from typing import Any

import pytest

from agent_forge import typed_input
from agent_forge.agent.approvals import (
    PROTECTED_WRITE_CATEGORY,
    UNREADABLE_INPUT_CATEGORY,
    ApprovalGate,
    classify_destructive_tool_call,
)
from agent_forge.tools.sandbox_permission import is_session_grantable
from agent_forge.tools.terminal import ShellWriteTool


@pytest.fixture(autouse=True)
def _no_sessions() -> None:
    typed_input._sessions.clear()


def _category(data: str, session_id: str = "s") -> str | None:
    request = classify_destructive_tool_call(
        "shell_write", {"session_id": session_id, "input": data}
    )
    return None if request is None else request.category


@pytest.mark.parametrize(
    ("data", "category"),
    [
        ("git reset --hard\n", "git_reset_hard"),
        ("git push --force\r", "git_force_push"),
        ("rm -rf build\n", "file_deletion"),
        ("mkdir .vscode\n", PROTECTED_WRITE_CATEGORY),
        ("ls\n", None),
        ("y\n", None),
    ],
)
def test_a_typed_line_is_judged_like_a_command(data: str, category: str | None) -> None:
    assert _category(data) == category


def test_a_line_typed_in_pieces_is_judged_whole() -> None:
    typed_input.opened("s", "bash", pty=True)
    assert _category("git reset --ha") is None
    typed_input.sent("s", "git reset --ha")

    request = classify_destructive_tool_call("shell_write", {"session_id": "s", "input": "rd\n"})

    assert request is not None
    assert request.category == "git_reset_hard"
    assert "git reset --hard" in request.reason
    assert request.arguments == {"session_id": "s", "input": "rd\n"}


def test_a_line_continued_with_a_backslash_is_one_line() -> None:
    typed_input.sent("s", "git push \\\n")
    assert _category("--force\n") == "git_force_push"


def test_ctrl_c_drops_what_was_typed_and_enter_ends_it() -> None:
    typed_input.opened("s", "bash", pty=True)
    typed_input.sent("s", "rm notes")
    assert _category("\x03") is None
    typed_input.sent("s", "\x03")
    typed_input.sent("s", "rm old\n")
    assert _category("ls\n") is None


def test_without_a_terminal_every_write_is_judged() -> None:
    typed_input.opened("s", "sh", pty=False)
    assert _category("rm notes") == "file_deletion"


@pytest.mark.parametrize("data", ["ls\t", "abc\x7f\n", "\x1b[A\n", "x\x15\n"])
def test_characters_that_edit_a_shell_line_ask(data: str) -> None:
    typed_input.opened("s", "/bin/bash -i", pty=True)
    assert _category(data) == UNREADABLE_INPUT_CATEGORY
    assert not is_session_grantable(UNREADABLE_INPUT_CATEGORY)


def test_other_programs_are_not_asked_about_editing_keys() -> None:
    typed_input.opened("s", "python3", pty=True)
    assert _category("\x1b[A\n") is None


def test_an_unknown_session_counts_as_a_shell() -> None:
    assert _category("\x1b[A\n", session_id="other") == UNREADABLE_INPUT_CATEGORY


@pytest.mark.asyncio
async def test_with_nobody_to_ask_the_typed_command_is_refused() -> None:
    gate = ApprovalGate(mode="prompt")
    _, decision = await gate.evaluate(
        "shell_write", {"session_id": "s", "input": "git reset --hard\n"}
    )
    assert decision is not None
    assert not decision.approved


class _Sandbox:
    def __init__(self) -> None:
        self.written: list[str] = []

    async def write_session(self, session_id: str, data: str, **_: Any) -> None:
        self.written.append(data)
        raise RuntimeError("gone")


@pytest.mark.asyncio
async def test_the_command_blocklist_covers_typed_input() -> None:
    typed_input.sent("s", "mk")
    sandbox = _Sandbox()

    result = await ShellWriteTool().execute({"session_id": "s", "input": "fs /dev/x\n"}, sandbox)

    assert result.exit_code == 1
    assert "blocked" in (result.error or "")
    assert sandbox.written == []
