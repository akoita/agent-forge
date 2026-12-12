"""``_agentforge/session/merge`` and ``/receipts`` handler guards and results (#587).

The merge itself (``merge_session_worktree``) has its own tests; here it is
replaced so the handler's checks and session bookkeeping are tested alone.
"""

from __future__ import annotations

import asyncio
from typing import TYPE_CHECKING, Any

import pytest

from agent_forge.acp import ACPServer, ACPSession
from agent_forge.acp import server_session_tools as tools_mod
from agent_forge.acp.session_admin import keep_receipt
from agent_forge.acp.session_worktrees import WORKTREE_KEY
from agent_forge.agent.models import AgentConfig, AgentRun, RunState
from agent_forge.agent.session import DevSession, SessionStore

if TYPE_CHECKING:
    from pathlib import Path

_TREE = {"path": "/tmp/wt/sess", "branch": "agent-forge/session-1", "base_revision": "abc"}


@pytest.fixture
def server(tmp_path: Path) -> tuple[ACPServer, list[dict[str, Any]]]:
    srv = ACPServer(approval_mode="auto", session_store=SessionStore(tmp_path / "sessions"))
    sent: list[dict[str, Any]] = []

    async def _capture(msg: dict[str, Any]) -> None:
        sent.append(msg)

    srv._send_json = _capture  # type: ignore[method-assign]
    return srv, sent


def _add_session(srv: ACPServer, tmp_path: Path, *, tree: dict[str, str] | None) -> ACPSession:
    dev = DevSession(repo_path=str(tmp_path), id="sess_one", title="Add health route")
    if tree is not None:
        dev.metadata[WORKTREE_KEY] = dict(tree)
    session = ACPSession(session_id=dev.id, cwd=str(tmp_path), dev_session=dev)
    srv._sessions[dev.id] = session
    return session


def _error(sent: list[dict[str, Any]]) -> str:
    assert "error" in sent[-1], sent[-1]
    return str(sent[-1]["error"]["message"])


async def test_merge_unknown_session(server: tuple[ACPServer, list[dict[str, Any]]]) -> None:
    srv, sent = server
    await srv._handle_session_merge(1, {"sessionId": "nope"})
    assert _error(sent) == "Unknown sessionId"


async def test_merge_while_a_turn_runs(
    server: tuple[ACPServer, list[dict[str, Any]]], tmp_path: Path
) -> None:
    srv, sent = server
    session = _add_session(srv, tmp_path, tree=_TREE)
    session.active_run_task = asyncio.create_task(asyncio.sleep(10))
    try:
        await srv._handle_session_merge(1, {"sessionId": session.session_id})
    finally:
        session.active_run_task.cancel()
    assert _error(sent) == "Stop the turn before merging"


async def test_merge_without_a_worktree(
    server: tuple[ACPServer, list[dict[str, Any]]], tmp_path: Path
) -> None:
    srv, sent = server
    session = _add_session(srv, tmp_path, tree=None)
    await srv._handle_session_merge(1, {"sessionId": session.session_id})
    assert _error(sent) == "This session has no worktree"


async def test_merge_with_staged_changes(
    server: tuple[ACPServer, list[dict[str, Any]]],
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    srv, sent = server
    session = _add_session(srv, tmp_path, tree=_TREE)
    monkeypatch.setattr(ACPSession, "staged", property(lambda _self: True))
    await srv._handle_session_merge(1, {"sessionId": session.session_id})
    assert _error(sent) == "Accept or discard the staged changes before merging"


@pytest.mark.parametrize("status", ["merged", "no_changes"])
async def test_merge_moves_the_session_home(
    server: tuple[ACPServer, list[dict[str, Any]]],
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    status: str,
) -> None:
    srv, sent = server
    session = _add_session(srv, tmp_path, tree=_TREE)
    calls: list[tuple[str, str, str]] = []

    async def _merge(folder: str, tree: Any, title: str) -> dict[str, Any]:
        calls.append((folder, tree.branch, title))
        return {"status": status, "targetBranch": "main"}

    closed: list[str] = []

    async def _close(session_id: str, *, reason: str) -> None:
        closed.append(f"{session_id}:{reason}")

    monkeypatch.setattr(tools_mod, "merge_session_worktree", _merge)
    monkeypatch.setattr(srv._sandbox_pool, "close_session", _close)
    await srv._handle_session_merge(7, {"sessionId": session.session_id})

    assert calls == [(str(tmp_path), _TREE["branch"], "Add health route")]
    assert sent[-1]["id"] == 7
    assert sent[-1]["result"] == {
        "status": status,
        "targetBranch": "main",
        "branch": _TREE["branch"],
    }
    assert session.dev_session is not None
    assert WORKTREE_KEY not in session.dev_session.metadata
    assert session.dev_session.metadata["merged_into"] == "main"
    assert closed == ["sess_one:worktree merged"]
    assert session.context_engine is None
    assert srv._session_store.load("sess_one").metadata["merged_into"] == "main"


async def test_merge_conflict_keeps_the_worktree(
    server: tuple[ACPServer, list[dict[str, Any]]],
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    srv, sent = server
    session = _add_session(srv, tmp_path, tree=_TREE)

    async def _merge(*_args: Any) -> dict[str, Any]:
        return {"status": "conflict", "targetBranch": "main", "conflicts": ["app.py"]}

    monkeypatch.setattr(tools_mod, "merge_session_worktree", _merge)
    await srv._handle_session_merge(1, {"sessionId": session.session_id})
    assert sent[-1]["result"]["status"] == "conflict"
    assert session.dev_session is not None
    assert session.dev_session.metadata[WORKTREE_KEY] == _TREE
    assert "merged_into" not in session.dev_session.metadata


# ── receipts ────────────────────────────────────────────────────────────


@pytest.mark.parametrize("raw", [None, "", "../etc", "nope"])
async def test_receipts_unknown_session(
    server: tuple[ACPServer, list[dict[str, Any]]], raw: str | None
) -> None:
    srv, sent = server
    await srv._handle_session_receipts(1, {"sessionId": raw})
    assert _error(sent) == "Unknown sessionId"


def _dev_with_turns(tmp_path: Path) -> DevSession:
    dev = DevSession(repo_path=str(tmp_path), id="sess_two", title="T")
    for prompt in ("first", "second"):
        run = AgentRun(task=prompt, repo_path=str(tmp_path), config=AgentConfig())
        run.state = RunState.COMPLETED
        dev.record_turn(prompt=prompt, run=run)
    keep_receipt(dev, {"tokens": 12})
    return dev


async def test_receipts_of_a_live_session(
    server: tuple[ACPServer, list[dict[str, Any]]], tmp_path: Path
) -> None:
    srv, sent = server
    dev = _dev_with_turns(tmp_path)
    srv._sessions[dev.id] = ACPSession(session_id=dev.id, cwd=str(tmp_path), dev_session=dev)
    await srv._handle_session_receipts(3, {"sessionId": dev.id})
    assert sent[-1]["result"] == {
        "sessionId": "sess_two",
        "turns": [
            {"turn": 1, "prompt": "first", "receipt": None},
            {"turn": 2, "prompt": "second", "receipt": {"tokens": 12}},
        ],
    }


async def test_receipts_of_a_stored_session(
    server: tuple[ACPServer, list[dict[str, Any]]], tmp_path: Path
) -> None:
    srv, sent = server
    dev = _dev_with_turns(tmp_path)
    srv._session_store.save(dev)
    await srv._handle_session_receipts(3, {"sessionId": dev.id})
    assert [t["prompt"] for t in sent[-1]["result"]["turns"]] == ["first", "second"]
