"""Storage of Studio conversations that belong to no project (ADR-061)."""

from __future__ import annotations

import asyncio
import contextlib
import subprocess
from pathlib import Path
from typing import TYPE_CHECKING, Any

import pytest

from agent_forge.acp import ACPServer, ACPSession
from agent_forge.acp.scratch import (
    ConversationFolderError,
    copy_into_project,
    create_folder,
    ensure_scratch_root,
    owns_folder,
    scratch_root,
)
from agent_forge.agent.models import AgentConfig, AgentRun, RunState
from agent_forge.agent.session import DevSession, SessionStore
from agent_forge.llm.base import Message, Role
from agent_forge.orchestration.events import Event, EventType
from agent_forge.workspace_history.store import CheckpointStore, git_available
from tests.unit.test_session_admin import _QueueReader, _QueueWriter

if TYPE_CHECKING:
    from collections.abc import AsyncIterator, Awaitable, Callable

    from agent_forge.agent.approvals import ApprovalGate
    from agent_forge.agent.budget import CancellationToken
    from agent_forge.config import ForgeConfig
    from agent_forge.orchestration.events import EventBus

    Call = Callable[..., Awaitable[dict[str, Any]]]


@pytest.fixture
def home(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Path:
    """Agent Forge's own data under *tmp_path*, away from the real one."""
    base = tmp_path / "forge"
    for module in (
        "agent_forge.agent.persistence",
        "agent_forge.agent.session",
        "agent_forge.super_agent.shadow_repo",
        "agent_forge.orchestration.super_agent_store",
        "agent_forge.orchestration.worktree",
    ):
        monkeypatch.setattr(f"{module}.USER_CONFIG_DIR", base)
    return base


async def _write_prompt(
    session: ACPSession,
    prompt_text: str,
    _cfg: ForgeConfig,
    _agent_cfg: AgentConfig,
    bus: EventBus,
    _gate: ApprovalGate,
    _token: CancellationToken,
) -> AgentRun:
    """A turn that writes its prompt to ``note.txt`` in the session's folder."""
    run = AgentRun(task=prompt_text, repo_path=session.cwd, config=AgentConfig())
    data = {"tool_name": "write_file", "tool_call_id": "t1"}
    await bus.publish(Event(EventType.TOOL_CALLED, run.id, data=data))
    (Path(session.work_dir) / "note.txt").write_text(prompt_text)
    await bus.publish(Event(EventType.TOOL_COMPLETED, run.id, data=data))
    assert session.dev_session is not None
    run.messages = [
        *session.dev_session.messages,
        Message(role=Role.USER, content=prompt_text),
        Message(role=Role.ASSISTANT, content="ok"),
    ]
    run.state = RunState.COMPLETED
    return run


@contextlib.asynccontextmanager
async def _serving(store: SessionStore, executor: Any = _write_prompt) -> AsyncIterator[Call]:
    reader, writer = _QueueReader(), _QueueWriter()
    server = ACPServer(
        approval_mode="auto",
        run_executor=executor,
        session_store=store,
        checkpoints_enabled=git_available(),
    )
    count = 0

    async def call(method: str, params: dict[str, Any], wait: bool = True) -> dict[str, Any]:
        nonlocal count
        count += 1
        req = count
        await reader.feed({"jsonrpc": "2.0", "id": req, "method": method, "params": params})
        while wait:
            msg = await asyncio.wait_for(writer.messages.get(), timeout=10.0)
            if msg.get("id") == req:
                return msg
        return {}

    task = asyncio.create_task(server.serve(reader, writer))
    try:
        await call("initialize", {})
        yield call
    finally:
        await reader.close()
        await asyncio.wait_for(task, timeout=5.0)


async def _new(call: Call, prompt: str | None = None) -> tuple[str, Path]:
    result = (await call("session/new", {"cwd": str(ensure_scratch_root())}))["result"]
    if prompt is not None:
        await _say(call, result["sessionId"], prompt)
    return result["sessionId"], Path(result["_meta"]["cwd"])


async def _say(call: Call, sid: str, prompt: str) -> None:
    await call("session/prompt", {"sessionId": sid, "prompt": [{"type": "text", "text": prompt}]})


async def _listed(call: Call, cwd: Path) -> dict[str, dict[str, Any]]:
    sessions = (await call("session/list", {"cwd": str(cwd)}))["result"]["sessions"]
    return {item["sessionId"]: item for item in sessions}


async def test_each_conversation_has_a_private_folder(home: Path) -> None:
    store = SessionStore()
    async with _serving(store) as call:
        one, first = await _new(call, "one")
        two, second = await _new(call, "two")
        assert first == scratch_root() / one
        assert (first / "note.txt").read_text() == "one"
        assert (second / "note.txt").read_text() == "two"
        assert first.stat().st_mode & 0o077 == 0
        assert (home / "sessions").stat().st_mode & 0o077 == 0
        assert set(await _listed(call, scratch_root())) == {one, two}

    # A new connection finds each one in its own folder again.
    async with _serving(store) as call:
        loaded = await call("session/load", {"sessionId": two, "cwd": str(scratch_root())})
        assert loaded["result"]["_meta"]["cwd"] == str(second)
        await _say(call, two, "again")
        assert (second / "note.txt").read_text() == "again"
        assert (first / "note.txt").read_text() == "one"


async def test_conversations_from_the_shared_folder_stay_listed(home: Path) -> None:
    shared = scratch_root().parent / "no-project"
    shared.mkdir(parents=True, exist_ok=True)
    (shared / "both.txt").write_text("x")
    store = SessionStore()
    store.save(DevSession(repo_path=str(shared), id="sess_old", title="Old"))
    async with _serving(store) as call:
        assert "sess_old" in await _listed(call, ensure_scratch_root())
        await call("_agentforge/session/delete", {"sessionId": "sess_old"})
    assert not store.exists("sess_old")
    # Other conversations may still use its files.
    assert (shared / "both.txt").exists()


async def test_archive_keeps_everything(home: Path) -> None:
    store = SessionStore()
    async with _serving(store) as call:
        sid, folder = await _new(call, "one")
        await call("_agentforge/session/archive", {"sessionId": sid})
        assert (await _listed(call, scratch_root()))[sid]["_meta"]["archived"] is True
        assert (folder / "note.txt").exists()
        await call("_agentforge/session/archive", {"sessionId": sid, "archived": False})
        assert (await _listed(call, scratch_root()))[sid]["_meta"]["archived"] is False


async def test_delete_removes_messages_files_undo_and_run_logs(home: Path) -> None:
    store = SessionStore()
    async with _serving(store) as call:
        sid, folder = await _new(call, "secret plan")
        kept, other = await _new(call, "other")
        for turn in [*store.load(sid).turns, *store.load(kept).turns]:
            log = home / "runs" / turn.run_id
            log.mkdir(parents=True, exist_ok=True)
            (log / "journal.jsonl").write_text(turn.prompt)
        assert (await call("_agentforge/session/delete", {"sessionId": sid}))["result"]
        assert set(await _listed(call, scratch_root())) == {kept}
        assert "error" in await call("_agentforge/session/delete", {"sessionId": sid})
    assert not folder.exists()
    assert not CheckpointStore(folder).git_dir.exists()
    assert (other / "note.txt").exists()
    left = [p for p in home.rglob("*") if p.is_file() and b"secret plan" in p.read_bytes()]
    assert left == []


async def test_deleting_a_source_keeps_the_run_logs_its_fork_uses(home: Path) -> None:
    store = SessionStore()
    async with _serving(store) as call:
        sid, _ = await _new(call, "one")
        fork = (await call("_agentforge/session/fork", {"sessionId": sid, "turn": 1}))["result"]
        log = home / "runs" / store.load(sid).turns[0].run_id
        log.mkdir(parents=True, exist_ok=True)
        await call("_agentforge/session/delete", {"sessionId": sid})
        assert log.exists()
        await call("_agentforge/session/delete", {"sessionId": fork["sessionId"]})
        assert not log.exists()


async def test_deleting_a_project_session_leaves_the_project(home: Path, tmp_path: Path) -> None:
    project = tmp_path / "app"
    project.mkdir()
    store = SessionStore()
    async with _serving(store) as call:
        sid = (await call("session/new", {"cwd": str(project)}))["result"]["sessionId"]
        await _say(call, sid, "one")
        await call("_agentforge/session/delete", {"sessionId": sid})
    assert not store.exists(sid)
    assert (project / "note.txt").exists()


@pytest.mark.skipif(not git_available(), reason="git is needed for checkpoints")
async def test_a_fork_gets_its_own_files(home: Path) -> None:
    store = SessionStore()
    async with _serving(store) as call:
        sid, folder = await _new(call, "one")
        await _say(call, sid, "two")
        fork = (await call("_agentforge/session/fork", {"sessionId": sid, "turn": 1}))["result"]
        copy = Path(store.load(fork["sessionId"]).repo_path)
    assert copy == scratch_root() / fork["sessionId"]
    assert (copy / "note.txt").read_text() == "one"
    assert (folder / "note.txt").read_text() == "two"


async def test_move_carries_messages_and_files_into_a_project(home: Path, tmp_path: Path) -> None:
    project = tmp_path / "app"
    project.mkdir()
    (project / "README.md").write_text("mine")
    store = SessionStore()
    async with _serving(store) as call:
        sid, folder = await _new(call, "one")
        await _move_refused(call, sid, folder.parent)
        (folder / "README.md").write_text("theirs")
        refused = await _move_refused(call, sid, project)
        assert "README.md" in refused
        assert (project / "README.md").read_text() == "mine"
        assert not (project / "note.txt").exists()
        (folder / "README.md").unlink()

        moved = await call("_agentforge/session/move", {"sessionId": sid, "path": str(project)})
        assert moved["result"]["files"] == ["note.txt"]
        assert set(await _listed(call, scratch_root())) == set()
        assert set(await _listed(call, project)) == {sid}
        assert not folder.exists()
        await call("session/load", {"sessionId": sid, "cwd": str(project)})
        await _say(call, sid, "two")
    assert (project / "note.txt").read_text() == "two"
    assert [t.prompt for t in store.load(sid).turns] == ["one", "two"]


async def _move_refused(call: Call, sid: str, path: Path) -> str:
    reply = await call("_agentforge/session/move", {"sessionId": sid, "path": str(path)})
    return str(reply["error"]["message"])


async def test_a_running_conversation_is_not_deleted(home: Path) -> None:
    started, release = asyncio.Event(), asyncio.Event()

    async def _slow(*args: Any) -> AgentRun:
        started.set()
        await release.wait()
        return await _write_prompt(*args)

    store = SessionStore()
    async with _serving(store, _slow) as call:
        sid, folder = await _new(call)
        prompt = [{"type": "text", "text": "slow"}]
        await call("session/prompt", {"sessionId": sid, "prompt": prompt}, wait=False)
        await started.wait()
        reply = await call("_agentforge/session/delete", {"sessionId": sid})
        assert "Stop the turn" in reply["error"]["message"]
        assert folder.is_dir()
        release.set()


def test_copy_never_follows_or_replaces_links(tmp_path: Path) -> None:
    source, target = create_folder("sess_x"), tmp_path / "app"
    target.mkdir()
    (source / "link").symlink_to("/etc/hostname")
    (target / "taken").symlink_to(tmp_path / "missing")
    assert copy_into_project(source, target) == ["link"]
    assert (target / "link").is_symlink()
    (source / "taken").write_text("x")
    with pytest.raises(ConversationFolderError, match="already has"):
        copy_into_project(source, target)


def test_only_direct_children_are_conversation_folders() -> None:
    root = scratch_root()
    assert owns_folder(root / "sess_a")
    assert not owns_folder(root)
    assert not owns_folder(root / "sess_a" / "deeper")
    assert not owns_folder(root / "sess_a" / ".." / "..")


@pytest.fixture
def repo(tmp_path: Path) -> Path:
    folder = tmp_path / "repo"
    folder.mkdir()
    git = ["git", "-C", str(folder), "-c", "user.name=t", "-c", "user.email=t@example.com"]
    subprocess.run([*git, "init", "-q"], check=True)  # noqa: S603
    subprocess.run([*git, "commit", "-q", "--allow-empty", "-m", "start"], check=True)  # noqa: S603
    return folder


async def test_answers_name_the_folder_and_the_worktree(home: Path, repo: Path) -> None:
    async with _serving(SessionStore()) as call:
        meta = {"_meta": {"agentForge": {"worktree": True}}}
        created = (await call("session/new", {"cwd": str(repo), **meta}))["result"]
        params = {"sessionId": created["sessionId"], "cwd": str(repo)}
        loaded = (await call("session/load", params))["result"]
    for answer in (created, loaded):
        assert answer["_meta"]["cwd"] == str(repo)
        branch = answer["_meta"]["agentForge"]["worktree"]["branch"]
        assert branch.startswith("agent-forge/session/")
