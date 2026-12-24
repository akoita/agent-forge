"""Undo and rewind shared by Studio and the terminal chat (ADR-034, ADR-063)."""

from __future__ import annotations

import subprocess
import sys
from pathlib import Path

import pytest

from agent_forge.agent.chat_rewind import REWIND_USAGE, rewind_command, undo_command
from agent_forge.agent.session import DevSession, SessionTurn
from agent_forge.workspace_history import CheckpointError, WorkspaceHistory, git_available

pytestmark = pytest.mark.skipif(not git_available(), reason="needs git")


@pytest.fixture
def folder(tmp_path: Path) -> Path:
    root = tmp_path / "proj"
    root.mkdir()
    (root / "a.txt").write_text("v0\n")
    return root


@pytest.fixture
def session(folder: Path) -> DevSession:
    return DevSession(repo_path=str(folder), id="s1")


async def _turn(
    history: WorkspaceHistory, session: DevSession, files: dict[str, str], prompt: str = "p"
) -> None:
    """One finished turn whose tool call wrote *files*."""
    number = len(session.turns) + 1
    await history.before_turn(session.id, session.repo_path, number, prompt)
    for name, text in files.items():
        (Path(session.repo_path) / name).write_text(text)
    await history.after_tool(session.id, session.repo_path, number, "write_file", f"c{number}")
    await history.end_turn(session.id, session.repo_path, number)
    session.turns.append(SessionTurn(turn_index=number - 1, prompt=prompt, response="ok"))


async def test_undo_survives_a_restart_and_keeps_other_edits(
    folder: Path, session: DevSession
) -> None:
    await _turn(WorkspaceHistory(), session, {"a.txt": "v1\n", "new.txt": "x\n"})
    (folder / "mine.txt").write_text("my own edit\n")

    result = await WorkspaceHistory().undo_last_turn(session, str(folder))

    assert (result.turn, result.restored, result.deleted) == (1, ["a.txt"], ["new.txt"])
    assert (folder / "a.txt").read_text() == "v0\n"
    assert (folder / "mine.txt").read_text() == "my own edit\n"


async def test_undo_walks_back_turn_by_turn(folder: Path, session: DevSession) -> None:
    history = WorkspaceHistory()
    await _turn(history, session, {"a.txt": "v1\n"})
    await _turn(history, session, {"a.txt": "v2\n"})
    await _turn(history, session, {})

    turns = [(await history.undo_last_turn(session, str(folder))).turn for _ in range(3)]

    assert turns == [2, 1, None]
    assert (folder / "a.txt").read_text() == "v0\n"


async def test_undo_refuses_a_file_changed_since(folder: Path, session: DevSession) -> None:
    history = WorkspaceHistory()
    await _turn(history, session, {"a.txt": "v1\n"})
    (folder / "a.txt").write_text("edited by hand\n")

    text, payload = await undo_command(history, session, force=False)

    assert payload["conflicts"] == ["a.txt"]
    assert "/undo --force" in text
    assert (folder / "a.txt").read_text() == "edited by hand\n"
    await undo_command(history, session, force=True)
    assert (folder / "a.txt").read_text() == "v0\n"


async def test_undo_after_a_rewind_skips_the_turns_it_took_back(
    folder: Path, session: DevSession
) -> None:
    history = WorkspaceHistory()
    await _turn(history, session, {"a.txt": "v1\n"})
    await _turn(history, session, {"a.txt": "v2\n"})
    points = await history.turn_checkpoints(session, str(folder))
    await history.rewind(session, str(folder), points[2].id, "code")

    result = await history.undo_last_turn(session, str(folder))

    assert result.turn == 1
    assert (folder / "a.txt").read_text() == "v0\n"


async def test_taking_back_an_undo_makes_the_turn_undoable_again(
    folder: Path, session: DevSession
) -> None:
    history = WorkspaceHistory()
    await _turn(history, session, {"a.txt": "v1\n"})
    await history.undo_last_turn(session, str(folder))

    text, _ = await rewind_command(history, session, ["undo"])

    assert text.startswith("Took back")
    assert (folder / "a.txt").read_text() == "v1\n"
    assert (await history.undo_last_turn(session, str(folder))).turn == 1


async def test_rewind_command_goes_back_to_before_a_turn(folder: Path, session: DevSession) -> None:
    history = WorkspaceHistory()
    await _turn(history, session, {"a.txt": "v1\n"}, "first")
    await _turn(history, session, {"a.txt": "v2\n"}, "second")

    listing, none = await rewind_command(history, session, [])
    text, result = await rewind_command(history, session, ["2"])

    assert none is None
    assert "1. first" in listing
    assert "2. second" in listing
    assert result is not None
    assert (folder / "a.txt").read_text() == "v1\n"
    assert [turn.prompt for turn in session.turns] == ["first"]
    assert "conversation back to turn 1" in text
    assert "The prompt was: second" in text


@pytest.mark.parametrize(
    ("flag", "content", "turns"), [("--code", "v0\n", 1), ("--conversation", "v1\n", 0)]
)
async def test_rewind_scopes(
    folder: Path, session: DevSession, flag: str, content: str, turns: int
) -> None:
    history = WorkspaceHistory()
    await _turn(history, session, {"a.txt": "v1\n"})

    await rewind_command(history, session, ["1", flag])

    assert (folder / "a.txt").read_text() == content
    assert len(session.turns) == turns


@pytest.mark.parametrize("args", [["x"], ["1", "2"], ["1", "--code", "--conversation"]])
async def test_bad_rewind_arguments_change_nothing(
    folder: Path, session: DevSession, args: list[str]
) -> None:
    history = WorkspaceHistory()
    await _turn(history, session, {"a.txt": "v1\n"})

    assert await rewind_command(history, session, args) == (REWIND_USAGE, None)
    assert (folder / "a.txt").read_text() == "v1\n"


async def test_without_git_undo_says_so(session: DevSession) -> None:
    off = WorkspaceHistory(enabled=False)
    await off.before_turn(session.id, session.repo_path, 1, "p")

    with pytest.raises(CheckpointError, match="needs git"):
        await off.undo_last_turn(session, session.repo_path)
    text, _ = await undo_command(off, session, force=False)
    assert text == "Undo failed: Undo needs git"


def test_the_package_can_be_imported_first() -> None:
    """A fresh process may load it before ``agent_forge.agent``, which imports it."""
    subprocess.run([sys.executable, "-c", "import agent_forge.workspace_history"], check=True)
