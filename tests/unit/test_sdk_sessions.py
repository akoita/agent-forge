"""Tests for multi-turn SDK sessions (#574)."""

from __future__ import annotations

from pathlib import Path

import pytest

from agent_forge import Agent, Message, Session
from agent_forge.testing import FolderSandbox, ScriptedModel, call, init_repo, reply


@pytest.fixture(autouse=True)
def _isolated_home(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("HOME", str(tmp_path / "home"))
    monkeypatch.setenv("AGENT_FORGE_SKILLS_ENABLED", "false")


def _agent(model: ScriptedModel) -> Agent:
    return Agent(
        provider="anthropic",
        model="claude-haiku-5-5",
        api_key="unused",
        provider_factory=model.factory,
        sandbox_factory=FolderSandbox.factory,
        max_iterations=5,
    )


def _texts(messages: list[Message]) -> str:
    return "\n".join(m.content or "" for m in messages)


def test_second_turn_sees_the_first(tmp_path: Path) -> None:
    repo = init_repo(tmp_path / "repo", {"name.txt": "Ada\n"})
    model = ScriptedModel(
        [call("read_file", path="name.txt"), reply("The name is Ada."), reply("Ada has 3 letters.")]
    )
    sessions = tmp_path / "sessions"
    with _agent(model).session(repo=repo, sessions_dir=sessions) as chat:
        assert isinstance(chat, Session)
        first = chat.send_sync("What name is in name.txt?")
        second = chat.send_sync("How many letters?")

        assert first.message == "The name is Ada."
        assert second.message == "Ada has 3 letters."
        history = _texts(model.requests[-1])
        assert "What name is in name.txt?" in history
        assert "The name is Ada." in history
        assert [t.prompt for t in chat.turns] == ["What name is in name.txt?", "How many letters?"]
        assert chat.turns[1].reply == "Ada has 3 letters."
        assert (sessions / chat.id / "session.json").is_file()
        # The system prompt is not repeated per turn.
        assert sum(m.role.value == "system" for m in model.requests[-1]) == 1
        assert "[Run status]" not in history


def test_resume_continues_the_conversation(tmp_path: Path) -> None:
    repo = init_repo(tmp_path / "repo", {"a.txt": "A"})
    sessions = tmp_path / "sessions"
    model = ScriptedModel([reply("Noted: blue."), reply("You said blue.")])
    agent = _agent(model)
    session_id = ""
    with agent.session(repo=repo, sessions_dir=sessions) as chat:
        chat.send_sync("My favourite colour is blue.")
        session_id = chat.id

    resumed = agent.session(resume=session_id, sessions_dir=sessions)
    result = resumed.send_sync("What did I say?")
    assert result.message == "You said blue."
    assert "favourite colour is blue" in _texts(model.requests[-1])
    assert len(resumed.turns) == 2
    assert resumed.workspace == str(repo.resolve())


def test_scratch_session_edits_persist_between_turns_then_close() -> None:
    model = ScriptedModel(
        [
            call("write_file", path="todo.md", content="- milk\n"),
            reply("Added."),
            call("read_file", path="todo.md"),
            reply("You have milk."),
        ]
    )
    chat = _agent(model).session(files={"README.md": "todo app\n"}, persist=False)
    chat.send_sync("Add milk to todo.md")
    assert (Path(chat.workspace) / "todo.md").is_file()
    chat.send_sync("What is on the list?")
    assert "milk" in _texts(model.requests[-1])
    chat.close()
    assert not Path(chat.workspace).exists()
    with pytest.raises(RuntimeError, match="closed"):
        chat.send_sync("more")


async def test_async_send_and_typed_turns(tmp_path: Path) -> None:
    repo = init_repo(tmp_path / "repo", {"a.txt": "A"})
    model = ScriptedModel([call("submit_result", result=3), reply("3")])
    async with _agent(model).session(repo=repo, persist=False) as chat:
        result = await chat.send("Count to 3", output_type=int)
    assert result.output == 3


def test_bad_arguments(tmp_path: Path) -> None:
    agent = _agent(ScriptedModel([]))
    with pytest.raises(ValueError, match="without repo"):
        agent.session(repo=tmp_path, files={"a": "b"})
    with pytest.raises(ValueError, match="own folder"):
        agent.session(resume="x", repo=tmp_path)
    with pytest.raises(FileNotFoundError):
        agent.session(resume="missing", sessions_dir=tmp_path)
