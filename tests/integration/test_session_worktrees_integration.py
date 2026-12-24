"""Parallel ACP sessions on git worktrees (#345), against a real git repository.

Two sessions edit one repository at the same time, each in its own worktree,
and both merge back into the checked-out branch. The model is scripted; git,
the checkpoint store and the ACP server are real.
"""

from __future__ import annotations

import asyncio
import json
import subprocess
from pathlib import Path
from typing import TYPE_CHECKING, Any

import pytest

from agent_forge.acp import ACPServer, ACPSession
from agent_forge.acp.session_worktrees import create_session_worktree, merge_session_worktree
from agent_forge.agent.models import AgentConfig, AgentRun, RunState
from agent_forge.agent.session import SessionStore
from agent_forge.llm.base import Message, Role
from agent_forge.orchestration import worktree as worktree_module
from agent_forge.orchestration.events import Event, EventType
from agent_forge.workspace_history.store import git_available

if TYPE_CHECKING:
    from agent_forge.agent.approvals import ApprovalGate
    from agent_forge.agent.budget import CancellationToken
    from agent_forge.config import ForgeConfig
    from agent_forge.orchestration.events import EventBus

pytestmark = pytest.mark.skipif(not git_available(), reason="git is not installed")


def _git(repo: Path, *args: str) -> str:
    return subprocess.run(  # noqa: S603
        ["git", "-C", str(repo), *args],  # noqa: S607
        check=True,
        capture_output=True,
        text=True,
    ).stdout.strip()


@pytest.fixture
def repo(tmp_path: Path) -> Path:
    path = tmp_path / "repo"
    path.mkdir()
    _git(path, "init", "-q", "-b", "main")
    _git(path, "config", "user.email", "t@example.com")
    _git(path, "config", "user.name", "Test")
    (path / "app.py").write_text("def main():\n    return 1\n")
    _git(path, "add", "-A")
    _git(path, "commit", "-q", "-m", "init")
    return path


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
        self.replies: dict[Any, dict[str, Any]] = {}
        self.arrived = asyncio.Event()
        self._buffer = bytearray()

    def write(self, data: bytes) -> None:
        self._buffer.extend(data)
        while b"\n" in self._buffer:
            line, _, rest = self._buffer.partition(b"\n")
            self._buffer = bytearray(rest)
            if line.strip():
                msg = json.loads(line)
                if "id" in msg and "method" not in msg:
                    self.replies[msg["id"]] = msg
                    self.arrived.set()

    async def drain(self) -> None:
        return None

    def close(self) -> None:
        return None


@pytest.mark.asyncio
async def test_two_sessions_edit_one_repository_at_once_and_both_merge(
    repo: Path, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(
        worktree_module, "_default_worktrees_root", lambda root: tmp_path / "worktrees" / root.name
    )
    both_started = asyncio.Barrier(2)
    folders: dict[str, str] = {}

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
        run = AgentRun(task=prompt_text, repo_path=session.work_dir, config=AgentConfig())
        folders[prompt_text] = session.work_dir
        # Both turns are in flight before either writes: they run at the same time.
        await both_started.wait()
        data = {"tool_name": "write_file", "tool_call_id": "t1"}
        await bus.publish(Event(EventType.TOOL_CALLED, run.id, data=data))
        name, body = prompt_text.split(":", 1)
        Path(session.work_dir, name).write_text(body + "\n")
        await bus.publish(Event(EventType.TOOL_COMPLETED, run.id, data=data))
        assert session.dev_session is not None
        run.messages = [
            *session.dev_session.messages,
            Message(role=Role.USER, content=prompt_text),
            Message(role=Role.ASSISTANT, content="done"),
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
    task = asyncio.create_task(server.serve(reader, writer))
    next_id = iter(range(1, 1000))

    async def send(method: str, params: dict[str, Any]) -> int:
        req_id = next(next_id)
        await reader.feed({"jsonrpc": "2.0", "id": req_id, "method": method, "params": params})
        return req_id

    async def reply(req_id: int) -> dict[str, Any]:
        async with asyncio.timeout(20):
            while req_id not in writer.replies:
                writer.arrived.clear()
                await writer.arrived.wait()
        return writer.replies.pop(req_id)

    async def call(method: str, params: dict[str, Any]) -> dict[str, Any]:
        return await reply(await send(method, params))

    worktree_meta = {"_meta": {"agentForge": {"worktree": True}}}
    try:
        await call("initialize", {})
        first = (await call("session/new", {"cwd": str(repo), **worktree_meta}))["result"]
        second = (await call("session/new", {"cwd": str(repo), **worktree_meta}))["result"]
        a, b = first["sessionId"], second["sessionId"]
        tree_a = first["_meta"]["agentForge"]["worktree"]
        tree_b = second["_meta"]["agentForge"]["worktree"]
        assert tree_a["branch"] != tree_b["branch"]
        assert tree_a["branch"].startswith("agent-forge/session/")

        # Both prompts are sent before either answers.
        prompts = {
            a: "health.py:def health():\n    return 'ok'",
            b: "version.py:VERSION = '1.0'",
        }
        pending = [
            await send(
                "session/prompt", {"sessionId": sid, "prompt": [{"type": "text", "text": p}]}
            )
            for sid, p in prompts.items()
        ]
        for req_id in pending:
            assert (await reply(req_id))["result"]["stopReason"] == "end_turn"

        # Each wrote in its own worktree; the user's folder is untouched.
        assert folders[prompts[a]] == tree_a["path"]
        assert folders[prompts[b]] == tree_b["path"]
        assert not (repo / "health.py").exists()
        assert not (repo / "version.py").exists()

        # The Changes view lists each session's own hunks.
        diff_a = (await call("_agentforge/checkpoints/diff", {"sessionId": a}))["result"]
        assert [f["path"] for f in diff_a["files"]] == ["health.py"]
        assert diff_a["worktree"] == {"branch": tree_a["branch"]}

        listed = (await call("session/list", {"cwd": str(repo)}))["result"]["sessions"]
        assert {s["_meta"]["worktreeBranch"] for s in listed} == {
            tree_a["branch"],
            tree_b["branch"],
        }

        for sid in (a, b):
            merged = (await call("_agentforge/session/merge", {"sessionId": sid}))["result"]
            assert merged["status"] == "merged", merged
            assert merged["targetBranch"] == "main"

        assert (repo / "health.py").read_text() == "def health():\n    return 'ok'\n"
        assert (repo / "version.py").read_text() == "VERSION = '1.0'\n"
        assert _git(repo, "status", "--porcelain") == ""
        assert _git(repo, "branch", "--list", "agent-forge/session/*") == ""
        assert not Path(tree_a["path"]).exists()

        # A merged session carries on in the user's folder.
        assert server._sessions[a].work_dir == str(repo)
        receipts = (await call("_agentforge/session/receipts", {"sessionId": a}))["result"]
        assert [t["prompt"] for t in receipts["turns"]] == [prompts[a]]
    finally:
        await reader.close()
        await asyncio.wait_for(task, timeout=5.0)


@pytest.mark.asyncio
async def test_a_worktree_session_needs_a_repository(tmp_path: Path) -> None:
    folder = tmp_path / "plain"
    folder.mkdir()
    reader, writer = _QueueReader(), _QueueWriter()
    server = ACPServer(approval_mode="auto", session_store=SessionStore(tmp_path / "sessions"))
    task = asyncio.create_task(server.serve(reader, writer))
    try:
        await reader.feed({"jsonrpc": "2.0", "id": 1, "method": "initialize", "params": {}})
        await reader.feed(
            {
                "jsonrpc": "2.0",
                "id": 2,
                "method": "session/new",
                "params": {"cwd": str(folder), "_meta": {"agentForge": {"worktree": True}}},
            }
        )
        async with asyncio.timeout(10):
            while 2 not in writer.replies:
                writer.arrived.clear()
                await writer.arrived.wait()
        assert "git repository" in writer.replies[2]["error"]["message"]
    finally:
        await reader.close()
        await asyncio.wait_for(task, timeout=5.0)


@pytest.mark.asyncio
async def test_a_merge_waits_for_overlapping_uncommitted_changes(
    repo: Path, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(
        worktree_module, "_default_worktrees_root", lambda root: tmp_path / "worktrees" / root.name
    )
    tree = await create_session_worktree(str(repo), "sess_dirty")
    Path(tree.path, "app.py").write_text("def main():\n    return 2\n")
    # The user edits the same file in their folder and has not committed it.
    (repo / "app.py").write_text("def main():\n    return 3\n")

    result = await merge_session_worktree(str(repo), tree, "Change main")
    assert result["status"] == "dirty"
    assert result["files"] == ["app.py"]
    # Nothing of the user's is touched, and the session's work is safe on its branch.
    assert (repo / "app.py").read_text() == "def main():\n    return 3\n"
    assert Path(tree.path).is_dir()
    assert _git(repo, "show", f"{tree.branch}:app.py") == "def main():\n    return 2"
