"""Text typed into a running shell is checked like a command."""

from __future__ import annotations

from typing import Any

import pytest

from agent_forge import typed_input
from agent_forge.agent.access import AccessAnswer, access_gate
from agent_forge.agent.approvals import (
    PROTECTED_WRITE_CATEGORY,
    UNREADABLE_INPUT_CATEGORY,
    ApprovalGate,
    ApprovalRequest,
    classify_destructive_tool_call,
)
from agent_forge.sandbox.sessions import OutputPage, SessionSnapshot
from agent_forge.shared_approvals import Answerer, ApprovalRound
from agent_forge.tools.sandbox_permission import is_session_grantable
from agent_forge.tools.terminal import ShellPollTool, ShellWriteTool


@pytest.fixture(autouse=True)
def _one_shell() -> None:
    typed_input._sessions.clear()
    typed_input.opened("s", "bash", pty=True)


def _category(data: str, session_id: str = "s") -> str | None:
    request = classify_destructive_tool_call(
        "shell_write", {"session_id": session_id, "input": data}
    )
    return None if request is None else request.category


def _reason(data: str) -> str:
    request = classify_destructive_tool_call("shell_write", {"session_id": "s", "input": data})
    assert request is not None
    return request.reason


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


def test_the_whole_pending_line_is_read_again() -> None:
    typed_input.opened("s", "bash", pty=True)
    typed_input.sent("s", "ls\t")
    assert _category(" -l\n") == UNREADABLE_INPUT_CATEGORY


def test_text_typed_before_ctrl_c_is_judged_with_the_next_line() -> None:
    typed_input.opened("s", "bash", pty=True)
    typed_input.sent("s", "git reset --ha")
    assert _category("\x03") is None
    typed_input.sent("s", "\x03")
    assert _category("rd\n") == "git_reset_hard"
    typed_input.sent("s", "rd\n")
    assert _category("ls\n") is None


@pytest.mark.parametrize("data", ["!!\n", "sudo !-2\n", '"!x"\n', "^a^b\n", "' !!\n"])
def test_a_reference_to_an_earlier_command_asks(data: str) -> None:
    typed_input.opened("s", "bash", pty=True)
    assert _category(data) == UNREADABLE_INPUT_CATEGORY


@pytest.mark.parametrize(
    "data",
    ["echo 'hi!x'\n", "[ a != b ]\n", "! true\n", 'echo "done!"\n', "echo $! ${!x}\n"],
)
def test_other_exclamation_marks_do_not_ask(data: str) -> None:
    typed_input.opened("s", "bash", pty=True)
    assert _category(data) is None


@pytest.mark.parametrize(
    "command", ["bash; echo x", "$SHELL", 'exec "${SHELL}" -i', "tcsh", "rbash", "A=1 $RUN"]
)
def test_programs_that_may_be_a_shell_count_as_one(command: str) -> None:
    typed_input.opened("s", command, pty=True)
    assert _category("\x1b[A\n") == UNREADABLE_INPUT_CATEGORY


@pytest.mark.asyncio
async def test_a_failed_write_is_still_recorded() -> None:
    typed_input.opened("s", "bash", pty=True)
    await ShellWriteTool().execute({"session_id": "s", "input": "git reset "}, _Sandbox())
    assert _category("--hard\n") == UNREADABLE_INPUT_CATEGORY
    assert "git reset --hard" in _reason("--hard\n")
    typed_input.sent("s", "--hard\n")
    assert _category("ls\n") is None


def test_a_long_line_shows_its_start_and_end() -> None:
    reason = _reason("rm -rf build " + "a" * 900 + " end\n")
    assert "rm -rf build" in reason
    assert "characters left out" in reason
    assert " end" in reason


def test_unreadable_input_keeps_its_own_category() -> None:
    assert _category("git reset --hard\t\n") == UNREADABLE_INPUT_CATEGORY


def test_ended_sessions_are_forgotten_first() -> None:
    typed_input.sent("live", "git reset --ha")
    typed_input.sent("done", "x")
    typed_input.ended("done")
    for number in range(typed_input._MAX_SESSIONS - 1):
        typed_input.sent(f"more{number}", "x")
    assert "live" in typed_input._sessions
    assert "done" not in typed_input._sessions


def test_the_record_of_an_open_session_is_kept() -> None:
    typed_input.sent("s", "git reset --ha")
    for number in range(typed_input._MAX_SESSIONS):
        typed_input.opened(f"more{number}", "bash", pty=True)
        typed_input.ended(f"more{number}")
    assert _category("rd\n") == "git_reset_hard"


def test_a_session_holding_part_of_a_line_is_dropped_last() -> None:
    typed_input.sent("s", "git reset --ha")
    for number in range(typed_input._MAX_SESSIONS):
        typed_input.opened(f"more{number}", "bash", pty=True)
    assert _category("rd\n") == "git_reset_hard"


def test_a_session_without_a_record_asks() -> None:
    assert _category("ls\n", session_id="other") == UNREADABLE_INPUT_CATEGORY


def test_a_line_too_long_to_keep_still_asks_after_ctrl_c() -> None:
    typed_input.sent("s", "a" * (typed_input._MAX_PENDING_CHARS + 1))
    typed_input.sent("s", "\x03")
    assert _category("\n") == UNREADABLE_INPUT_CATEGORY
    typed_input.sent("s", "\n")
    assert _category("ls\n") is None


@pytest.mark.asyncio
async def test_a_program_seen_ended_is_marked() -> None:
    class _Ended:
        async def poll_session(self, session_id: str, **_: Any) -> SessionSnapshot:
            return SessionSnapshot(
                session_id=session_id,
                command="bash",
                running=False,
                exit_code=0,
                pty=True,
                page=OutputPage("", 0, 0, 0, 0, 0, 0, False, 0),
                elapsed_seconds=0.0,
            )

    await ShellPollTool().execute({"session_id": "s"}, _Ended())
    assert typed_input._sessions["s"].ended


@pytest.mark.asyncio
async def test_a_two_person_kind_still_counts_on_a_line_that_cannot_be_read() -> None:
    asked: list[ApprovalRequest] = []

    async def _ask(request: ApprovalRequest) -> AccessAnswer:
        asked.append(request)
        return AccessAnswer(approved=False)

    gate = access_gate(
        _ask,
        level=lambda: "auto",
        work_dir=".",
        reversible=True,
        categories=set(),
        patterns=[],
        always_ask=lambda category: category == "git_reset_hard",
    )

    await gate.evaluate("shell_write", {"session_id": "s", "input": "git reset --hard\t\n"})

    assert len(asked) == 1
    assert "git_reset_hard" in asked[0].categories


def test_an_owner_only_kind_still_counts_on_a_line_that_cannot_be_read() -> None:
    request = classify_destructive_tool_call(
        "shell_write", {"session_id": "s", "input": "mkdir .vscode\t\n"}
    )
    assert request is not None
    round_ = ApprovalRound(
        "digest",
        request.category,
        [Answerer("c", "C", "collaborator", "auto")],
        also_categories=request.also_categories,
    )

    assert not round_.asked
