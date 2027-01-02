"""A turn whose program is killed keeps its finished steps, and the next one continues (#901)."""

from __future__ import annotations

import contextlib
import json
import os
import signal
import subprocess
import sys
import time
from pathlib import Path
from typing import Any

import pytest

from agent_forge.acp.protocol import build_replay_updates
from agent_forge.agent.cut_turn import (
    CUT_OFF_STATE,
    PENDING_TURN_KEY,
    begin_turn,
    end_turn,
    turn_in_flight,
)
from agent_forge.agent.journal import RunJournal
from agent_forge.agent.models import AgentConfig
from agent_forge.agent.open_calls import UNFINISHED_STEP_TEXT
from agent_forge.agent.persistence import save_run
from agent_forge.agent.session import DevSession, SessionStore
from agent_forge.llm.base import Message, Role
from agent_forge.outside_text import has_outside_text
from agent_forge.testing import init_repo

PROGRAM = Path(__file__).parent / "programs" / "cut_turn_program.py"


@pytest.fixture
def folder(tmp_path: Path) -> Path:
    return init_repo(tmp_path / "repo", {"app.py": "VALUE = 1\n"})


def _program(kind: str, phase: str, folder: Path) -> subprocess.Popen[str]:
    env = {k: v for k, v in os.environ.items() if not k.startswith("AGENT_FORGE_")}
    env |= {"HOME": str(folder.parent / "home"), "PYTHONPATH": str(PROGRAM.parents[3])}
    return subprocess.Popen(  # noqa: S603
        [sys.executable, str(PROGRAM), kind, phase, str(folder)],
        cwd=folder.parent,
        env=env,
        stdout=subprocess.PIPE,
        stderr=subprocess.STDOUT,
        text=True,
        start_new_session=True,
    )


def _killed_then_continued(kind: str, folder: Path) -> dict[str, Any]:
    """Kill the program with SIGKILL in its second step, then run it again."""
    first = _program(kind, "start", folder)
    try:
        deadline = time.monotonic() + 30
        while not list(folder.parent.rglob("hanging.txt")):
            assert first.poll() is None, first.communicate()[0]
            assert time.monotonic() < deadline, "the second step never started"
            time.sleep(0.05)
        first.kill()
        first.wait()
    finally:
        with contextlib.suppress(ProcessLookupError):
            os.killpg(first.pid, signal.SIGKILL)  # the sandbox stand-in's own command
        assert first.stdout is not None
        first.stdout.close()
    second = _program(kind, "continue", folder)
    out, _ = second.communicate(timeout=90)
    results = [line for line in out.splitlines() if line.startswith("RESULT ")]
    assert results, out
    return dict(json.loads(results[0].removeprefix("RESULT ")))


def _steps(updates: list[dict[str, Any]]) -> list[tuple[str, str]]:
    names = {u["toolCallId"]: u["title"] for u in updates if u["sessionUpdate"] == "tool_call"}
    return [
        (names[u["toolCallId"]], u["status"])
        for u in updates
        if u["sessionUpdate"] == "tool_call_update"
    ]


@pytest.mark.skipif(sys.platform == "win32", reason="needs SIGKILL")
class TestKilledProgram:
    def test_studio_shows_the_steps_and_the_next_message_continues(self, folder: Path) -> None:
        result = _killed_then_continued("acp", folder)

        assert _steps(result["shown"]) == [("write_file", "completed"), ("run_shell", "failed")]
        texts = [
            u["content"]["text"]
            for u in result["shown"]
            if "text" in str(u.get("content")) and u["sessionUpdate"].endswith("message_chunk")
        ]
        assert texts[0] == "Write the file"
        assert "cut off" in texts[-1]
        assert result["turns"] == [["Write the file", CUT_OFF_STATE], ["Go on", "completed"]]
        sent = result["sent"]
        assert sent[-1] == "user: Go on"
        assert "user: Write the file" in sent
        assert f"tool: {UNFINISHED_STEP_TEXT}" in sent
        assert (folder / "kept.txt").read_text(encoding="utf-8") == "kept\n"
        # Each turn keeps its own checkpoint, so either one can be rewound.
        turns = {cp["turn"] for cp in result["checkpoints"] if cp["kind"] == "turn"}
        assert turns == {1, 2}

    def test_the_terminal_shows_the_steps_and_continues(self, folder: Path) -> None:
        result = _killed_then_continued("chat", folder)

        shown = "\n".join(result["shown"])
        assert "The last turn was cut off when Agent Forge stopped: Write the file" in shown
        assert "Finished steps kept: 1\n  - write_file kept.txt" in shown
        assert result["turns"] == [["Write the file", CUT_OFF_STATE], ["Go on", "completed"]]
        assert result["sent"][-1] == "user: Go on"
        assert f"tool: {UNFINISHED_STEP_TEXT}" in result["sent"]

    def test_the_python_sdk_keeps_the_steps_and_continues(self, folder: Path) -> None:
        result = _killed_then_continued("sdk", folder)

        assert result["shown"] == [["Write the file", CUT_OFF_STATE]]
        assert result["turns"] == [["Write the file", CUT_OFF_STATE], ["Go on", "completed"]]
        sent = result["sent"]
        assert sent[-1] == "user: Go on"
        assert "user: Write the file" in sent
        assert f"tool: {UNFINISHED_STEP_TEXT}" in sent
        assert (folder / "kept.txt").read_text(encoding="utf-8") == "kept\n"

    def test_a_super_agent_turn_is_kept_under_its_own_role(self, folder: Path) -> None:
        result = _killed_then_continued("super", folder)

        assert "Finished steps kept: 1\n  - list_threads" in "\n".join(result["shown"])
        assert result["turns"][0] == ["list the threads", CUT_OFF_STATE]
        assert result["roles"] == {"1": "supervisor", "2": "agent"}

    @pytest.mark.parametrize("kind", ["thread", "retry"])
    def test_a_thread_shows_its_steps_and_continues_from_its_files(
        self, folder: Path, kind: str
    ) -> None:
        result = _killed_then_continued(kind, folder)

        assert result["shown"]["status"] == "failed"
        steps = [row["text"] for row in result["shown"]["conversation"] if row["role"] == "step"]
        assert steps[0] == "write_file kept.txt"
        task = next(text for text in result["sent"] if text.startswith("user: "))
        assert ("Go on" in task) == (kind == "thread")
        assert "- write_file kept.txt" in task
        assert result["after"]["status"] == "ready"
        branch = result["after"]["branch"]
        files = subprocess.run(  # noqa: S603
            ["git", "diff", "--name-only", f"main...{branch}"],  # noqa: S607
            cwd=folder,
            check=True,
            capture_output=True,
            text=True,
        ).stdout.split()
        # The work of both runs lands as one change; the user's folder is untouched.
        assert set(files) == {"kept.txt", "hanging.txt", "more.txt"}
        assert not (folder / "kept.txt").exists()


@pytest.fixture
def store(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> SessionStore:
    monkeypatch.setattr("agent_forge.agent.persistence.USER_CONFIG_DIR", tmp_path / "home")
    return SessionStore(tmp_path / "sessions")


def _killed(store: SessionStore, dev: DevSession) -> DevSession:
    """Save *dev* as a killed program would leave it, and load it again."""
    pending = dict(dev.metadata[PENDING_TURN_KEY])
    end_turn(dev)
    dev.metadata[PENDING_TURN_KEY] = pending
    store.save(dev)
    return store.load(dev.id)


class TestRecovery:
    def test_a_turn_that_still_runs_is_left_alone(
        self, tmp_path: Path, store: SessionStore
    ) -> None:
        dev = DevSession(repo_path=str(tmp_path))
        begin_turn(dev, "Build it")
        store.save(dev)

        loaded = store.load(dev.id)
        assert loaded.turns == []
        texts = [item["update"]["content"]["text"] for item in build_replay_updates(loaded)]
        assert texts[0] == "Build it"
        assert "still running in another" in texts[1]
        end_turn(dev)

    def test_a_turn_killed_before_its_first_step_keeps_its_prompt(
        self, tmp_path: Path, store: SessionStore
    ) -> None:
        dev = DevSession(repo_path=str(tmp_path))
        begin_turn(dev, "Build it")

        loaded = _killed(store, dev)
        assert [(t.prompt, t.state) for t in loaded.turns] == [("Build it", CUT_OFF_STATE)]
        assert [m.content for m in loaded.messages] == ["Build it"]
        assert loaded.metadata["last_outcome"] == "stopped"

    def test_a_session_saved_by_an_older_version_keeps_its_prompt(
        self, tmp_path: Path, store: SessionStore
    ) -> None:
        dev = DevSession(
            repo_path=str(tmp_path),
            metadata={PENDING_TURN_KEY: {"prompt": "Run it", "started_at": "x"}},
        )
        store.save(dev)
        assert [t.prompt for t in store.load(dev.id).turns] == ["Run it"]

    def test_a_turn_recorded_just_before_the_kill_is_not_recorded_twice(
        self, tmp_path: Path, store: SessionStore
    ) -> None:
        dev = DevSession(repo_path=str(tmp_path))
        begin_turn(dev, "Build it")
        run = dev.prepare_next_run("Build it", config=AgentConfig())
        run.messages.append(Message(role=Role.ASSISTANT, content="Built."))
        dev.record_turn(prompt="Build it", run=run)

        loaded = _killed(store, dev)
        assert [t.response for t in loaded.turns] == ["Built."]
        assert PENDING_TURN_KEY not in loaded.metadata

    def test_a_kept_turn_can_be_rewound(self, tmp_path: Path, store: SessionStore) -> None:
        dev = DevSession(repo_path=str(tmp_path))
        run = dev.prepare_next_run("First", config=AgentConfig())
        run.messages += [Message(role=Role.USER, content="First")]
        run.messages += [Message(role=Role.ASSISTANT, content="One.")]
        dev.record_turn(prompt="First", run=run)
        begin_turn(dev, "Second")
        run = dev.prepare_next_run("Second", config=AgentConfig())
        run.messages.append(Message(role=Role.ASSISTANT, content="Working on it."))
        save_run(run)

        loaded = _killed(store, dev)
        assert [m.content for m in loaded.messages][-2:] == ["Second", "Working on it."]
        loaded.rewind_to(1)
        assert [m.content for m in loaded.messages] == ["First", "One."]

    def test_a_failed_turn_leaves_nothing_in_flight(
        self, tmp_path: Path, store: SessionStore
    ) -> None:
        dev = DevSession(repo_path=str(tmp_path))
        with (
            pytest.raises(RuntimeError),
            turn_in_flight(dev, "Build it", lambda: store.save(dev)),
        ):
            raise RuntimeError("no key")
        assert store.load(dev.id).turns == []

    def test_a_run_id_that_is_a_path_is_ignored(self, tmp_path: Path, store: SessionStore) -> None:
        dev = DevSession(
            repo_path=str(tmp_path),
            metadata={PENDING_TURN_KEY: {"prompt": "Run it", "run_id": "../../secret"}},
        )
        store.save(dev)
        assert [t.prompt for t in store.load(dev.id).turns] == ["Run it"]


def test_a_turn_killed_after_outside_text_stays_marked(tmp_path: Path, store: SessionStore) -> None:
    dev = DevSession(repo_path=str(tmp_path))
    begin_turn(dev, "Read it")
    run = dev.prepare_next_run("Read it", config=AgentConfig())
    # The run as saved at its start: nothing read yet. The journal has what came next.
    save_run(run)
    RunJournal(run.id).append(
        "action_result",
        {
            "tool_call_id": "c1",
            "idempotency_key": "k1",
            "tool_name": "web_fetch",
            "outside_text": True,
            "result": {"output": "A page.", "exit_code": 0},
        },
        iteration=1,
    )

    assert has_outside_text(_killed(store, dev))
