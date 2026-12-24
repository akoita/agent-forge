"""Staged mode: the agent works in a scratch copy until hunks are accepted (ADR-034, #340)."""

from __future__ import annotations

import asyncio
import json
from pathlib import Path
from typing import TYPE_CHECKING, Any

import pytest

from agent_forge.acp import ACPServer, ACPSession
from agent_forge.acp import staging as staging_module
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

ORIGINAL = "".join(f"line {n}\n" for n in range(1, 21))
EDITED = ORIGINAL.replace("line 2\n", "line two\n").replace("line 18\n", "line 18!\n")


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
    work = Path(session.work_dir)
    run = AgentRun(task=prompt_text, repo_path=str(work), config=AgentConfig())
    data = {"tool_name": "write_file", "tool_call_id": "t1"}
    await bus.publish(Event(EventType.TOOL_CALLED, run.id, data=data))
    (work / "app.py").write_text(EDITED)
    (work / "scratch.py").write_text("print('temp')\n")
    await bus.publish(Event(EventType.TOOL_COMPLETED, run.id, data=data))
    run.state = RunState.COMPLETED
    return run


@pytest.mark.asyncio
async def test_staged_changes_reach_the_folder_only_when_accepted(tmp_path: Path) -> None:
    ws = tmp_path / "ws"
    ws.mkdir()
    (ws / "app.py").write_text(ORIGINAL)
    reader, writer = _Reader(), _Writer()
    server = ACPServer(
        approval_mode="auto",
        run_executor=_executor,
        session_store=SessionStore(tmp_path / "sessions"),
        checkpoints_enabled=True,
    )

    async def call(req_id: int, method: str, params: dict[str, Any]) -> dict[str, Any]:
        line = json.dumps({"jsonrpc": "2.0", "id": req_id, "method": method, "params": params})
        await reader.queue.put((line + "\n").encode())
        while True:
            msg = await asyncio.wait_for(writer.messages.get(), timeout=10.0)
            if msg.get("id") == req_id:
                return msg

    task = asyncio.create_task(server.serve(reader, writer))
    try:
        await call(1, "initialize", {})
        sid = (await call(2, "session/new", {"cwd": str(ws)}))["result"]["sessionId"]
        staged = (await call(3, "_agentforge/staged", {"sessionId": sid, "enabled": True}))[
            "result"
        ]
        copy = Path(staged["workDir"])
        assert staged["staged"] is True and copy != ws and (copy / "app.py").is_file()

        await call(
            4, "session/prompt", {"sessionId": sid, "prompt": [{"type": "text", "text": "go"}]}
        )
        # The agent's edits stay in the copy.
        assert (ws / "app.py").read_text() == ORIGINAL
        assert not (ws / "scratch.py").exists()

        diff = (await call(5, "_agentforge/checkpoints/diff", {"sessionId": sid}))["result"]
        assert diff["staged"] is True
        files = {f["path"]: f for f in diff["files"]}
        assert set(files) == {"app.py", "scratch.py"}
        assert files["app.py"]["turn"] == 1
        first, second = files["app.py"]["hunks"]

        accepted = await call(
            6, "_agentforge/hunks/accept", {"sessionId": sid, "hunks": [first["id"]]}
        )
        assert accepted["result"] == {"applied": [first["id"]], "stale": []}
        assert (ws / "app.py").read_text() == ORIGINAL.replace("line 2\n", "line two\n")

        scratch = files["scratch.py"]["hunks"][0]["id"]
        await call(7, "_agentforge/hunks/reject", {"sessionId": sid, "hunks": [scratch]})
        assert not (copy / "scratch.py").exists()
        assert not (ws / "scratch.py").exists()

        left = (await call(8, "_agentforge/checkpoints/diff", {"sessionId": sid}))["result"]
        assert [h["id"] for f in left["files"] for h in f["hunks"]] == [second["id"]]

        refused = await call(9, "_agentforge/staged", {"sessionId": sid, "enabled": False})
        assert "1 staged change not reviewed yet" in refused["error"]["message"]
        off = await call(
            10, "_agentforge/staged", {"sessionId": sid, "enabled": False, "discard": True}
        )
        assert off["result"] == {"staged": False, "workDir": str(ws)}
        assert not copy.exists()
        assert (ws / "app.py").read_text() == ORIGINAL.replace("line 2\n", "line two\n")
    finally:
        await reader.queue.put(b"")
        await asyncio.wait_for(task, timeout=5.0)


def test_large_folders_are_not_staged(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(staging_module, "MAX_STAGED_BYTES", 10)
    ws = tmp_path / "ws"
    ws.mkdir()
    (ws / "big.bin").write_bytes(b"x" * 11)
    with pytest.raises(staging_module.StagingError, match="too large"):
        staging_module.create_copy(ws, "s1")
    assert not staging_module.staging_path(ws, "s1").exists()
