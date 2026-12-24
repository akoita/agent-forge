"""Workspace checkpoints and rewind for interactive sessions (ADR-034, #339)."""

from __future__ import annotations

import asyncio
import json
import os
import subprocess
from concurrent.futures import ThreadPoolExecutor
from typing import TYPE_CHECKING, Any

import pytest

from agent_forge.acp import ACPServer, ACPSession
from agent_forge.agent.models import AgentConfig, AgentRun, RunState
from agent_forge.agent.session import SessionStore
from agent_forge.llm.base import Message, Role
from agent_forge.orchestration.events import Event, EventType
from agent_forge.workspace_history import store as cp_module
from agent_forge.workspace_history.store import CheckpointStore, git_available

if TYPE_CHECKING:
    from pathlib import Path

    from agent_forge.agent.approvals import ApprovalGate
    from agent_forge.agent.budget import CancellationToken
    from agent_forge.config import ForgeConfig
    from agent_forge.orchestration.events import EventBus

pytestmark = pytest.mark.skipif(not git_available(), reason="git is not installed")


def _tree(folder: Path) -> dict[str, tuple[bytes, int]]:
    """Every file under *folder* (except .git) with its bytes and mode."""
    out = {}
    for path in sorted(folder.rglob("*")):
        rel = path.relative_to(folder).as_posix()
        if path.is_file() and not rel.startswith(".git/"):
            out[rel] = (path.read_bytes(), path.stat().st_mode & 0o777)
    return out


class TestCheckpointStore:
    def test_patch_since_applies_to_the_start(self, tmp_path: Path) -> None:
        """The patch holds edits, binary files and deletions, and git can apply it."""
        ws, copy = tmp_path / "ws", tmp_path / "copy"
        for folder in (ws, copy):
            folder.mkdir()
            (folder / "edit.txt").write_text("one\n")
            (folder / "gone.txt").write_text("bye\n")
        store = CheckpointStore(ws, tmp_path / "store")
        start = store.snapshot("s", turn=0, kind="turn")
        assert start is not None
        assert store.patch_since(start.id) == ""
        (ws / "edit.txt").write_text("two\n")
        (ws / "image.bin").write_bytes(bytes(range(256)))
        (ws / "gone.txt").unlink()
        subprocess.run(
            ["git", "apply", "-"],  # noqa: S607
            cwd=copy,
            input=store.patch_since(start.id).encode(),
            check=True,
        )
        assert _tree(copy) == _tree(ws)

    def test_two_windows_on_one_folder_take_turns(self, tmp_path: Path) -> None:
        """Each window has its own store object over the same git index."""
        ws = tmp_path / "ws"
        ws.mkdir()
        for n in range(20):
            (ws / f"f{n}.txt").write_text("x" * 1000)
        stores = [CheckpointStore(ws, tmp_path / "store") for _ in range(6)]
        with ThreadPoolExecutor(len(stores)) as pool:
            taken = list(
                pool.map(lambda i: stores[i].snapshot(f"s{i}", turn=1, kind="turn"), range(6))
            )
        assert all(taken)

    def test_restore_is_byte_for_byte(self, tmp_path: Path) -> None:
        ws = tmp_path / "ws"
        (ws / "src").mkdir(parents=True)
        (ws / "crlf.txt").write_bytes(b"one\r\ntwo\r\n")
        (ws / "blob.bin").write_bytes(bytes(range(256)))
        (ws / "src" / "run.sh").write_text("#!/bin/sh\necho hi\n")
        os.chmod(ws / "src" / "run.sh", 0o755)  # noqa: S103 - an executable script
        # Line-ending rules in the folder must not change what is restored.
        (ws / ".gitattributes").write_text("* text=auto eol=lf\n")
        store = CheckpointStore(ws, tmp_path / "store")
        before = _tree(ws)
        first = store.snapshot("s1", turn=1, kind="turn", label="go")
        assert first is not None

        (ws / "crlf.txt").write_bytes(b"changed\n")
        (ws / "blob.bin").unlink()
        os.chmod(ws / "src" / "run.sh", 0o644)
        (ws / "src" / "new").mkdir()
        (ws / "src" / "new" / "file.py").write_text("x = 1\n")

        result = store.restore(first.id)
        assert _tree(ws) == before
        assert sorted(result.deleted) == ["src/new/file.py"]
        assert not (ws / "src" / "new").exists()
        assert result.undo is not None and result.undo.kind == "rewind"

        # The rewind itself can be undone.
        store.restore(result.undo.id)
        assert (ws / "crlf.txt").read_bytes() == b"changed\n"
        assert (ws / "src" / "new" / "file.py").is_file()

    def test_ignored_and_large_files_are_left_alone(
        self, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        monkeypatch.setattr(cp_module, "MAX_FILE_BYTES", 100)
        ws = tmp_path / "ws"
        (ws / "build").mkdir(parents=True)
        (ws / ".gitignore").write_text("build/\n")
        (ws / "build" / "out.js").write_text("old")
        (ws / "big.dat").write_bytes(b"a" * 200)
        store = CheckpointStore(ws, tmp_path / "store")
        first = store.snapshot("s1", turn=1, kind="turn")
        assert first is not None and first.skipped == ["big.dat"]
        (ws / "build" / "out.js").write_text("new")
        (ws / "big.dat").write_bytes(b"b" * 200)
        store.restore(first.id)
        assert (ws / "build" / "out.js").read_text() == "new"
        assert (ws / "big.dat").read_bytes() == b"b" * 200

    def test_edit_checkpoints_only_when_files_change(self, tmp_path: Path) -> None:
        ws = tmp_path / "ws"
        ws.mkdir()
        (ws / "a.txt").write_text("a")
        store = CheckpointStore(ws, tmp_path / "store")
        store.snapshot("s1", turn=1, kind="turn")
        assert store.snapshot("s1", turn=1, kind="edit", only_if_changed=True) is None
        (ws / "a.txt").write_text("b")
        edit = store.snapshot(
            "s1", turn=1, kind="edit", tool_call_id="call-3", only_if_changed=True
        )
        assert edit is not None and edit.tool_call_id == "call-3"
        assert [c.kind for c in store.list_checkpoints("s1")] == ["edit", "turn"]
        assert store.list_checkpoints("other") == []

    def test_the_users_repository_is_untouched(self, tmp_path: Path) -> None:
        ws = tmp_path / "ws"
        ws.mkdir()
        names = ("GIT_AUTHOR_NAME", "GIT_AUTHOR_EMAIL", "GIT_COMMITTER_NAME", "GIT_COMMITTER_EMAIL")
        env = {**os.environ, **dict.fromkeys(names, "t")}

        def git(*args: str) -> str:
            return subprocess.run(  # noqa: S603
                ["git", *args],  # noqa: S607
                cwd=ws,
                env=env,
                check=True,
                capture_output=True,
                text=True,
            ).stdout

        git("init", "-q")
        (ws / "a.txt").write_text("a")
        git("add", "a.txt")
        git("commit", "-qm", "init")
        (ws / "a.txt").write_text("edited")
        status_before = git("status", "--porcelain")
        head_before = git("rev-parse", "HEAD")
        store = CheckpointStore(ws, tmp_path / "store")
        cp = store.snapshot("s1", turn=1, kind="turn")
        assert cp is not None
        (ws / "a.txt").write_text("agent")
        store.restore(cp.id)
        assert (ws / "a.txt").read_text() == "edited"
        assert git("status", "--porcelain") == status_before
        assert git("rev-parse", "HEAD") == head_before
        assert "agentforge" not in git("for-each-ref")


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


class TestRewindThroughACP:
    @pytest.mark.asyncio
    async def test_rewinding_a_turn_restores_files_and_conversation(self, tmp_path: Path) -> None:
        ws = tmp_path / "ws"
        ws.mkdir()
        (ws / "keep.txt").write_bytes(b"original\r\n")
        (ws / "doomed.txt").write_text("delete me")

        edits = {
            "first": lambda: (ws / "keep.txt").write_bytes(b"turn one\r\n"),
            "second": lambda: (
                (ws / "keep.txt").write_bytes(b"turn two\n"),
                (ws / "doomed.txt").unlink(),
                (ws / "created.bin").write_bytes(b"\x00\xff"),
            ),
        }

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
            await bus.publish(
                Event(
                    EventType.TOOL_CALLED,
                    run.id,
                    data={"tool_name": "write_file", "tool_call_id": "t1"},
                )
            )
            edits[prompt_text]()
            await bus.publish(
                Event(
                    EventType.TOOL_COMPLETED,
                    run.id,
                    data={"tool_name": "write_file", "tool_call_id": "t1"},
                )
            )
            assert session.dev_session is not None
            run.messages = [
                *session.dev_session.messages,
                Message(role=Role.USER, content=prompt_text),
                Message(role=Role.ASSISTANT, content=f"done {prompt_text}"),
            ]
            run.state = RunState.COMPLETED
            return run

        reader, writer = _QueueReader(), _QueueWriter()
        server = ACPServer(
            approval_mode="auto",
            run_executor=_executor,
            session_store=SessionStore(tmp_path / "sessions"),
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
            for n, prompt in enumerate(("first", "second"), start=3):
                resp = await call(
                    n,
                    "session/prompt",
                    {"sessionId": sid, "prompt": [{"type": "text", "text": prompt}]},
                )
                assert resp["result"]["stopReason"] == "end_turn"
            listed = (await call(5, "_agentforge/checkpoints/list", {"sessionId": sid}))["result"]
            kinds = [(c["turn"], c["kind"]) for c in listed["checkpoints"]]
            assert kinds == [(2, "edit"), (2, "turn"), (1, "edit"), (1, "turn")]
            # Edit checkpoints name the tool call that made them.
            assert all(
                c["toolCallId"].startswith("call-")
                for c in listed["checkpoints"]
                if c["kind"] == "edit"
            )
            turn_two = next(
                c for c in listed["checkpoints"] if c["turn"] == 2 and c["kind"] == "turn"
            )
            after_first = {"keep.txt": b"turn one\r\n", "doomed.txt": b"delete me"}

            unknown = await call(
                6, "_agentforge/rewind", {"sessionId": sid, "checkpointId": "nope", "scope": "both"}
            )
            assert "error" in unknown

            resp = await call(
                7,
                "_agentforge/rewind",
                {"sessionId": sid, "checkpointId": turn_two["id"], "scope": "both"},
            )
            result = resp["result"]
            assert result["turnsKept"] == 1
            assert result["prompt"] == "second"
            assert sorted(result["deleted"]) == ["created.bin"]
            assert {p.name: p.read_bytes() for p in ws.iterdir()} == after_first
            session = server._sessions[sid]
            assert session.dev_session is not None
            assert [t.prompt for t in session.dev_session.turns] == ["first"]
            assert session.dev_session.messages[-1].content == "done first"
            assert session.dev_session.metadata["archived_turns"][0]["prompt"] == "second"
        finally:
            await reader.close()
            await asyncio.wait_for(task, timeout=5.0)

    @pytest.mark.asyncio
    async def test_rejecting_one_hunk_keeps_the_others(self, tmp_path: Path) -> None:
        ws = tmp_path / "ws"
        ws.mkdir()
        original = "".join(f"line {n}\n" for n in range(1, 21))
        (ws / "app.py").write_text(original)
        edited = original.replace("line 2\n", "line two\n").replace("line 18\n", "line 18!\n")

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
            (ws / "app.py").write_text(edited)
            await bus.publish(Event(EventType.TOOL_COMPLETED, run.id, data=data))
            run.state = RunState.COMPLETED
            return run

        reader, writer = _QueueReader(), _QueueWriter()
        server = ACPServer(
            approval_mode="auto",
            run_executor=_executor,
            session_store=SessionStore(tmp_path / "sessions"),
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
            await call(
                3, "session/prompt", {"sessionId": sid, "prompt": [{"type": "text", "text": "go"}]}
            )
            diff = (await call(4, "_agentforge/checkpoints/diff", {"sessionId": sid}))["result"]
            assert diff["enabled"] is True
            (app,) = diff["files"]
            assert app["path"] == "app.py" and app["turn"] == 1
            first, second = app["hunks"]

            rejected = await call(
                5, "_agentforge/hunks/reject", {"sessionId": sid, "hunks": [first["id"]]}
            )
            assert rejected["result"] == {"applied": [first["id"]], "stale": []}
            assert (ws / "app.py").read_text() == original.replace("line 18\n", "line 18!\n")

            accepted = await call(
                6, "_agentforge/hunks/accept", {"sessionId": sid, "hunks": [second["id"]]}
            )
            assert accepted["result"]["applied"] == [second["id"]]
            after = (await call(7, "_agentforge/checkpoints/diff", {"sessionId": sid}))["result"]
            assert after["files"] == []
            assert (ws / "app.py").read_text() == original.replace("line 18\n", "line 18!\n")

            empty = await call(8, "_agentforge/hunks/reject", {"sessionId": sid, "hunks": []})
            assert "error" in empty
        finally:
            await reader.close()
            await asyncio.wait_for(task, timeout=5.0)
