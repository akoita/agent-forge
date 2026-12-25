"""Commands are judged by their parse tree as well as by their text."""

from __future__ import annotations

import random
import warnings
from typing import TYPE_CHECKING, Any

import pytest

from agent_forge import shell_reading
from agent_forge.agent.access import AccessAnswer, access_gate
from agent_forge.agent.approvals import (
    UNREADABLE_COMMAND_CATEGORY,
    ApprovalGate,
    ApprovalRequest,
    classify_destructive_tool_call,
)
from agent_forge.shell_reading import MAX_CHARS, read
from agent_forge.tools.sandbox_permission import is_session_grantable

if TYPE_CHECKING:
    from collections.abc import Callable


def _category(command: str) -> str:
    request = classify_destructive_tool_call("run_shell", {"command": command})
    return "" if request is None else request.category


@pytest.mark.parametrize(
    ("command", "kind"),
    [
        ("git push --force origin main", "git_force_push"),
        ("git push origin main", "git_push"),
        ("git reset --hard HEAD~3", "git_reset_hard"),
        ("git branch -D old", "git_branch_delete"),
        ("git clean -fdx", "git_clean"),
        ("git checkout -- app.py", "git_discard_changes"),
        ("rm -rf build", "file_deletion"),
        ("sudo rm x", "file_deletion"),
        ("find . -name '*.o' -exec rm {} +", "file_deletion"),
        ("ls | xargs rm", "file_deletion"),
        ("bash -c 'rm x'", "file_deletion"),
    ],
)
def test_the_reader_names_the_action(command: str, kind: str) -> None:
    assert kind in read(command).kinds


@pytest.mark.parametrize(
    "command",
    [
        "git status",
        "git commit -m 'note'",
        "grep -rn 'git reset --hard' docs",
        "echo 'git push --force'",
        "git restore --staged app.py",
        "git clean -n",
        "bash script.sh",
        "bash",
        "command -v git",
        '"$VENV/bin/python" -m pytest',
        'cd "$(git rev-parse --show-toplevel)" && ls',
        "python - <<'EOF'\nprint(1)\nEOF",
    ],
)
def test_ordinary_commands_are_read_and_find_nothing(command: str) -> None:
    reading = read(command)

    assert (reading.kinds, reading.unreadable) == (frozenset(), "")


@pytest.mark.parametrize(
    "command",
    [
        '"$TOOL" --version',
        "cat notes | sh",
        'bash -c "$STEPS"',
        'git push origin "$BRANCH"',
        "if true; then",
        "bash <(cat notes)",
        "echo " + "a" * MAX_CHARS,
    ],
)
def test_what_is_only_known_when_it_runs_is_said_to_be(command: str) -> None:
    assert read(command).unreadable


def test_the_mildest_action_of_a_line_does_not_decide() -> None:
    request = classify_destructive_tool_call("run_shell", {"command": "rm x; git reset --hard"})

    assert request is not None
    assert request.category == "git_reset_hard"
    assert request.also_categories == ("file_deletion",)
    assert _category('rm x; "$TOOL" y') == UNREADABLE_COMMAND_CATEGORY


@pytest.mark.parametrize(
    ("command", "level", "categories", "patterns"),
    [
        ('"$TOOL" x', "boundary", {UNREADABLE_COMMAND_CATEGORY}, []),
        ('"$TOOL" x', "auto", set(), ['"$TOOL" *']),
        ("rm x; git reset --hard", "boundary", {"git_reset_hard"}, []),
        ('rm x; "$TOOL" y', "auto", {"file_deletion"}, []),
    ],
)
@pytest.mark.asyncio
async def test_an_earlier_answer_does_not_cover_more_than_it_said(
    command: str, level: str, categories: set[str], patterns: list[str]
) -> None:
    asked: list[ApprovalRequest] = []

    async def _ask(request: ApprovalRequest) -> AccessAnswer:
        asked.append(request)
        return AccessAnswer(approved=False)

    gate = access_gate(
        _ask,
        level=lambda: level,
        work_dir=".",
        reversible=True,
        categories=categories,
        patterns=patterns,
    )

    await gate.evaluate("run_shell", {"command": command})

    assert len(asked) == 1


def test_an_unreadable_command_cannot_be_allowed_for_the_session() -> None:
    assert not is_session_grantable(UNREADABLE_COMMAND_CATEGORY)


@pytest.mark.asyncio
async def test_with_nobody_there_an_unreadable_command_runs_as_before() -> None:
    arguments = {"command": '"$TOOL" x'}

    assert await ApprovalGate(mode="prompt").evaluate("run_shell", arguments) == (None, None)
    _, strict = await ApprovalGate(mode="deny").evaluate("run_shell", arguments)

    assert strict is not None
    assert not strict.approved


def _no_parser() -> Any:
    return None


def _failing_parser() -> Any:
    class _Broken:
        def parse(self, _source: bytes) -> None:
            raise RuntimeError

    return _Broken()


@pytest.mark.parametrize(("parser", "unreadable"), [(_no_parser, False), (_failing_parser, True)])
def test_without_a_working_parser_the_text_patterns_still_apply(
    monkeypatch: pytest.MonkeyPatch, parser: Callable[[], Any], unreadable: bool
) -> None:
    monkeypatch.setattr(shell_reading, "_parser_or_none", parser)

    assert bool(read("ls").unreadable) is unreadable
    assert _category("git reset --hard") in {"git_reset_hard", UNREADABLE_COMMAND_CATEGORY}


def test_any_text_is_read_without_an_error() -> None:
    atoms = [*"abrm -f;&|<>(){}[]$`'\"\\\n#*?~=!+", "git ", "rm ", "<<", "EOF", "$("]
    atoms += ["bash -c ", "eval ", "if ", "for ", "do ", "done", "case ", "esac"]
    source = random.Random(1)  # noqa: S311 — repeatable test input

    with warnings.catch_warnings():
        warnings.simplefilter("ignore")
        for _ in range(3000):
            text = "".join(source.choices(atoms, k=source.randint(1, 60)))
            assert read(text).unreadable != "the command could not be read", repr(text)
