"""Tests for running, cancelling, and question-routing Super-Agent tickets from Studio."""

from __future__ import annotations

import asyncio
import os
import subprocess
import threading
import time
from typing import TYPE_CHECKING, Any

import pytest
from fastapi.testclient import TestClient

from agent_forge.acp.server import ACPServer
from agent_forge.acp.ws_transport import create_acp_ws_app
from agent_forge.orchestration.super_agent import looks_like_question
from agent_forge.super_agent.super_dispatch import (
    DispatchRequest,
    DispatchResult,
    SuperDispatchRunner,
)

if TYPE_CHECKING:
    from collections.abc import Iterator
    from pathlib import Path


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


class _FakeDispatch:
    """Dispatch function that blocks until released, then reports a fixed result."""

    def __init__(self, *, error: str = "") -> None:
        self.calls: list[DispatchRequest] = []
        self.release = threading.Event()
        self.error = error

    async def __call__(self, request: DispatchRequest) -> DispatchResult:
        self.calls.append(request)
        while not self.release.is_set():
            await asyncio.sleep(0.01)
        if self.error:
            raise RuntimeError(self.error)
        return {"ready_for_review": [], "integrated": [], "blocked": [], "failed": []}


@pytest.fixture
def repo(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Path:
    monkeypatch.setattr(
        "agent_forge.orchestration.super_agent_store.USER_CONFIG_DIR",
        tmp_path / "user-cfg",
    )
    return _init_repo(tmp_path / "repo")


@pytest.fixture
def fake_dispatch() -> _FakeDispatch:
    return _FakeDispatch()


@pytest.fixture
def client_and_csrf(repo: Path, fake_dispatch: _FakeDispatch) -> Iterator[tuple[TestClient, str]]:
    app = create_acp_ws_app(
        workspace_root=repo,
        server_factory=ACPServer,
        bearer_token="secret-token",  # noqa: S106
        super_dispatch_fn=fake_dispatch,
    )
    with TestClient(app) as client:
        auth = client.post("/auth/session", headers={"Authorization": "Bearer secret-token"})
        yield client, auth.json()["csrfToken"]
        fake_dispatch.release.set()


def _route(client: TestClient, csrf: str, text: str, **extra: Any) -> dict[str, Any]:
    resp = client.post(
        "/workspace/super/route",
        headers={"X-CSRF-Token": csrf},
        json={"raw_text": text, "admission_mode": "auto", **extra},
    )
    assert resp.status_code == 200, resp.text
    return resp.json()


def _wait_until_idle(client: TestClient) -> dict[str, Any]:
    deadline = time.monotonic() + 5
    while time.monotonic() < deadline:
        state = client.get("/workspace/super/state").json()
        if not state["dispatch"]["running"]:
            return state
        time.sleep(0.02)
    raise AssertionError("dispatch did not finish")


@pytest.mark.parametrize(
    ("text", "expected"),
    [
        ("what insight?", True),
        ("insight?", True),
        ("How does auth work", True),
        ("Can this fail?", True),
        ("Can you add tests for app.py?", False),
        ("Fix the bug in app.py?", False),
        ("Add a health endpoint", False),
        ("1. What is X\n2. Add Y", False),
    ],
)
def test_looks_like_question(text: str, expected: bool) -> None:
    assert looks_like_question(text) is expected


def test_question_is_not_turned_into_a_ticket(client_and_csrf: tuple[TestClient, str]) -> None:
    client, csrf = client_and_csrf

    held = _route(client, csrf, "what insight?")
    assert held["routed"] is False
    assert held["suggestion"] == "agent"
    assert held["tickets"] == []

    forced = _route(client, csrf, "what insight?", allow_question=True)
    assert forced["routed"] is True
    assert forced["summary"]["admitted"] == 1


def test_dispatch_runs_admitted_tickets_in_background(
    client_and_csrf: tuple[TestClient, str], fake_dispatch: _FakeDispatch, repo: Path
) -> None:
    client, csrf = client_and_csrf
    _route(client, csrf, "Add a health endpoint to app.py")

    assert client.post("/workspace/super/dispatch", json={}).status_code == 403
    resp = client.post(
        "/workspace/super/dispatch",
        headers={"X-CSRF-Token": csrf},
        json={
            "provider": "anthropic",
            "model": "claude-haiku-5-5",
            "verify_command": "pytest -q",
        },
    )
    assert resp.status_code == 200, resp.text
    assert resp.json()["dispatch"]["running"] is True
    assert resp.json()["dispatch"]["verify_command"] == "pytest -q"
    assert fake_dispatch.calls == [
        DispatchRequest(
            root=repo.resolve(),
            provider="anthropic",
            model="claude-haiku-5-5",
            verify_command="pytest -q",
        )
    ]

    again = client.post("/workspace/super/dispatch", headers={"X-CSRF-Token": csrf}, json={})
    assert again.status_code == 409
    busy = client.post(
        "/workspace/super/route",
        headers={"X-CSRF-Token": csrf},
        json={"raw_text": "Add docs"},
    )
    assert busy.status_code == 409

    fake_dispatch.release.set()
    state = _wait_until_idle(client)
    assert state["dispatch"]["error"] == ""
    assert state["dispatch"]["finished_at"] is not None


def test_dispatch_reports_worker_errors(
    client_and_csrf: tuple[TestClient, str], fake_dispatch: _FakeDispatch
) -> None:
    client, csrf = client_and_csrf
    fake_dispatch.error = "Missing API key environment variable 'X' for 'anthropic'"
    _route(client, csrf, "Add a health endpoint to app.py")

    resp = client.post("/workspace/super/dispatch", headers={"X-CSRF-Token": csrf}, json={})
    assert resp.status_code == 200
    fake_dispatch.release.set()
    state = _wait_until_idle(client)
    assert "Missing API key" in state["dispatch"]["error"]


def test_dispatch_without_admitted_tickets_is_rejected(
    client_and_csrf: tuple[TestClient, str],
) -> None:
    client, csrf = client_and_csrf
    resp = client.post("/workspace/super/dispatch", headers={"X-CSRF-Token": csrf}, json={})
    assert resp.status_code == 409
    assert "No tickets are ready to run" in resp.json()["detail"]


def test_state_lists_runnable_tickets_and_dependencies_wait(
    client_and_csrf: tuple[TestClient, str],
) -> None:
    client, csrf = client_and_csrf
    routed = _route(
        client,
        csrf,
        "1. Add a subtract function to app.py\n2. Add a test for it after step 1",
    )
    first, second = routed["admitted_ids"]
    state = client.get("/workspace/super/state").json()
    assert state["runnable_ids"] == [first]
    assert second not in state["runnable_ids"]


def test_cancel_ticket(client_and_csrf: tuple[TestClient, str]) -> None:
    client, csrf = client_and_csrf
    routed = _route(client, csrf, "Add a health endpoint to app.py")
    ticket_id = routed["admitted_ids"][0]

    url = f"/workspace/super/ticket/{ticket_id}/cancel"
    assert client.post(url).status_code == 403
    resp = client.post(url, headers={"X-CSRF-Token": csrf})
    assert resp.status_code == 200
    assert resp.json()["summary"]["admitted"] == 0
    assert resp.json()["summary"]["cancelled"] == 1

    assert client.post(url, headers={"X-CSRF-Token": csrf}).status_code == 409
    missing = client.post("/workspace/super/ticket/tkt-nope/cancel", headers={"X-CSRF-Token": csrf})
    assert missing.status_code == 404


def test_cancelling_a_blocked_ticket_closes_its_inbox_item(
    client_and_csrf: tuple[TestClient, str],
) -> None:
    client, csrf = client_and_csrf
    routed = _route(client, csrf, "1. Push the release with git push --force")
    assert routed["summary"]["unresolved_inbox"] == 1
    ticket_id = routed["blocked_ids"][0]

    resp = client.post(
        f"/workspace/super/ticket/{ticket_id}/cancel", headers={"X-CSRF-Token": csrf}
    )
    assert resp.status_code == 200
    assert resp.json()["summary"]["unresolved_inbox"] == 0


def test_close_settled_inbox_items_resolves_stale_review_bundles(tmp_path: Path) -> None:
    from agent_forge.orchestration.super_agent import (
        AttentionBudget,
        ProjectInput,
        Ticket,
        TicketLedger,
        TicketState,
    )
    from agent_forge.orchestration.super_agent_store import close_settled_inbox_items

    ledger = TicketLedger(tmp_path / "ledger")
    p_in = ledger.record_input(ProjectInput(source="studio", raw_text="x", repo_path="."))
    for tid, state in (
        ("tkt-done", TicketState.INTEGRATED),
        ("tkt-ready", TicketState.READY_FOR_REVIEW),
    ):
        ledger.add_ticket(
            Ticket(ticket_id=tid, parent_input_id=p_in.input_id, title=tid, goal=tid, state=state)
        )
    budget = AttentionBudget()
    stale = budget.enqueue_escalation(
        ledger, kind="review_bundle", ticket_ids=["tkt-done"], summary="done"
    )
    live = budget.enqueue_escalation(
        ledger, kind="review_bundle", ticket_ids=["tkt-ready"], summary="ready"
    )

    assert close_settled_inbox_items(ledger) == [stale.item_id]
    unresolved = [item.item_id for item in ledger.list_inbox(unresolved_only=True)]
    assert unresolved == [live.item_id]


def test_concurrent_ledger_instances_write_snapshots_safely(tmp_path: Path) -> None:
    from agent_forge.orchestration.super_agent import ProjectInput, TicketLedger

    ledger_dir = tmp_path / "ledger"
    ledgers = [TicketLedger(ledger_dir) for _ in range(4)]
    errors: list[BaseException] = []

    def _write(ledger: TicketLedger) -> None:
        try:
            for idx in range(25):
                ledger.record_input(
                    ProjectInput(source="studio", raw_text=f"goal {idx}", repo_path=str(tmp_path))
                )
        except BaseException as exc:  # noqa: BLE001 — collected for the assertion
            errors.append(exc)

    threads = [threading.Thread(target=_write, args=(ledger,)) for ledger in ledgers]
    for thread in threads:
        thread.start()
    for thread in threads:
        thread.join()
    assert errors == []
    assert not list(ledger_dir.glob("*.tmp"))


def test_runner_snapshot_is_scoped_to_workspace(tmp_path: Path) -> None:
    fake = _FakeDispatch()
    fake.release.set()
    runner = SuperDispatchRunner(fake)

    async def _run() -> None:
        runner.start(tmp_path, provider=None, model=None)
        while runner.running:
            await asyncio.sleep(0.01)

    asyncio.run(_run())
    assert runner.snapshot(tmp_path)["finished_at"] is not None
    assert runner.snapshot(tmp_path / "other") == {"running": False}
