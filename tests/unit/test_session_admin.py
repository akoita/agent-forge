"""Rename, fork and turn outcomes for Studio's session sidebar (#344)."""

from __future__ import annotations

import asyncio
import json
from typing import TYPE_CHECKING, Any

import pytest

from agent_forge.acp import ACPServer, ACPSession
from agent_forge.acp.session_admin import (
    SessionAdminError,
    clean_title,
    fork_title,
    turn_outcome,
)
from agent_forge.agent.models import AgentConfig, AgentRun, RunState
from agent_forge.agent.session import DevSession, SessionStore
from agent_forge.llm.base import Message, Role
from agent_forge.orchestration.events import Event, EventType
from agent_forge.workspace_history.store import git_available

if TYPE_CHECKING:
    from pathlib import Path

    from agent_forge.agent.approvals import ApprovalGate
    from agent_forge.agent.budget import CancellationToken
    from agent_forge.config import ForgeConfig
    from agent_forge.orchestration.events import EventBus


class TestHelpers:
    def test_titles_are_one_trimmed_line(self) -> None:
        assert clean_title("  Fix   the\nlogin  ") == "Fix the login"
        with pytest.raises(SessionAdminError):
            clean_title("   ")
        with pytest.raises(SessionAdminError):
            clean_title("x" * 121)

    def test_fork_titles_do_not_stack(self) -> None:
        assert fork_title("Add tests") == "Fork of Add tests"
        assert fork_title("Fork of Add tests") == "Fork of Add tests"
        assert fork_title("") == "Fork of Untitled session"

    @pytest.mark.parametrize(
        ("state", "receipt", "expected"),
        [
            ("completed", {"verification": {"passed": True}}, "verified"),
            ("completed", {"verification": {"passed": False}}, "failed"),
            ("completed", {"verification": None}, "done"),
            ("completed", None, "done"),
            ("failed", {"verification": {"passed": True}}, "failed"),
            ("cancelled", None, "stopped"),
        ],
    )
    def test_turn_outcome(self, state: str, receipt: dict[str, Any] | None, expected: str) -> None:
        assert turn_outcome(state, receipt) == expected


def _session_with_turns(tmp_path: Path, count: int) -> DevSession:
    dev = DevSession(repo_path=str(tmp_path), id="sess_source", title="Source")
    for n in range(1, count + 1):
        run = AgentRun(task=f"p{n}", repo_path=str(tmp_path), config=AgentConfig())
        run.messages = [
            *dev.messages,
            Message(role=Role.USER, content=f"p{n}"),
            Message(role=Role.ASSISTANT, content=f"r{n}"),
        ]
        run.state = RunState.COMPLETED
        dev.record_turn(prompt=f"p{n}", run=run)
    dev.metadata["last_outcome"] = "verified"
    return dev


class TestDevSessionFork:
    def test_fork_keeps_turns_and_leaves_the_source_alone(self, tmp_path: Path) -> None:
        source = _session_with_turns(tmp_path, 3)
        child = source.fork("sess_child", 2)
        assert [t.prompt for t in child.turns] == ["p1", "p2"]
        assert [m.content for m in child.messages] == ["p1", "r1", "p2", "r2"]
        assert child.metadata["forked_from"] == {"session_id": "sess_source", "turn": 2}
        assert "archived_turns" not in child.metadata
        assert "last_outcome" not in child.metadata
        assert len(source.turns) == 3 and len(source.messages) == 6

    def test_listing_shows_outcome_and_origin(self, tmp_path: Path) -> None:
        store = SessionStore(tmp_path / "sessions")
        source = _session_with_turns(tmp_path, 2)
        store.save(source)
        store.save(source.fork("sess_child", 1))
        by_id = {s.id: s for s in store.list_sessions()}
        assert by_id["sess_source"].last_outcome == "verified"
        assert by_id["sess_child"].forked_from == "sess_source"
        assert by_id["sess_child"].last_outcome == ""


class _QueueReader:
    def __init__(self) -> None:
        self._queue: asyncio.Queue[bytes] = asyncio.Queue()

    async def feed(self, obj: dict[str, Any]) -> None:
        await self._queue.put((json.dumps(obj) + "\n").encode("utf-8"))

    async def close(self) -> None:
        await self._queue.put(b"")

    async def readline(self) -> bytes:
        return await self._queue.get()


class _QueueWriter:
    def __init__(self) -> None:
        self.messages: asyncio.Queue[dict[str, Any]] = asyncio.Queue()
        self._buffer = bytearray()

    def write(self, data: bytes) -> None:
        self._buffer.extend(data)
        while b"\n" in self._buffer:
            line, _, rest = self._buffer.partition(b"\n")
            self._buffer = bytearray(rest)
            if line.strip():
                self.messages.put_nowait(json.loads(line))

    async def drain(self) -> None:
        return None

    def close(self) -> None:
        return None


@pytest.mark.skipif(not git_available(), reason="git is not installed")
class TestForkThroughACP:
    @pytest.mark.asyncio
    async def test_a_fork_starts_with_that_turns_files_and_history(self, tmp_path: Path) -> None:
        ws = tmp_path / "ws"
        ws.mkdir()
        (ws / "app.py").write_text("v0\n")

        async def _executor(
            session: ACPSession,
            prompt_text: str,
            cfg: ForgeConfig,
            agent_cfg: AgentConfig,
            bus: EventBus,
            gate: ApprovalGate,
            token: CancellationToken,
        ) -> AgentRun:
            del cfg, agent_cfg, gate, token
            run = AgentRun(task=prompt_text, repo_path=session.cwd, config=AgentConfig())
            data = {"tool_name": "write_file", "tool_call_id": "t1"}
            await bus.publish(Event(EventType.TOOL_CALLED, run.id, data=data))
            (ws / "app.py").write_text(f"{prompt_text}\n")
            if prompt_text == "second":
                (ws / "extra.py").write_text("x\n")
            await bus.publish(Event(EventType.TOOL_COMPLETED, run.id, data=data))
            assert session.dev_session is not None
            run.messages = [
                *session.dev_session.messages,
                Message(role=Role.USER, content=prompt_text),
                Message(role=Role.ASSISTANT, content=f"did {prompt_text}"),
            ]
            run.state = RunState.COMPLETED
            return run

        reader, writer = _QueueReader(), _QueueWriter()
        store = SessionStore(tmp_path / "sessions")
        server = ACPServer(
            approval_mode="auto",
            run_executor=_executor,
            session_store=store,
            checkpoints_enabled=True,
        )

        async def call(req_id: int, method: str, params: dict[str, Any]) -> dict[str, Any]:
            await reader.feed({"jsonrpc": "2.0", "id": req_id, "method": method, "params": params})
            while True:
                msg = await asyncio.wait_for(writer.messages.get(), timeout=10.0)
                if msg.get("id") == req_id:
                    return msg

        task = asyncio.create_task(server.serve(reader, writer))
        try:
            await call(1, "initialize", {})
            sid = (await call(2, "session/new", {"cwd": str(ws)}))["result"]["sessionId"]
            for n, prompt in enumerate(("first", "second", "third"), start=3):
                await call(
                    n,
                    "session/prompt",
                    {"sessionId": sid, "prompt": [{"type": "text", "text": prompt}]},
                )

            listed = (await call(6, "session/list", {"cwd": str(ws)}))["result"]["sessions"]
            assert listed[0]["_meta"]["outcome"] == "done"

            bad = await call(7, "_agentforge/session/fork", {"sessionId": sid, "turn": 9})
            assert "error" in bad

            fork = (await call(8, "_agentforge/session/fork", {"sessionId": sid, "turn": 1}))[
                "result"
            ]
            assert fork["code"] == "restored"
            assert fork["turnsKept"] == 1
            assert fork["deleted"] == ["extra.py"]
            assert (ws / "app.py").read_text() == "first\n"
            assert not (ws / "extra.py").exists()

            loaded = await call(9, "session/load", {"sessionId": fork["sessionId"], "cwd": str(ws)})
            assert "result" in loaded
            child = server._sessions[fork["sessionId"]].dev_session
            assert child is not None
            assert [t.prompt for t in child.turns] == ["first"]
            assert child.title == "Fork of first"
            # The source keeps every turn.
            assert len(store.load(sid).turns) == 3

            # The fork's next turn continues from the restored files.
            resp = await call(
                10,
                "session/prompt",
                {"sessionId": fork["sessionId"], "prompt": [{"type": "text", "text": "again"}]},
            )
            assert resp["result"]["stopReason"] == "end_turn"
            assert [t.prompt for t in child.turns] == ["first", "again"]

            # Forking only the conversation leaves the folder alone.
            talk = (
                await call(
                    11,
                    "_agentforge/session/fork",
                    {"sessionId": sid, "turn": 2, "code": False},
                )
            )["result"]
            assert talk["code"] == "kept"
            assert (ws / "app.py").read_text() == "again\n"

            renamed = await call(
                12,
                "_agentforge/session/rename",
                {"sessionId": talk["sessionId"], "title": " A  B "},
            )
            assert renamed["result"]["title"] == "A B"
            assert store.load(talk["sessionId"]).title == "A B"
            empty = await call(13, "_agentforge/session/rename", {"sessionId": sid, "title": " "})
            assert "error" in empty
        finally:
            await reader.close()
            await asyncio.wait_for(task, timeout=5.0)
