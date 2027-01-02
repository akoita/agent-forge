"""Tests for Super-Agent threads: the service, the supervisor tools, and the REST routes."""

from __future__ import annotations

import asyncio
import os
import subprocess
import threading
import time
from concurrent.futures import ThreadPoolExecutor
from typing import TYPE_CHECKING, Any

import pytest
from fastapi.testclient import TestClient
from waiting import polling

from agent_forge.acp.server import ACPServer
from agent_forge.acp.server_state import _requested_role
from agent_forge.acp.ws_transport import create_acp_ws_app
from agent_forge.agent.session import SessionStore
from agent_forge.orchestration.events import Event, EventType
from agent_forge.orchestration.super_agent import TicketState
from agent_forge.orchestration.super_agent_dispatcher import FOLLOW_UPS_KEY
from agent_forge.orchestration.super_agent_store import load_super_ledger, load_ticket_diff_files
from agent_forge.super_agent import super_threads
from agent_forge.super_agent.super_threads import ThreadError, ThreadService, describe_tool_call
from agent_forge.super_agent.supervisor import (
    SUPERVISOR_ROLE,
    NullSandbox,
    build_supervisor_prompt,
    create_supervisor_registry,
)

if TYPE_CHECKING:
    from pathlib import Path

    from agent_forge.super_agent.super_dispatch import DispatchRequest, DispatchResult


def _init_repo(path: Path) -> Path:
    env = {
        "PATH": os.environ.get("PATH", os.defpath),
        "GIT_CONFIG_NOSYSTEM": "1",
        "GIT_CONFIG_GLOBAL": os.devnull,
        "GIT_TERMINAL_PROMPT": "0",
    }
    path.mkdir(parents=True, exist_ok=True)
    for args in (
        ("init", "-b", "main"),
        ("config", "user.name", "Test User"),
        ("config", "user.email", "test@example.com"),
    ):
        subprocess.run(["git", *args], cwd=path, env=env, check=True, capture_output=True)  # noqa: S603, S607
    (path / "app.py").write_text("VALUE = 1\n", encoding="utf-8")
    subprocess.run(["git", "add", "."], cwd=path, env=env, check=True, capture_output=True)  # noqa: S607
    subprocess.run(
        ["git", "commit", "-m", "initial"],  # noqa: S607
        cwd=path,
        env=env,
        check=True,
        capture_output=True,
    )
    return path


def _git(repo: Path, *args: str) -> str:
    return subprocess.run(  # noqa: S603
        ["git", *args],  # noqa: S607
        cwd=repo,
        check=True,
        capture_output=True,
        text=True,
    ).stdout


def _commit_branch(repo: Path, branch: str, files: dict[str, str]) -> str:
    """Commit *files* on a new *branch* through a linked worktree, like a worker does."""
    if not files:
        return ""
    wt = repo.parent / f"wt-{branch.rsplit('/', 1)[-1]}"
    _git(repo, "worktree", "add", "-q", "-b", branch, str(wt))
    for name, text in files.items():
        (wt / name).write_text(text, encoding="utf-8")
    _git(wt, "add", ".")
    _git(wt, "commit", "-q", "-m", "worker change")
    _git(repo, "worktree", "remove", "--force", str(wt))
    return branch


class _FakeWorkers:
    """Stands in for real workers: moves the thread's ticket through its states.

    ``gate`` holds a run in the dispatched state until it is set. ``outcome``
    picks the end state: ``ready`` (unchecked) or ``failed``.
    """

    def __init__(
        self, *, outcome: str = "ready", hold: bool = False, change: dict[str, str] | None = None
    ) -> None:
        self.calls: list[DispatchRequest] = []
        self.outcome = outcome
        # Extra fields for a failed run, such as kept work.
        self.fail_with: dict[str, Any] = {}
        self.change = change
        self.gate = asyncio.Event()
        if not hold:
            self.gate.set()

    async def __call__(self, request: DispatchRequest) -> DispatchResult:
        self.calls.append(request)
        ledger, _ = load_super_ledger(request.root)
        ticket = next(
            t
            for t in ledger.list_tickets(parent_input_id=request.parent_input_id)
            if t.state == TicketState.ADMITTED
        )
        tid = ticket.ticket_id
        ledger.transition_ticket(tid, TicketState.DISPATCHED, attempts=ticket.attempts + 1)
        sink = request.event_sink
        if sink is not None:
            await sink(Event(type=EventType.ITERATION_STARTED, run_id=f"{tid}-a1", data={}))
            await sink(
                Event(
                    type=EventType.TOOL_CALLED,
                    run_id=f"{tid}-a1",
                    data={"tool_name": "shell", "arguments": {"command": "pytest -q"}},
                )
            )
        try:
            await self.gate.wait()
        except asyncio.CancelledError:
            ledger.transition_ticket(tid, TicketState.CANCELLED, blocked_reason="Cancelled.")
            raise
        if self.outcome == "blocked":
            ledger.transition_ticket(tid, TicketState.VERIFYING)
            ledger.transition_ticket(
                tid, TicketState.BLOCKED_ON_HUMAN, blocked_reason="Verification failed"
            )
            return {"ready_for_review": [], "integrated": [], "blocked": [tid], "failed": []}
        if self.outcome == "failed":
            ledger.transition_ticket(
                tid, TicketState.FAILED, blocked_reason="worker crashed", **self.fail_with
            )
            return {"ready_for_review": [], "integrated": [], "blocked": [], "failed": [tid]}
        ledger.transition_ticket(tid, TicketState.VERIFYING)
        branch = _commit_branch(request.root, f"agent-forge/super/{tid}", self.change or {})
        ledger.transition_ticket(
            tid,
            TicketState.READY_FOR_REVIEW,
            branch=branch,
            verification_summary="No check command",
            metadata_update={"verification_reason": "unverified"},
        )
        return {"ready_for_review": [tid], "integrated": [], "blocked": [], "failed": []}


@pytest.fixture
def repo(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Path:
    monkeypatch.setattr(
        "agent_forge.orchestration.super_agent_store.USER_CONFIG_DIR",
        tmp_path / "user-cfg",
    )
    return _init_repo(tmp_path / "repo")


def _ticket(repo: Path, tid: str) -> Any:
    ledger, _ = load_super_ledger(repo)
    return ledger.get_ticket(tid)


async def _settle(service: ThreadService, repo: Path, tid: str) -> dict[str, Any]:
    # wait() returns as soon as the thread settles; the generous cap only
    # matters on a loaded machine (a parallel full-suite run took over 5 s).
    done = await service.wait(repo, ticket_ids=[tid], timeout_seconds=60)
    return done[0]


def test_describe_tool_call_prefers_the_meaningful_argument() -> None:
    assert describe_tool_call("shell", {"command": "pytest -q"}) == "shell pytest -q"
    assert describe_tool_call("read_file", {"path": "app.py"}) == "read_file app.py"
    assert describe_tool_call("think", {}) == "think"


def test_start_thread_runs_its_own_dispatch_and_ends_ready(repo: Path) -> None:
    async def scenario() -> None:
        workers = _FakeWorkers()
        service = ThreadService(dispatch_fn=workers)
        item = await service.start_thread(
            repo, title="Add health route", instructions="Add GET /health to app.py."
        )
        assert item["status"] in ("queued", "running")
        done = await _settle(service, repo, item["id"])
        assert done["status"] == "ready"
        assert done["unchecked"] is True
        assert workers.calls[0].parent_input_id == _ticket(repo, item["id"]).parent_input_id
        detail = service.detail(repo, item["id"])
        texts = [a["text"] for a in detail["activity"]]
        assert "shell pytest -q" in texts
        assert any("unchecked" in t for t in texts)
        snap = service.snapshot(repo)
        assert snap["counts"] == {"ready": 1}

    asyncio.run(scenario())


def test_threads_list_ignores_tickets_planned_elsewhere(repo: Path) -> None:
    async def scenario() -> None:
        from agent_forge.orchestration.super_agent_store import build_super_router

        ledger, _ = load_super_ledger(repo)
        await build_super_router(repo, ledger).route_input("Edit app.py to set VALUE to 2")
        service = ThreadService(dispatch_fn=_FakeWorkers())
        assert service.list_threads(repo) == []
        assert service.list_threads(repo, include_tickets=True)

    asyncio.run(scenario())


def test_message_to_ready_thread_reruns_it_with_the_follow_up(repo: Path) -> None:
    async def scenario() -> None:
        workers = _FakeWorkers()
        service = ThreadService(dispatch_fn=workers)
        item = await service.start_thread(repo, title="T", instructions="Do it.")
        await _settle(service, repo, item["id"])
        result = await service.message_thread(repo, item["id"], "Also add a test.")
        assert result["outcome"] == "rerun"
        done = await _settle(service, repo, item["id"])
        assert done["status"] == "ready"
        assert len(workers.calls) == 2
        assert _ticket(repo, item["id"]).metadata[FOLLOW_UPS_KEY] == ["Also add a test."]

    asyncio.run(scenario())


def test_message_to_running_thread_is_queued_then_applied(repo: Path) -> None:
    async def scenario() -> None:
        workers = _FakeWorkers(hold=True)
        service = ThreadService(dispatch_fn=workers)
        item = await service.start_thread(repo, title="T", instructions="Do it.")
        for _ in polling():
            if service.list_threads(repo)[0]["status"] == "running":
                break
            await asyncio.sleep(0.01)
        running = service.list_threads(repo)[0]
        assert running["current_step"] == "shell pytest -q"
        result = await service.message_thread(repo, item["id"], "Use port 9000.")
        assert result["outcome"] == "queued"
        workers.gate.set()
        for _ in polling():
            if len(workers.calls) == 2 and service.list_threads(repo)[0]["status"] == "ready":
                break
            await asyncio.sleep(0.01)
        assert len(workers.calls) == 2
        assert _ticket(repo, item["id"]).metadata[FOLLOW_UPS_KEY] == ["Use port 9000."]

    asyncio.run(scenario())


async def _running(service: ThreadService, repo: Path) -> None:
    for _ in polling():
        if service.list_threads(repo)[0]["status"] == "running":
            return
        await asyncio.sleep(0.01)
    raise AssertionError("the thread never ran")


def test_a_repeated_message_does_not_restart_finished_work(repo: Path) -> None:
    async def scenario() -> None:
        workers = _FakeWorkers()
        service = ThreadService(dispatch_fn=workers)
        item = await service.start_thread(repo, title="T", instructions="Do it.")
        await _settle(service, repo, item["id"])
        workers.gate.clear()
        await service.message_thread(repo, item["id"], "Run the check again")
        await _running(service, repo)

        repeat = await service.message_thread(repo, item["id"], " Run the check again\n")
        assert repeat["outcome"] == "repeat"
        assert service.detail(repo, item["id"])["pending_notes"] == []
        workers.gate.set()
        assert (await _settle(service, repo, item["id"]))["status"] == "ready"
        assert len(workers.calls) == 2

        # Once the work is finished, the same words are a new request.
        again = await service.message_thread(repo, item["id"], "Run the check again")
        assert again["outcome"] == "rerun"
        await _settle(service, repo, item["id"])
        assert len(workers.calls) == 3

    asyncio.run(scenario())


def test_a_waiting_message_can_be_removed(repo: Path) -> None:
    async def scenario() -> None:
        workers = _FakeWorkers(hold=True)
        service = ThreadService(dispatch_fn=workers)
        item = await service.start_thread(repo, title="T", instructions="Do it.")
        await _running(service, repo)
        for text in ("One", "Two", "Three"):
            await service.message_thread(repo, item["id"], text)
        await service.withdraw_message(repo, item["id"], "Two")
        assert service.detail(repo, item["id"])["pending_notes"] == ["One", "Three"]
        with pytest.raises(ThreadError, match="may already have it"):
            await service.withdraw_message(repo, item["id"], "Two")
        await service.withdraw_message(repo, item["id"])
        workers.gate.set()
        assert (await _settle(service, repo, item["id"]))["status"] == "ready"
        assert len(workers.calls) == 1

    asyncio.run(scenario())


def test_message_to_failed_thread_continues_in_a_new_thread(repo: Path) -> None:
    async def scenario() -> None:
        service = ThreadService(dispatch_fn=_FakeWorkers(outcome="failed"))
        item = await service.start_thread(repo, title="Fix bug", instructions="Fix it.")
        done = await _settle(service, repo, item["id"])
        assert done["status"] == "failed"
        result = await service.message_thread(repo, item["id"], "Try the other approach.")
        assert result["outcome"] == "new_thread"
        assert result["id"] != item["id"]
        new_goal = _ticket(repo, result["id"]).goal
        assert "Try the other approach." in new_goal
        assert "Fix it." in new_goal

    asyncio.run(scenario())


def test_cancel_stops_a_running_thread(repo: Path) -> None:
    async def scenario() -> None:
        workers = _FakeWorkers(hold=True)
        service = ThreadService(dispatch_fn=workers)
        item = await service.start_thread(repo, title="T", instructions="Do it.")
        await asyncio.sleep(0.05)
        result = await service.cancel_thread(repo, item["id"])
        assert result["status"] == "cancelled"
        with pytest.raises(ThreadError):
            await service.integrate_thread(repo, item["id"])

    asyncio.run(scenario())


def test_supervisor_note_never_approves_a_waiting_thread(repo: Path) -> None:
    async def scenario() -> None:
        workers = _FakeWorkers()
        service = ThreadService(dispatch_fn=workers)
        item = await service.start_thread(repo, title="T", instructions="Do it.")
        await _settle(service, repo, item["id"])
        ledger, _ = load_super_ledger(repo)
        ledger.transition_ticket(item["id"], TicketState.BLOCKED_ON_HUMAN, blocked_reason="risky")
        held = await service.message_thread(repo, item["id"], "Keep it small.", by_user=False)
        assert held["outcome"] == "held"
        assert held["status"] == "needs_you"
        assert len(workers.calls) == 1
        approved = await service.approve_thread(repo, item["id"])
        assert approved["status"] in ("queued", "running")
        await _settle(service, repo, item["id"])
        assert _ticket(repo, item["id"]).metadata[FOLLOW_UPS_KEY] == ["Keep it small."]

    asyncio.run(scenario())


def test_supervisor_reruns_a_thread_whose_check_failed(repo: Path) -> None:
    async def scenario() -> None:
        workers = _FakeWorkers()
        service = ThreadService(dispatch_fn=workers)
        item = await service.start_thread(repo, title="T", instructions="Do it.")
        await _settle(service, repo, item["id"])
        ledger, _ = load_super_ledger(repo)
        reason = "Verification failed after 1 attempt(s): exit 127"
        ledger.transition_ticket(
            item["id"],
            TicketState.BLOCKED_ON_HUMAN,
            blocked_reason=reason,
            metadata_update={"check_failed": reason},
        )
        again = await service.message_thread(repo, item["id"], "Run it again.", by_user=False)
        assert again["outcome"] == "rerun"
        await _settle(service, repo, item["id"])
        assert len(workers.calls) == 2

        # A later wait for approval is not covered by the old failed check.
        ledger, _ = load_super_ledger(repo)
        ledger.transition_ticket(item["id"], TicketState.BLOCKED_ON_HUMAN, blocked_reason="risky")
        held = await service.message_thread(repo, item["id"], "Go on.", by_user=False)
        assert held["outcome"] == "held"
        assert len(workers.calls) == 2

    asyncio.run(scenario())


def test_stale_running_thread_reads_as_stopped(repo: Path) -> None:
    async def scenario() -> None:
        workers = _FakeWorkers(hold=True)
        service = ThreadService(dispatch_fn=workers)
        item = await service.start_thread(repo, title="T", instructions="Do it.")
        await asyncio.sleep(0.05)
        # A second service has no live worker for the dispatched ticket, as after a restart.
        summary = ThreadService(dispatch_fn=_FakeWorkers()).list_threads(repo)[0]
        assert summary["id"] == item["id"]
        assert summary["status"] == "failed"
        assert "Agent Forge closed" in summary["detail"]
        workers.gate.set()
        await _settle(service, repo, item["id"])

    asyncio.run(scenario())


def test_supervisor_tools_start_list_and_read(repo: Path) -> None:
    async def scenario() -> None:
        service = ThreadService(dispatch_fn=_FakeWorkers())
        tools = create_supervisor_registry(service, repo)
        names = {d.name for d in tools.list_definitions()}
        assert names == {
            "start_thread",
            "list_threads",
            "read_thread",
            "wait_for_threads",
            "message_thread",
            "rerun_check",
            "start_queued_thread",
            "cancel_thread",
            "integrate_thread",
            "open_pull_request",
            "set_when_done",
            "git_status",
            "git_commit",
            "git_unstage",
            "apply_thread",
            "apply_threads",
            "resolve_thread",
            "pull_branch",
            "read_file",
            "list_directory",
            "search_code",
        }
        assert tools.get("read_file").side_effecting is False
        assert tools.get("integrate_thread").requires_approval is False
        assert tools.get("git_commit").requires_approval is True
        assert tools.get("git_unstage").requires_approval is True
        assert tools.get("git_status").side_effecting is False
        assert tools.get("list_threads").side_effecting is False
        sandbox = NullSandbox()
        started = await tools.get("start_thread").execute(
            {"title": "Docs", "instructions": "Write README usage."}, sandbox
        )
        assert started.error is None
        assert "Started thread" in started.output
        waited = await tools.get("wait_for_threads").execute({"timeout_seconds": 5}, sandbox)
        assert "ready" in waited.output
        listed = await tools.get("list_threads").execute({}, sandbox)
        assert "Docs" in listed.output
        tid = service.list_threads(repo)[0]["id"]
        read = await tools.get("read_thread").execute({"thread_id": tid}, sandbox)
        assert "Write README usage." in read.output
        bad = await tools.get("read_thread").execute({"thread_id": "tkt-0000000000"}, sandbox)
        assert bad.error

    asyncio.run(scenario())


def test_null_sandbox_refuses_commands_and_files() -> None:
    async def scenario() -> None:
        box = NullSandbox()
        await box.start("/tmp")
        assert (await box.exec("ls")).exit_code == 1
        with pytest.raises(FileNotFoundError):
            await box.read_file("/workspace/a")
        with pytest.raises(PermissionError):
            await box.write_file("/workspace/a", "x")

    asyncio.run(scenario())


def test_supervisor_prompt_names_the_workspace(repo: Path) -> None:
    prompt = build_supervisor_prompt(repo)
    assert "app.py" in prompt
    assert "threads" in prompt
    assert '("merge" now)' in build_supervisor_prompt(repo, on_ready="merge")


def test_session_new_reads_the_supervisor_role(tmp_path: Path) -> None:
    assert _requested_role({"_meta": {"agentForge": {"role": "supervisor"}}}) == SUPERVISOR_ROLE
    assert _requested_role({"_meta": {"agentForge": {"role": "admin"}}}) == "agent"
    assert _requested_role({}) == "agent"
    store = SessionStore(tmp_path / "sessions")
    server = ACPServer(session_store=store, approval_mode="auto")
    session = server._create_acp_session(
        session_id="sess_sup", cwd=str(tmp_path), mcp_servers={}, role=SUPERVISOR_ROLE
    )
    assert session.approval_mode == "prompt"
    summary = store.list_sessions(repo_path=tmp_path)[0]
    assert summary.role == SUPERVISOR_ROLE
    assert summary.title == ""  # its first prompt names it
    restored = ACPServer(session_store=store)._restore_acp_session(
        session_id="sess_sup", raw_cwd=str(tmp_path), incoming_mcp={}
    )
    assert restored is not None
    assert restored.role == SUPERVISOR_ROLE


@pytest.mark.parametrize("route", ["/workspace/super/threads", "/workspace/super/swarms"])
def test_a_slow_git_does_not_hold_up_other_requests(
    repo: Path, monkeypatch: pytest.MonkeyPatch, route: str
) -> None:
    """Saving a key must not wait while git prepares the folder (#1002)."""
    monkeypatch.setenv("AGENT_FORGE_ACP_TOKEN", "test-token")
    started, answered = threading.Event(), threading.Event()
    in_time: list[bool] = []

    def slow_thread_root(folder: Path) -> Path:
        started.set()
        in_time.append(answered.wait(timeout=10))
        return folder

    monkeypatch.setattr("agent_forge.acp.ws_super_routes.thread_root", slow_thread_root)
    app = create_acp_ws_app(workspace_root=repo, server_factory=lambda: ACPServer())
    with TestClient(app) as client, ThreadPoolExecutor(max_workers=1) as pool:
        client.post("/auth/session", headers={"Authorization": "Bearer test-token"})
        slow = pool.submit(client.get, route)
        assert started.wait(timeout=10)
        assert client.get("/settings/provider-keys").status_code == 200
        answered.set()
        assert slow.result(timeout=20).status_code == 200
    assert in_time == [True]


def test_thread_routes_drive_a_thread(repo: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("AGENT_FORGE_ACP_TOKEN", "test-token")
    workers = _FakeWorkers()
    app = create_acp_ws_app(
        workspace_root=repo,
        server_factory=lambda: ACPServer(),
        super_dispatch_fn=workers,
    )
    with TestClient(app) as client:
        token = client.post("/auth/session", headers={"Authorization": "Bearer test-token"})
        assert token.status_code == 200
        csrf = token.json()["csrfToken"]
        headers = {"X-CSRF-Token": csrf}
        empty = client.get("/workspace/super/threads")
        assert empty.status_code == 200
        assert empty.json()["threads"] == []
        settings = client.post(
            "/workspace/super/threads/settings",
            json={"verify_command": "pytest -q"},
            headers=headers,
        )
        assert settings.json()["settings"]["effective_verify_command"] == "pytest -q"
        service: ThreadService = app.state.thread_service

        async def _start() -> dict[str, Any]:
            return await service.start_thread(repo, title="T", instructions="Do it.")

        item = client.portal.call(_start) if hasattr(client, "portal") else None
        assert item is not None
        tid = item["id"]
        for _ in polling():
            if client.get("/workspace/super/threads").json()["threads"][0]["status"] == "ready":
                break
            time.sleep(0.01)
        detail = client.get(f"/workspace/super/threads/{tid}")
        assert detail.status_code == 200
        assert detail.json()["goal"] == "Do it."
        missing = client.get("/workspace/super/threads/tkt-0000000000")
        assert missing.status_code == 404
        # Its check did not fail, and it has no earlier run: both say so.
        for action in ("recheck", "earlier-result"):
            refused = client.post(f"/workspace/super/threads/{tid}/{action}", headers=headers)
            assert refused.status_code == 409, action
        cancel = client.post(f"/workspace/super/threads/{tid}/cancel", headers=headers)
        assert cancel.status_code == 200
        assert cancel.json()["thread"]["status"] == "cancelled"
        again = client.post(f"/workspace/super/threads/{tid}/integrate", headers=headers)
        assert again.status_code == 409
        command = workers.calls[0].verify_command
        assert (command() if callable(command) else command) == "pytest -q"


def test_supervisor_chat_turn_starts_a_thread_with_only_thread_tools(
    repo: Path, tmp_path: Path
) -> None:
    from unittest.mock import AsyncMock

    from agent_forge.config import ForgeConfig
    from agent_forge.llm.base import LLMResponse, TokenUsage, ToolCall

    from .test_acp_stateful_sessions import _collect_until_id, _QueueReader, _QueueWriter

    seen: list[dict[str, Any]] = []
    replies = iter(
        [
            LLMResponse(
                content="",
                tool_calls=[
                    ToolCall(
                        id="c1",
                        name="start_thread",
                        arguments={"title": "Health", "instructions": "Add /health."},
                    )
                ],
                usage=TokenUsage(10, 5, 15),
                finish_reason="tool_calls",
            ),
            LLMResponse(
                content="Started one thread.",
                tool_calls=[],
                usage=TokenUsage(10, 5, 15),
                finish_reason="stop",
            ),
        ]
    )

    async def _complete(messages: list[Any], **kwargs: Any) -> LLMResponse:
        seen.append({"system": messages[0].content, "tools": kwargs.get("tools")})
        return next(replies)

    llm = AsyncMock()
    llm.complete.side_effect = _complete

    async def scenario() -> None:
        service = ThreadService(dispatch_fn=_FakeWorkers())
        server = ACPServer(
            config=ForgeConfig(),
            session_store=SessionStore(base_dir=tmp_path / "sessions"),
            provider_factory=lambda _p, _k: llm,
        )
        server.share_thread_service(service)
        reader, writer = _QueueReader(), _QueueWriter()
        task = asyncio.create_task(server.serve(reader, writer))
        await reader.feed({"jsonrpc": "2.0", "id": 1, "method": "initialize", "params": {}})
        await _collect_until_id(writer, 1)
        await reader.feed(
            {
                "jsonrpc": "2.0",
                "id": 2,
                "method": "session/new",
                "params": {"cwd": str(repo), "_meta": {"agentForge": {"role": "supervisor"}}},
            }
        )
        _, created = await _collect_until_id(writer, 2)
        sid = created["result"]["sessionId"]
        await reader.feed(
            {
                "jsonrpc": "2.0",
                "id": 3,
                "method": "session/prompt",
                "params": {"sessionId": sid, "prompt": [{"type": "text", "text": "Add health"}]},
            }
        )
        _, done = await _collect_until_id(writer, 3)
        assert done["result"]["stopReason"] == "end_turn"
        await reader.feed({"jsonrpc": "2.0", "id": 4, "method": "session/list", "params": {}})
        _, listed = await _collect_until_id(writer, 4)
        roles = {s["sessionId"]: s["_meta"]["role"] for s in listed["result"]["sessions"]}
        assert roles[sid] == SUPERVISOR_ROLE
        await reader.close()
        await task
        threads = await service.wait(repo, timeout_seconds=5)
        assert [t["title"] for t in threads] == ["Health"]

    asyncio.run(scenario())
    assert seen[0]["system"].startswith("You are the Super-Agent")
    tool_names = {getattr(t, "name", None) for t in seen[0]["tools"] or []}
    assert "start_thread" in tool_names
    assert "shell" not in tool_names
    assert "write_file" not in tool_names


def test_integrate_keeps_unrelated_local_edits_and_merges(repo: Path) -> None:
    async def scenario() -> None:
        (repo / "notes.txt").write_text("base\n", encoding="utf-8")
        _git(repo, "add", "notes.txt")
        _git(repo, "commit", "-q", "-m", "notes")
        service = ThreadService(dispatch_fn=_FakeWorkers(change={"app.py": "VALUE = 2\n"}))
        service.update_settings(repo, verify_command=None)
        item = await service.start_thread(repo, title="Bump value", instructions="Set 2.")
        await _settle(service, repo, item["id"])
        (repo / "notes.txt").write_text("my edit\n", encoding="utf-8")
        merged = await service.integrate_thread(repo, item["id"])
        assert merged["status"] == "merged"
        assert merged["integration"] is None
        assert (repo / "app.py").read_text(encoding="utf-8") == "VALUE = 2\n"
        assert (repo / "notes.txt").read_text(encoding="utf-8") == "my edit\n"

    asyncio.run(scenario())


def test_merge_blocked_by_overlapping_edits_keeps_the_work_and_never_stashes(repo: Path) -> None:
    async def scenario() -> None:
        service = ThreadService(dispatch_fn=_FakeWorkers(change={"app.py": "VALUE = 2\n"}))
        item = await service.start_thread(repo, title="Bump value", instructions="Set 2.")
        await _settle(service, repo, item["id"])
        (repo / "app.py").write_text("VALUE = 1\nOTHER = 3\n", encoding="utf-8")
        # Studio says why Merge would wait before anyone clicks it.
        listed = service.list_threads(repo)[0]
        assert "overlap" in listed["merge_blocked"]

        for _ in range(3):
            blocked = await service.integrate_thread(repo, item["id"])
        assert blocked["status"] == "ready"
        assert blocked["integration"]["status"] == "dirty"
        assert blocked["integration"]["files"] == ["app.py"]
        assert "stays committed" in blocked["integration"]["detail"]
        assert "stash" not in blocked["integration"]["detail"]
        # The branch survives, the user's edit is untouched, and nothing was stashed.
        assert "agent-forge/super/" in _git(repo, "branch", "--list", "agent-forge/super/*")
        assert (repo / "app.py").read_text(encoding="utf-8") == "VALUE = 1\nOTHER = 3\n"
        assert _git(repo, "stash", "list").strip() == ""
        # Clicking again does not stack the same note.
        blocked_notes = [
            a for a in service.detail(repo, item["id"])["activity"] if a["kind"] == "blocked"
        ]
        assert len(blocked_notes) == 1

    asyncio.run(scenario())


def test_merge_blocker_names_a_snapshot_of_the_users_own_edits(repo: Path) -> None:
    """Identical edits on both sides are the user's own work, not an overlap (#714)."""

    async def scenario() -> None:
        service = ThreadService(dispatch_fn=_FakeWorkers(change={"app.py": "VALUE = 2\n"}))
        item = await service.start_thread(repo, title="Bump value", instructions="Set 2.")
        await _settle(service, repo, item["id"])
        (repo / "app.py").write_text("VALUE = 2\n", encoding="utf-8")
        blocked = service.list_threads(repo)[0]["merge_blocked"]
        assert "started from your uncommitted changes to app.py" in blocked
        assert "overlap" not in blocked

    asyncio.run(scenario())


def test_merge_blocker_names_only_files_that_clash_with_the_thread(repo: Path) -> None:
    """The user's other snapshot edits are not listed as an overlap (#734)."""

    async def scenario() -> None:
        (repo / "README.md").write_text("Original\n", encoding="utf-8")
        _git(repo, "add", "README.md")
        _git(repo, "commit", "-q", "-m", "readme")
        workers = _FakeWorkers(change={"app.py": "VALUE = 2\n", "README.md": "Mine\n"})
        service = ThreadService(dispatch_fn=workers)
        item = await service.start_thread(repo, title="Bump value", instructions="Set 2.")
        await _settle(service, repo, item["id"])
        # README.md matches the branch, like the user's own edit in a snapshot;
        # app.py differs from it and clashes with the thread's change.
        (repo / "README.md").write_text("Mine\n", encoding="utf-8")
        (repo / "app.py").write_text("VALUE = 1\nOTHER = 3\n", encoding="utf-8")
        blocked = service.list_threads(repo)[0]["merge_blocked"]
        assert (
            blocked == "Your uncommitted changes to app.py overlap this change. Commit them first."
        )

    asyncio.run(scenario())


def test_finished_thread_is_committed_and_waits_by_default(repo: Path) -> None:
    async def scenario() -> None:
        service = ThreadService(dispatch_fn=_FakeWorkers(change={"app.py": "VALUE = 2\n"}))
        assert service.settings(repo)["on_ready"] == "ask"
        item = await service.start_thread(repo, title="Bump value", instructions="Set 2.")
        done = await _settle(service, repo, item["id"])
        assert done["status"] == "ready"
        assert done["branch"].startswith("agent-forge/super/")
        assert (repo / "app.py").read_text(encoding="utf-8") == "VALUE = 1\n"
        texts = [a["text"] for a in service.detail(repo, item["id"])["activity"]]
        assert f"Committed on branch {done['branch']}" in texts

    asyncio.run(scenario())


def test_merge_policy_merges_on_its_own_and_keeps_its_diff(repo: Path) -> None:
    async def scenario() -> None:
        service = ThreadService(dispatch_fn=_FakeWorkers(change={"app.py": "VALUE = 2\n"}))
        service.set_on_ready(repo, "merge")
        item = await service.start_thread(repo, title="Bump value", instructions="Set 2.")
        done = await _settle(service, repo, item["id"])
        assert done["status"] == "merged"
        assert done["has_diff"] is True
        assert (repo / "app.py").read_text(encoding="utf-8") == "VALUE = 2\n"
        # The branch is gone, but the change can still be shown.
        assert _git(repo, "branch", "--list", "agent-forge/super/*").strip() == ""
        diff = load_ticket_diff_files(repo, _ticket(repo, item["id"]))
        assert [f["path"] for f in diff["files"]] == ["app.py"]
        assert diff["files"][0]["oldText"] == "VALUE = 1\n"
        assert diff["files"][0]["newText"] == "VALUE = 2\n"
        texts = [a["text"] for a in service.detail(repo, item["id"])["activity"]]
        assert "Merged into your branch" in texts

    asyncio.run(scenario())


def test_a_finished_thread_stays_live_until_its_merge_is_decided(
    repo: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Between the end of a run and its merge, no reader sees a thread nothing follows."""
    seen: list[dict[str, Any]] = []
    record = ThreadService._record_problems

    def look_then_record(self: ThreadService, root: Path, ticket: Any) -> Any:
        # The run is over and the merge has not started: what a reader gets now.
        seen.extend(self.list_threads(root))
        return record(self, root, ticket)

    monkeypatch.setattr(ThreadService, "_record_problems", look_then_record)

    async def scenario() -> None:
        service = ThreadService(dispatch_fn=_FakeWorkers(change={"app.py": "VALUE = 2\n"}))
        service.set_on_ready(repo, "merge")
        item = await service.start_thread(repo, title="Bump value", instructions="Set 2.")
        done = await _settle(service, repo, item["id"])
        assert [(t["status"], t["live"]) for t in seen] == [("ready", True)]
        assert (done["status"], done["live"]) == ("merged", False)

    asyncio.run(scenario())


def test_a_thread_read_just_before_its_merge_is_not_reported_as_waiting(
    repo: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """A read that starts before the merge and ends after it knows its state is old."""
    service = ThreadService(dispatch_fn=_FakeWorkers(change={"app.py": "VALUE = 2\n"}))
    record, elsewhere = ThreadService._record_problems, super_threads.runs_elsewhere
    ledger_read = threading.Event()
    reader = ThreadPoolExecutor(max_workers=1, thread_name_prefix="slow-reader")
    reads: list[Any] = []

    def read_then_record(self: ThreadService, root: Path, ticket: Any) -> Any:
        reads.append(reader.submit(self.list_threads, root))
        assert ledger_read.wait(timeout=10)
        return record(self, root, ticket)

    def slow_in_the_reader(root: Path) -> bool:
        if threading.current_thread().name.startswith("slow-reader"):
            ledger_read.set()
            for _ in polling():
                if not service.live_ids():
                    break
                time.sleep(0.01)
        return elsewhere(root)

    monkeypatch.setattr(ThreadService, "_record_problems", read_then_record)
    monkeypatch.setattr(super_threads, "runs_elsewhere", slow_in_the_reader)

    async def scenario() -> None:
        service.set_on_ready(repo, "merge")
        item = await service.start_thread(repo, title="Bump value", instructions="Set 2.")
        done = await _settle(service, repo, item["id"])
        assert (done["status"], done["live"]) == ("merged", False)

    with reader:
        asyncio.run(scenario())
    assert [(t["status"], t["live"]) for t in reads[0].result()] == [("ready", True)]


def test_a_thread_that_waits_for_the_user_is_not_live_once_settled(repo: Path) -> None:
    async def scenario() -> None:
        service = ThreadService(dispatch_fn=_FakeWorkers(change={"app.py": "VALUE = 2\n"}))
        item = await service.start_thread(repo, title="Bump value", instructions="Set 2.")
        done = await _settle(service, repo, item["id"])
        assert (done["status"], done["live"]) == ("ready", False)
        assert service.live_count == 0

    asyncio.run(scenario())


def test_policy_is_saved_with_the_folder(repo: Path) -> None:
    ThreadService().set_on_ready(repo, "pull_request")
    assert ThreadService().settings(repo)["on_ready"] == "pull_request"
    with pytest.raises(ThreadError):
        ThreadService().set_on_ready(repo, "yolo")


def test_pull_request_policy_opens_a_pr_and_leaves_the_checkout_alone(repo: Path) -> None:
    opened: list[dict[str, Any]] = []

    async def fake_opener(root: Path, *, branch: str, title: str, body: str) -> str:
        opened.append({"root": root, "branch": branch, "title": title})
        return "https://github.com/o/r/pull/7"

    async def scenario() -> None:
        service = ThreadService(
            dispatch_fn=_FakeWorkers(change={"app.py": "VALUE = 2\n"}), pr_opener=fake_opener
        )
        service.set_on_ready(repo, "pull_request")
        (repo / "app.py").write_text("VALUE = 1\nMINE = 1\n", encoding="utf-8")
        item = await service.start_thread(repo, title="Bump value", instructions="Set 2.")
        await _settle(service, repo, item["id"])
        row = service.list_threads(repo)[0]
        assert row["status"] == "ready"
        assert row["pr_url"] == "https://github.com/o/r/pull/7"
        assert opened == [{"root": repo, "branch": row["branch"], "title": "Bump value"}]
        assert (repo / "app.py").read_text(encoding="utf-8") == "VALUE = 1\nMINE = 1\n"
        # Opening again returns the same pull request.
        again = await service.open_thread_pr(repo, item["id"])
        assert again["pr_url"] == row["pr_url"]
        assert len(opened) == 1

    asyncio.run(scenario())


def test_pull_request_failure_says_why(repo: Path) -> None:
    from agent_forge.super_agent.thread_pr import PullRequestError

    async def no_remote(root: Path, **_kw: Any) -> str:
        raise PullRequestError("This folder has no 'origin' remote to open a pull request on.")

    async def scenario() -> None:
        service = ThreadService(
            dispatch_fn=_FakeWorkers(change={"app.py": "VALUE = 2\n"}), pr_opener=no_remote
        )
        item = await service.start_thread(repo, title="Bump value", instructions="Set 2.")
        await _settle(service, repo, item["id"])
        with pytest.raises(ThreadError, match="origin"):
            await service.open_thread_pr(repo, item["id"])
        row = service.list_threads(repo)[0]
        assert row["status"] == "ready"
        assert "origin" in row["integration"]["detail"]

    asyncio.run(scenario())


def test_open_pull_request_needs_a_github_remote(repo: Path) -> None:
    from agent_forge.super_agent.thread_pr import PullRequestError, open_pull_request

    async def scenario() -> None:
        with pytest.raises(PullRequestError, match="origin"):
            await open_pull_request(repo, branch="x", title="t", body="b")
        _git(repo, "remote", "add", "origin", "https://gitlab.com/o/r.git")
        with pytest.raises(PullRequestError, match="GitHub"):
            await open_pull_request(repo, branch="x", title="t", body="b")

    asyncio.run(scenario())


def test_queued_thread_without_a_worker_asks_to_be_started(repo: Path) -> None:
    async def scenario() -> None:
        service = ThreadService(dispatch_fn=_FakeWorkers())
        item = await service.start_thread(repo, title="Bump value", instructions="Set 2.")
        await _settle(service, repo, item["id"])
        # Something outside the thread service puts it back in the queue, as an
        # Inbox approval does; no worker will pick it up on its own.
        ledger, _ = load_super_ledger(repo)
        ledger.transition_ticket(item["id"], TicketState.BLOCKED_ON_HUMAN)
        ledger.transition_ticket(item["id"], TicketState.ADMITTED)

        fresh = ThreadService(dispatch_fn=_FakeWorkers())
        row = fresh.list_threads(repo)[0]
        assert row["status"] == "needs_you"
        assert "Let it run" in row["detail"]
        await fresh.approve_thread(repo, item["id"])
        done = await _settle(fresh, repo, item["id"])
        assert done["status"] == "ready"

    asyncio.run(scenario())


def _lose_work_like_before_387(repo: Path, tid: str, sha: str = "") -> str:
    """Do what older Studio did on a failed merge: drop the branch and requeue."""
    ledger, _ = load_super_ledger(repo)
    ticket = ledger.get_ticket(tid)
    sha = sha or _git(repo, "rev-parse", ticket.branch).strip()
    _git(repo, "branch", "-D", ticket.branch)
    ledger.transition_ticket(
        tid,
        TicketState.BLOCKED_ON_HUMAN,
        blocked_reason="Primary repository has uncommitted changes",
        metadata_update={"commit_sha": sha},
    )
    ledger.transition_ticket(tid, TicketState.ADMITTED)
    return sha


def test_finished_work_lost_by_an_older_studio_comes_back_ready(repo: Path) -> None:
    async def scenario() -> None:
        service = ThreadService(dispatch_fn=_FakeWorkers(change={"app.py": "VALUE = 2\n"}))
        service.update_settings(repo, verify_command=None)
        item = await service.start_thread(repo, title="Bump value", instructions="Set 2.")
        await _settle(service, repo, item["id"])
        _lose_work_like_before_387(repo, item["id"])

        fresh = ThreadService(dispatch_fn=_FakeWorkers())
        row = fresh.list_threads(repo)[0]
        assert row["status"] == "ready"
        assert row["has_diff"] is True
        diff = load_ticket_diff_files(repo, _ticket(repo, item["id"]))
        assert [f["path"] for f in diff["files"]] == ["app.py"]
        merged = await fresh.integrate_thread(repo, item["id"])
        assert merged["status"] == "merged"
        assert (repo / "app.py").read_text(encoding="utf-8") == "VALUE = 2\n"

    asyncio.run(scenario())


def test_lost_work_already_in_the_branch_reads_as_merged(repo: Path) -> None:
    async def scenario() -> None:
        service = ThreadService(dispatch_fn=_FakeWorkers(change={"app.py": "VALUE = 2\n"}))
        service.update_settings(repo, verify_command=None)
        item = await service.start_thread(repo, title="Bump value", instructions="Set 2.")
        await _settle(service, repo, item["id"])
        branch = _ticket(repo, item["id"]).branch
        _git(repo, "merge", "-q", "--no-edit", branch)
        _lose_work_like_before_387(repo, item["id"])

        row = ThreadService(dispatch_fn=_FakeWorkers()).list_threads(repo)[0]
        assert row["status"] == "merged"
        assert row["has_diff"] is True

    asyncio.run(scenario())


def test_work_that_is_gone_asks_to_run_again(repo: Path) -> None:
    async def scenario() -> None:
        service = ThreadService(dispatch_fn=_FakeWorkers(change={"app.py": "VALUE = 2\n"}))
        service.update_settings(repo, verify_command=None)
        item = await service.start_thread(repo, title="Bump value", instructions="Set 2.")
        await _settle(service, repo, item["id"])
        _lose_work_like_before_387(repo, item["id"], sha="0" * 40)

        row = ThreadService(dispatch_fn=_FakeWorkers()).list_threads(repo)[0]
        assert row["status"] == "needs_you"
        assert "no longer in the repository" in row["detail"]

    asyncio.run(scenario())


def test_retry_runs_a_failed_thread_again_on_the_picked_model(repo: Path) -> None:
    from agent_forge.acp.protocol import model_providers
    from agent_forge.config import load_config
    from agent_forge.super_agent.super_threads import ThreadError

    cfg = load_config()
    mapping = model_providers(cfg)
    model, providers = next(iter(mapping.items()))

    async def scenario() -> None:
        workers = _FakeWorkers(outcome="failed")
        service = ThreadService(dispatch_fn=workers, config_loader=lambda: cfg)
        item = await service.start_thread(repo, title="Fix bug", instructions="Fix it.")
        done = await _settle(service, repo, item["id"])
        assert done["status"] == "failed"
        assert done["error"]["actions"], "a failed thread explains how to recover"
        workers.outcome = "ready"
        again = await service.retry_thread(repo, item["id"], model=model)
        assert again["outcome"] == "new_thread"
        assert again["continues"] == item["id"]
        old = next(t for t in service.list_threads(repo) if t["id"] == item["id"])
        assert old["status"] == "cancelled", "a retried thread no longer waits for you"
        assert old["error"] is None
        await _settle(service, repo, again["id"])
        assert workers.calls[-1].provider == providers[0]
        assert workers.calls[-1].model == model
        with pytest.raises(ThreadError):
            await service.retry_thread(repo, item["id"], model="no-such-model")
        with pytest.raises(ThreadError):
            await service.retry_thread(repo, again["id"])

    asyncio.run(scenario())


def test_ticket_workers_cannot_commit_or_branch() -> None:
    from agent_forge.orchestration.super_agent_work import _without_git_writes
    from agent_forge.tools import create_default_registry

    names = {d.name for d in _without_git_writes(create_default_registry()).list_definitions()}
    assert "git_commit" not in names
    assert "git_create_branch" not in names
    assert "read_file" in names


def test_a_thread_with_nothing_to_change_says_so_instead_of_merged(repo: Path) -> None:
    async def scenario() -> None:
        workers = _FakeWorkers()
        service = ThreadService(dispatch_fn=workers)
        item = await service.start_thread(repo, title="Add health route", instructions="Add it.")
        await _settle(service, repo, item["id"])
        ledger, _ = load_super_ledger(repo)
        ledger.transition_ticket(
            item["id"],
            TicketState.INTEGRATED,
            verification_summary="Nothing to change: the worker found the work already done.",
            metadata_update={
                "integration_status": "no_changes",
                "verification_reason": "no_change",
            },
        )
        row = next(t for t in service.list_threads(repo) if t["id"] == item["id"])
        assert row["status"] == "merged"
        assert row["no_change"] is True
        assert row["detail"].startswith("Nothing to change")

    asyncio.run(scenario())


def test_old_integrate_wording_reads_as_merge(repo: Path) -> None:
    async def scenario() -> None:
        workers = _FakeWorkers()
        service = ThreadService(dispatch_fn=workers)
        item = await service.start_thread(repo, title="Document health", instructions="Doc it.")
        await _settle(service, repo, item["id"])
        ledger, _ = load_super_ledger(repo)
        ledger.transition_ticket(
            item["id"],
            TicketState.CONFLICT,
            verification_summary="Review the diff before you integrate it.",
        )
        row = next(t for t in service.list_threads(repo) if t["id"] == item["id"])
        assert "before you merge it" in row["detail"]
        assert "integrate" not in row["detail"]

    asyncio.run(scenario())


def test_a_thread_stopped_by_its_budget_continues_from_its_work(repo: Path) -> None:
    async def scenario() -> None:
        branch = _commit_branch(repo, "agent-forge/super/partial", {"db.py": "x = 1\n"})
        sha = _git(repo, "rev-parse", branch)
        workers = _FakeWorkers(outcome="failed")
        workers.fail_with = {
            "branch": branch,
            "metadata_update": {"stopped_on_limit": True, "partial_commit": sha},
        }
        service = ThreadService(dispatch_fn=workers)
        item = await service.start_thread(repo, title="Add ORM", instructions="Add an ORM.")
        await _settle(service, repo, item["id"])
        ticket = _ticket(repo, item["id"])
        # Thread budgets are sized for a whole task, not one chat turn.
        assert ticket.budget.max_tokens >= 500_000
        assert ticket.budget.max_iterations >= 40
        row = next(t for t in service.list_threads(repo) if t["id"] == item["id"])
        assert "per-run limit" in row["detail"]
        assert branch in row["detail"]

        workers.outcome = "ready"
        again = await service.retry_thread(repo, item["id"])
        follow = _ticket(repo, again["id"])
        assert follow.metadata["resume_from"] == sha
        assert "stopped at agent-forge's per-run limit" in follow.goal

        fresh = await service.retry_thread(repo, item["id"], fresh=True)
        assert "resume_from" not in _ticket(repo, fresh["id"]).metadata
        await _settle(service, repo, again["id"])
        await _settle(service, repo, fresh["id"])

    asyncio.run(scenario())


def test_an_outcome_that_repeats_the_last_error_is_shown_once() -> None:
    from agent_forge.super_agent.super_threads import _ThreadRuntime

    rt = _ThreadRuntime()
    rt.add("error", "Token budget exceeded")
    rt.add("state", "Failed: Token budget exceeded")
    assert [(a.kind, a.text) for a in rt.activity] == [("error", "Failed: Token budget exceeded")]


def test_apply_lands_a_thread_as_uncommitted_edits_despite_staged_changes(repo: Path) -> None:
    async def scenario() -> None:
        service = ThreadService(dispatch_fn=_FakeWorkers(change={"new.py": "X = 1\n"}))
        item = await service.start_thread(repo, title="Add module", instructions="Add new.py.")
        await _settle(service, repo, item["id"])
        (repo / "app.py").write_text("VALUE = 7\n", encoding="utf-8")
        _git(repo, "add", "app.py")
        applied = await service.apply_thread(repo, item["id"])
        assert applied["status"] == "merged"
        assert applied["landed"] == "applied"
        assert "not committed" in applied["detail"]
        assert (repo / "new.py").read_text(encoding="utf-8") == "X = 1\n"
        # The user's staged edit stays staged; the thread's file is not staged.
        assert _git(repo, "diff", "--cached", "--name-only").split() == ["app.py"]
        assert "new.py" in _git(repo, "status", "--porcelain")
        # The diff stays viewable.
        assert service.list_threads(repo)[0]["has_diff"] is True

    asyncio.run(scenario())


def test_apply_conflict_writes_nothing_and_keeps_the_thread_ready(repo: Path) -> None:
    async def scenario() -> None:
        service = ThreadService(dispatch_fn=_FakeWorkers(change={"app.py": "VALUE = 2\n"}))
        item = await service.start_thread(repo, title="Bump", instructions="Set 2.")
        await _settle(service, repo, item["id"])
        (repo / "app.py").write_text("VALUE = 9\n", encoding="utf-8")
        result = await service.apply_thread(repo, item["id"])
        assert result["status"] == "ready"
        assert result["integration"]["status"] == "conflict"
        assert result["integration"]["files"] == ["app.py"]
        assert (repo / "app.py").read_text(encoding="utf-8") == "VALUE = 9\n"

    asyncio.run(scenario())


def test_merged_pull_request_marks_the_thread_and_asks_for_a_pull(repo: Path) -> None:
    async def scenario() -> None:
        async def opener(_root: Path, **_kw: Any) -> str:
            return "https://github.com/o/r/pull/7"

        states = {"value": {"state": "open", "merge_commit": ""}}

        async def reader(_url: str) -> dict[str, str]:
            return states["value"]

        service = ThreadService(
            dispatch_fn=_FakeWorkers(change={"app.py": "VALUE = 2\n"}),
            pr_opener=opener,
            pr_state_reader=reader,
        )
        item = await service.start_thread(repo, title="Bump", instructions="Set 2.")
        await _settle(service, repo, item["id"])
        opened = await service.open_thread_pr(repo, item["id"])
        assert opened["pr_state"] == "open"
        assert await service.refresh_pull_requests(repo) == []
        states["value"] = {"state": "merged", "merge_commit": "0" * 40}
        changed = await service.refresh_pull_requests(repo)
        assert changed[0]["status"] == "merged"
        assert changed[0]["landed"] == "pr_merged"
        assert changed[0]["needs_pull"] is True
        assert "Pull" in changed[0]["detail"]
        snap = service.snapshot(repo)
        assert snap["folder"] == {"git": True, "remote": "", "branch": "main"}

    asyncio.run(scenario())


def test_pull_without_a_remote_says_why(repo: Path) -> None:
    async def scenario() -> None:
        service = ThreadService(dispatch_fn=_FakeWorkers())
        with pytest.raises(ThreadError, match="no 'origin' remote"):
            await service.pull(repo)

    asyncio.run(scenario())


def test_threads_work_in_a_folder_that_is_not_a_git_repository(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    from agent_forge.super_agent.shadow_repo import thread_root

    monkeypatch.setattr(
        "agent_forge.orchestration.super_agent_store.USER_CONFIG_DIR", tmp_path / "user-cfg"
    )

    folder = tmp_path / "plain"
    folder.mkdir()
    (folder / "app.py").write_text("VALUE = 1\n", encoding="utf-8")

    async def scenario() -> None:
        root = thread_root(folder, base=tmp_path / "copies")
        service = ThreadService(dispatch_fn=_FakeWorkers(change={"extra.py": "X = 1\n"}))
        item = await service.start_thread(root, title="Add module", instructions="Add extra.py.")
        done = await _settle(service, root, item["id"])
        assert done["status"] == "ready"
        assert service.snapshot(root)["folder"]["git"] is False
        assert service.list_threads(root)[0]["merge_blocked"] == ""
        with pytest.raises(ThreadError, match="not a git repository"):
            await service.integrate_thread(root, item["id"])
        (folder / "app.py").write_text("VALUE = 5\n", encoding="utf-8")
        applied = await service.apply_thread(root, item["id"])
        assert applied["landed"] == "applied"
        assert (folder / "extra.py").read_text(encoding="utf-8") == "X = 1\n"
        assert (folder / "app.py").read_text(encoding="utf-8") == "VALUE = 5\n"
        assert not (folder / ".git").exists()

    asyncio.run(scenario())


class _ResolvingWorkers(_FakeWorkers):
    """The first run changes app.py; a later run resolves the conflict markers it is given."""

    def __init__(self) -> None:
        super().__init__(change={"app.py": "VALUE = 2\n"})
        self.seen: list[str] = []

    async def __call__(self, request: DispatchRequest) -> DispatchResult:
        ledger, _ = load_super_ledger(request.root)
        ticket = next(
            t
            for t in ledger.list_tickets(parent_input_id=request.parent_input_id)
            if t.state == TicketState.ADMITTED
        )
        start = str(ticket.metadata.get("resume_from") or "")
        if not start:
            return await super().__call__(request)
        self.calls.append(request)
        tid = ticket.ticket_id
        ledger.transition_ticket(tid, TicketState.DISPATCHED, attempts=ticket.attempts + 1)
        branch = f"agent-forge/super/{tid}-a2"
        wt = request.root.parent / "wt-resolve"
        _git(request.root, "worktree", "add", "-q", "-b", branch, str(wt), start)
        self.seen.append((wt / "app.py").read_text(encoding="utf-8"))
        (wt / "app.py").write_text("VALUE = 11\n", encoding="utf-8")
        _git(wt, "commit", "-qam", "resolve")
        _git(request.root, "worktree", "remove", "--force", str(wt))
        ledger.transition_ticket(tid, TicketState.VERIFYING)
        ledger.transition_ticket(
            tid, TicketState.READY_FOR_REVIEW, branch=branch, verification_summary="ok"
        )
        return {"ready_for_review": [tid], "integrated": [], "blocked": [], "failed": []}


def test_resolve_lets_the_thread_fix_a_clash_with_the_users_files(repo: Path) -> None:
    async def scenario() -> None:
        workers = _ResolvingWorkers()
        service = ThreadService(dispatch_fn=workers)
        item = await service.start_thread(repo, title="Bump", instructions="Set 2.")
        await _settle(service, repo, item["id"])
        (repo / "app.py").write_text("VALUE = 9\n", encoding="utf-8")
        _git(repo, "add", "app.py")
        assert (await service.apply_thread(repo, item["id"]))["integration"]["status"] == "conflict"

        started = await service.resolve_thread(repo, item["id"])
        assert started["outcome"] == "resolving"
        done = await _settle(service, repo, item["id"])
        assert done["status"] == "ready"
        # The thread saw the user's version and its own, with markers.
        seen = workers.seen[0]
        assert "<<<<<<< your files" in seen and "VALUE = 9" in seen and "VALUE = 2" in seen
        # The user's files and index were not touched while it worked.
        assert (repo / "app.py").read_text(encoding="utf-8") == "VALUE = 9\n"
        assert _git(repo, "diff", "--cached", "--name-only").split() == ["app.py"]

        applied = await service.apply_thread(repo, item["id"])
        assert applied["landed"] == "applied"
        assert (repo / "app.py").read_text(encoding="utf-8") == "VALUE = 11\n"

    asyncio.run(scenario())


def test_resolve_refuses_when_nothing_clashes(repo: Path) -> None:
    async def scenario() -> None:
        service = ThreadService(dispatch_fn=_FakeWorkers(change={"new.py": "X = 1\n"}))
        item = await service.start_thread(repo, title="Add", instructions="Add new.py.")
        await _settle(service, repo, item["id"])
        with pytest.raises(ThreadError, match="Nothing clashes"):
            await service.resolve_thread(repo, item["id"])

    asyncio.run(scenario())


def test_apply_with_markers_writes_the_clash_for_the_user_to_fix(repo: Path) -> None:
    async def scenario() -> None:
        service = ThreadService(dispatch_fn=_FakeWorkers(change={"app.py": "VALUE = 2\n"}))
        item = await service.start_thread(repo, title="Bump", instructions="Set 2.")
        await _settle(service, repo, item["id"])
        (repo / "app.py").write_text("VALUE = 9\n", encoding="utf-8")
        result = await service.apply_thread(repo, item["id"], markers=True)
        assert result["landed"] == "applied"
        assert "conflict markers in app.py" in result["detail"]
        text = (repo / "app.py").read_text(encoding="utf-8")
        assert "<<<<<<< your files" in text and ">>>>>>> thread" in text

    asyncio.run(scenario())


def test_a_failed_whole_check_becomes_a_fix_thread_from_the_inbox(repo: Path) -> None:
    """Needs you → Fix in a thread starts a thread and closes the item (#564)."""
    from agent_forge.orchestration.super_agent import AttentionBudget

    async def scenario() -> None:
        service = ThreadService(dispatch_fn=_FakeWorkers())
        first = await service.start_thread(repo, title="Part one", instructions="Do part one.")
        await _settle(service, repo, first["id"])
        ledger, _ = load_super_ledger(repo)
        item = AttentionBudget().enqueue_escalation(
            ledger,
            kind="input_check",
            ticket_ids=[first["id"]],
            summary="All 1 ticket merged, but the whole check failed on the merged result",
            detail="FAILED test_total",
        )
        snap = service.snapshot(repo)
        assert [i["item_id"] for i in snap["inbox"]] == [item.item_id]

        thread = await service.fix_inbox(repo, item.item_id)
        assert thread["title"] == "Fix the failing whole check"
        ledger, _ = load_super_ledger(repo)
        assert ledger.get_ticket(thread["id"]).metadata["read_outside_text"] is True
        await _settle(service, repo, thread["id"])
        assert service.snapshot(repo)["inbox"] == []
        with pytest.raises(ThreadError):
            await service.fix_inbox(repo, item.item_id)

    asyncio.run(scenario())


def test_thread_over_the_token_budget_waits_then_starts_on_its_own(repo: Path) -> None:
    """A thread that does not fit the reserved budget queues instead of asking (petstore)."""
    from agent_forge.config import ForgeConfig

    cfg = ForgeConfig()
    cfg.super_agent.thread_max_tokens = 10_000
    cfg.super_agent.max_total_tokens = 20_000

    async def scenario() -> None:
        workers = _FakeWorkers(hold=True)
        service = ThreadService(dispatch_fn=workers, config_loader=lambda: cfg)
        first = await service.start_thread(repo, title="One", instructions="Do one.")
        second = await service.start_thread(repo, title="Two", instructions="Do two.")
        third = await service.start_thread(repo, title="Three", instructions="Do three.")
        assert third["status"] == "queued"
        assert "starts on its own" in third["detail"]
        ledger, _ = load_super_ledger(repo)
        assert not ledger.list_inbox(unresolved_only=True), "a budget wait is not a question"
        workers.gate.set()
        for item in (first, second, third):
            done = await _settle(service, repo, item["id"])
            assert done["status"] == "ready"
        assert len(workers.calls) == 3

    asyncio.run(scenario())


@pytest.mark.parametrize("read", ["list_threads", "detail"])
def test_a_run_that_ends_while_it_is_read_is_not_shown_as_stopped(
    repo: Path, monkeypatch: pytest.MonkeyPatch, read: str
) -> None:
    """The saved state and the live state are read a moment apart (#768)."""

    async def scenario() -> None:
        workers = _FakeWorkers(hold=True)
        service = ThreadService(dispatch_fn=workers)
        item = await service.start_thread(repo, title="T", instructions="Do it.")
        rt = service._rt(item["id"])
        load = service._load

        def _run_ends_after_the_read(root: Path) -> Any:
            ledger = load(root)
            monkeypatch.setattr(service, "_load", load)
            rt.task, ended = None, rt.task
            endings.append(ended)
            return ledger

        endings: list[Any] = []
        monkeypatch.setattr(service, "_load", _run_ends_after_the_read)
        seen = (
            service.detail(repo, item["id"]) if read == "detail" else service.list_threads(repo)[0]
        )
        assert seen["status"] in ("queued", "running")
        rt.task = endings[0]
        workers.gate.set()
        assert (await _settle(service, repo, item["id"]))["status"] == "ready"

    asyncio.run(scenario())


def test_check_command_saved_while_a_thread_runs_applies_to_it(repo: Path) -> None:
    """The worker run reads the check command when it checks, not when it started."""

    async def scenario() -> None:
        workers = _FakeWorkers(hold=True)
        service = ThreadService(dispatch_fn=workers)
        item = await service.start_thread(repo, title="T", instructions="Do it.")
        for _ in polling():
            if workers.calls:
                break
            await asyncio.sleep(0.01)
        command = workers.calls[0].verify_command
        assert callable(command)
        assert not command()
        service.update_settings(repo, verify_command="mvn -q test")
        assert command() == "mvn -q test"
        workers.gate.set()
        await _settle(service, repo, item["id"])

    asyncio.run(scenario())


def test_threads_waiting_for_a_person_hold_no_budget(repo: Path) -> None:
    """Failed checks waiting on the user must not keep queued threads from starting."""
    from agent_forge.config import ForgeConfig

    cfg = ForgeConfig()
    cfg.super_agent.thread_max_tokens = 10_000
    cfg.super_agent.max_total_tokens = 20_000

    async def scenario() -> None:
        workers = _FakeWorkers(outcome="blocked")
        service = ThreadService(dispatch_fn=workers, config_loader=lambda: cfg)
        for name in ("One", "Two", "Three"):
            item = await service.start_thread(repo, title=name, instructions=f"Do {name}.")
            done = await _settle(service, repo, item["id"])
            assert done["status"] == "needs_you"
        workers.outcome = "ready"
        late = await service.start_thread(repo, title="Four", instructions="Do four.")
        done = await _settle(service, repo, late["id"])
        assert done["status"] == "ready", "nothing runs, so the new thread must start"

    asyncio.run(scenario())


def _small_budget() -> Any:
    from agent_forge.config import ForgeConfig

    cfg = ForgeConfig()
    cfg.super_agent.thread_max_tokens = 10_000
    cfg.super_agent.max_total_tokens = 20_000
    return cfg


def test_cancelling_a_running_thread_starts_a_queued_one(repo: Path) -> None:
    """Stopping a thread frees its budget at once (petstore run 3)."""
    cfg = _small_budget()

    async def scenario() -> None:
        workers = _FakeWorkers(hold=True)
        service = ThreadService(dispatch_fn=workers, config_loader=lambda: cfg)
        first = await service.start_thread(repo, title="One", instructions="Do one.")
        second = await service.start_thread(repo, title="Two", instructions="Do two.")
        third = await service.start_thread(repo, title="Three", instructions="Do three.")
        assert third["status"] == "queued"
        await service.cancel_thread(repo, first["id"])
        started = next(t for t in service.list_threads(repo) if t["id"] == third["id"])
        assert started["live"], "the queued thread starts once the cancelled one frees budget"
        workers.gate.set()
        for item in (second, third):
            assert (await _settle(service, repo, item["id"]))["status"] == "ready"

    asyncio.run(scenario())


def test_threads_another_studio_runs_hold_no_budget_here(repo: Path) -> None:
    """A thread left over from before a restart must not queue new ones (petstore run 3)."""
    cfg = _small_budget()

    async def scenario() -> None:
        workers = _FakeWorkers(hold=True)
        before = ThreadService(dispatch_fn=workers, config_loader=lambda: cfg)
        old = [
            await before.start_thread(repo, title=name, instructions=f"Do {name}.")
            for name in ("One", "Two")
        ]
        restarted = ThreadService(dispatch_fn=workers, config_loader=lambda: cfg)
        new = await restarted.start_thread(repo, title="Three", instructions="Do three.")
        assert new["live"], "threads this Studio does not run must not hold its budget"
        workers.gate.set()
        assert (await _settle(restarted, repo, new["id"]))["status"] == "ready"
        for item in old:
            await _settle(before, repo, item["id"])

    asyncio.run(scenario())


async def test_a_cancelled_wait_ends_even_when_a_thread_changes_at_that_moment(repo: Path) -> None:
    """Python 3.11's ``wait_for`` swallowed such a cancellation, and the wait went on."""
    workers = _FakeWorkers(hold=True)
    service = ThreadService(dispatch_fn=workers)
    item = await service.start_thread(repo, title="T", instructions="Do it.")
    waiting = asyncio.create_task(service.wait(repo, ticket_ids=[item["id"]], timeout_seconds=60))
    try:
        async with asyncio.timeout(10):
            while not service._changed._waiters:  # the wait is parked on the event
                await asyncio.sleep(0.01)
        service._changed.set()
        waiting.cancel()
        done, _ = await asyncio.wait([waiting], timeout=3)
        assert done
        assert waiting.cancelled()
    finally:
        waiting.cancel()
        workers.gate.set()
        await service.aclose()


def test_a_thread_started_again_keeps_its_check_mode(repo: Path) -> None:
    from agent_forge.orchestration.super_agent_guards import CHECK_MODE_KEY, TEST_FIRST

    async def scenario() -> None:
        service = ThreadService(dispatch_fn=_FakeWorkers(outcome="failed"))
        mode = {CHECK_MODE_KEY: TEST_FIRST}
        item = await service.start_thread(repo, title="Fix", instructions="Fix it.", metadata=mode)
        plain = await service.start_thread(repo, title="Other", instructions="Do it.")
        for started in (item, plain):
            assert (await _settle(service, repo, started["id"]))["status"] == "failed"

        followed = await service.message_thread(repo, item["id"], "Try the other approach.")
        await _settle(service, repo, followed["id"])
        retried = await service.retry_thread(repo, item["id"])
        ordinary = await service.retry_thread(repo, plain["id"])

        assert _ticket(repo, followed["id"]).metadata[CHECK_MODE_KEY] == TEST_FIRST
        assert _ticket(repo, retried["id"]).metadata[CHECK_MODE_KEY] == TEST_FIRST
        assert CHECK_MODE_KEY not in _ticket(repo, ordinary["id"]).metadata

    asyncio.run(scenario())


def test_only_the_user_continues_a_thread_stopped_for_refused_actions(repo: Path) -> None:
    async def scenario() -> None:
        workers = _FakeWorkers(outcome="failed")
        workers.fail_with = {"metadata_update": {"stopped_on_refusals": True}}
        service = ThreadService(dispatch_fn=workers)
        item = await service.start_thread(repo, title="Add ORM", instructions="Add an ORM.")
        await _settle(service, repo, item["id"])

        with pytest.raises(ThreadError, match="Only the user"):
            await service.message_thread(repo, item["id"], "Go on.", by_user=False)

        workers.outcome = "ready"
        again = await service.message_thread(repo, item["id"], "Go on.")
        assert again["outcome"] == "new_thread"
        await _settle(service, repo, again["id"])

    asyncio.run(scenario())


def test_a_queued_message_is_not_delivered_after_a_refusal_stop(repo: Path) -> None:
    async def scenario() -> None:
        workers = _FakeWorkers(outcome="failed", hold=True)
        workers.fail_with = {"metadata_update": {"stopped_on_refusals": True}}
        service = ThreadService(dispatch_fn=workers)
        item = await service.start_thread(repo, title="Add ORM", instructions="Add an ORM.")
        for _ in range(200):
            if workers.calls:
                break
            await asyncio.sleep(0.01)
        queued = await service.message_thread(repo, item["id"], "Go on.", by_user=False)
        assert queued["outcome"] == "queued"

        workers.gate.set()
        await _settle(service, repo, item["id"])

        detail = service.detail(repo, item["id"])
        assert detail["pending_notes"] == []
        notes = [s["text"] for s in detail["activity"] if "Not sent" in s["text"]]
        assert notes and notes[0].endswith("Go on.")
        assert len(service.list_threads(repo)) == 1
        assert len(workers.calls) == 1

    asyncio.run(scenario())
