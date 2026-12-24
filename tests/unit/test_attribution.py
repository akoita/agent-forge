"""Lines the agent wrote, for the editor gutter (ADR-034 §5, #341)."""

from __future__ import annotations

import asyncio
import json
import os
import subprocess
from pathlib import Path
from typing import TYPE_CHECKING, Any

import pytest

from agent_forge.acp import ACPServer, ACPSession
from agent_forge.agent.models import AgentConfig, AgentRun, RunState
from agent_forge.agent.session import SessionStore
from agent_forge.orchestration.events import Event, EventType
from agent_forge.workspace_history.store import git_available

if TYPE_CHECKING:
    from agent_forge.agent.approvals import ApprovalGate
    from agent_forge.agent.budget import CancellationToken
    from agent_forge.config import ForgeConfig
    from agent_forge.orchestration.events import EventBus

pytestmark = pytest.mark.skipif(not git_available(), reason="git is not installed")

ORIGINAL = "".join(f"line {n}\n" for n in range(1, 11))


class _Reader:
    def __init__(self) -> None:
        self.queue: asyncio.Queue[bytes] = asyncio.Queue()

    async def readline(self) -> bytes:
        return await self.queue.get()


class _Writer:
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


def _edit(path: Path, old: str, new: str) -> None:
    path.write_text(path.read_text().replace(old, new))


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
    app = Path(session.work_dir) / "app.py"
    run = AgentRun(task=prompt_text, repo_path=session.work_dir, config=AgentConfig())
    call_id = f"t-{prompt_text}"
    data = {"tool_name": "write_file", "tool_call_id": call_id}
    await bus.publish(Event(EventType.TOOL_CALLED, run.id, data=data))
    if prompt_text == "first":
        _edit(app, "line 2\n", "line two\nline two and a half\n")
    else:
        app.write_text(app.read_text() + "line eleven\n")
    await bus.publish(Event(EventType.TOOL_COMPLETED, run.id, data=data))
    run.state = RunState.COMPLETED
    return run


class _Client:
    def __init__(self, server: ACPServer) -> None:
        self.reader, self.writer = _Reader(), _Writer()
        self.task = asyncio.create_task(server.serve(self.reader, self.writer))
        self.next_id = 0

    async def call(self, method: str, params: dict[str, Any]) -> dict[str, Any]:
        self.next_id += 1
        req_id = self.next_id
        line = json.dumps({"jsonrpc": "2.0", "id": req_id, "method": method, "params": params})
        await self.reader.queue.put((line + "\n").encode())
        while True:
            msg = await asyncio.wait_for(self.writer.messages.get(), timeout=10.0)
            if msg.get("id") == req_id:
                return msg

    async def close(self) -> None:
        await self.reader.queue.put(b"")
        await asyncio.wait_for(self.task, timeout=5.0)


def _git(ws: Path, *args: str) -> None:
    names = ("GIT_AUTHOR_NAME", "GIT_AUTHOR_EMAIL", "GIT_COMMITTER_NAME", "GIT_COMMITTER_EMAIL")
    env = {**os.environ, **dict.fromkeys(names, "t")}
    subprocess.run(["git", *args], cwd=ws, env=env, check=True, capture_output=True)  # noqa: S603, S607


@pytest.mark.asyncio
async def test_agent_lines_survive_reloads_and_clear_on_commit(tmp_path: Path) -> None:
    ws = tmp_path / "ws"
    ws.mkdir()
    (ws / "app.py").write_text(ORIGINAL)
    _git(ws, "init", "-q")
    _git(ws, "add", "app.py")
    _git(ws, "commit", "-qm", "start")
    sessions = SessionStore(tmp_path / "sessions")

    def server() -> ACPServer:
        srv = ACPServer(
            approval_mode="auto",
            run_executor=_executor,
            session_store=sessions,
            checkpoints_enabled=True,
        )
        check = {"command": "pytest", "passed": True, "exit_code": 0, "reason": ""}
        srv._turn_receipt = lambda *_: {"verification": check}  # type: ignore[method-assign]
        return srv

    client = _Client(server())
    try:
        await client.call("initialize", {})
        sid = (await client.call("session/new", {"cwd": str(ws)}))["result"]["sessionId"]
        prompt = {"sessionId": sid, "prompt": [{"type": "text", "text": "first"}]}
        await client.call("session/prompt", prompt)
        # The user edits a line by hand between turns.
        _edit(ws / "app.py", "line 9\n", "line nine, by hand\n")
        prompt["prompt"] = [{"type": "text", "text": "second"}]
        await client.call("session/prompt", prompt)

        result = (
            await client.call("_agentforge/attribution", {"sessionId": sid, "path": "app.py"})
        )["result"]
        spans = [(r["start"], r["end"], r["turn"]) for r in result["ranges"]]
        assert spans == [(2, 3, 1), (12, 12, 2)]
        check = {"command": "pytest", "passed": True, "reason": ""}
        assert result["turns"] == [
            {"turn": 1, "prompt": "first", "verification": check},
            {"turn": 2, "prompt": "second", "verification": check},
        ]
        assert result["ranges"][0]["toolCallId"].startswith("call-")

        # Saving a hand edit of an agent line takes its mark away.
        _edit(ws / "app.py", "line two and a half\n", "line 2.5\n")
        again = await client.call("_agentforge/attribution", {"sessionId": sid, "path": "app.py"})
        assert [(r["start"], r["end"]) for r in again["result"]["ranges"]] == [(2, 2), (12, 12)]
    finally:
        await client.close()

    # A new bridge process sees the same marks.
    client = _Client(server())
    try:
        await client.call("initialize", {})
        await client.call("session/load", {"sessionId": sid, "cwd": str(ws)})
        reloaded = await client.call(
            "_agentforge/attribution", {"sessionId": sid, "path": "app.py"}
        )
        assert [(r["start"], r["end"]) for r in reloaded["result"]["ranges"]] == [(2, 2), (12, 12)]
        assert reloaded["result"]["turns"][0]["verification"] == {
            "command": "pytest",
            "passed": True,
            "reason": "",
        }

        _git(ws, "commit", "-qam", "keep the agent's work")
        committed = await client.call(
            "_agentforge/attribution", {"sessionId": sid, "path": "app.py"}
        )
        assert committed["result"]["ranges"] == []
    finally:
        await client.close()


@pytest.mark.asyncio
async def test_clearing_by_command(tmp_path: Path) -> None:
    ws = tmp_path / "ws"
    ws.mkdir()
    (ws / "app.py").write_text(ORIGINAL)
    client = _Client(
        ACPServer(
            approval_mode="auto",
            run_executor=_executor,
            session_store=SessionStore(tmp_path / "sessions"),
            checkpoints_enabled=True,
        )
    )
    try:
        await client.call("initialize", {})
        sid = (await client.call("session/new", {"cwd": str(ws)}))["result"]["sessionId"]
        await client.call(
            "session/prompt", {"sessionId": sid, "prompt": [{"type": "text", "text": "first"}]}
        )
        params = {"sessionId": sid, "path": "app.py"}
        assert (await client.call("_agentforge/attribution", params))["result"]["ranges"]
        assert (await client.call("_agentforge/attribution/clear", {"sessionId": sid}))[
            "result"
        ] == {"cleared": True}
        assert (await client.call("_agentforge/attribution", params))["result"]["ranges"] == []
        outside = await client.call("_agentforge/attribution", {"sessionId": sid, "path": "../x"})
        assert "error" in outside
    finally:
        await client.close()
