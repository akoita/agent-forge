"""``GET /activity`` counts turns and threads for a host that wants to restart Studio."""

from __future__ import annotations

import asyncio
import json
from typing import TYPE_CHECKING, Any

from fastapi.testclient import TestClient

from agent_forge.acp import ACPServer
from agent_forge.acp.ws_transport import create_acp_ws_app
from agent_forge.agent.models import AgentConfig, AgentRun, RunState
from agent_forge.agent.session import SessionStore
from agent_forge.super_agent.super_thread_state import _ThreadRuntime

if TYPE_CHECKING:
    from pathlib import Path

_TOKEN = "test-activity-token"  # noqa: S105 - test fixture token
_HEADERS = {"Authorization": f"Bearer {_TOKEN}"}


def _app(tmp_path: Path, executor: Any = None) -> Any:
    repo = tmp_path / "repo"
    repo.mkdir()
    store = SessionStore(base_dir=tmp_path / "sessions")
    return create_acp_ws_app(
        workspace_root=repo,
        server_factory=lambda: ACPServer(session_store=store, run_executor=executor),
        bearer_token=_TOKEN,
    )


def _running(client: TestClient) -> int:
    return int(client.get("/activity", headers=_HEADERS).json()["running"])


def test_activity_needs_credentials(tmp_path: Path) -> None:
    with TestClient(_app(tmp_path)) as client:
        assert client.get("/activity").status_code == 401
        assert _running(client) == 0


def test_activity_counts_a_turn_until_it_ends(tmp_path: Path) -> None:
    release = asyncio.Event()

    async def _executor(*_args: Any, **_kwargs: Any) -> AgentRun:
        await release.wait()
        return AgentRun(
            task="t", repo_path=str(tmp_path), config=AgentConfig(), state=RunState.COMPLETED
        )

    def _ask(ws: Any, req_id: int, method: str, params: dict[str, Any]) -> None:
        ws.send_text(
            json.dumps({"jsonrpc": "2.0", "id": req_id, "method": method, "params": params})
        )

    def _answer(ws: Any, req_id: int) -> dict[str, Any]:
        while True:
            frame = json.loads(ws.receive_text())
            if frame.get("id") == req_id:
                return dict(frame["result"])

    with (
        TestClient(_app(tmp_path, _executor)) as client,
        client.websocket_connect(
            "/ws/acp", headers={**_HEADERS, "Origin": "http://127.0.0.1:5173"}
        ) as ws,
    ):
        _ask(ws, 1, "initialize", {})
        _answer(ws, 1)
        _ask(ws, 2, "session/new", {"cwd": str(tmp_path / "repo")})
        session = _answer(ws, 2)["sessionId"]
        assert _running(client) == 0
        _ask(
            ws,
            3,
            "session/prompt",
            {"sessionId": session, "prompt": [{"type": "text", "text": "go"}]},
        )
        # The server has read the prompt once it answers the request behind it.
        _ask(ws, 4, "session/list", {})
        _answer(ws, 4)
        assert _running(client) == 1

        assert client.portal is not None
        client.portal.call(release.set)
        _answer(ws, 3)
        assert _running(client) == 0


def test_activity_counts_live_threads(tmp_path: Path) -> None:
    app = _app(tmp_path)
    app.state.thread_service._runtime.update(
        {"a": _ThreadRuntime(merging=True), "b": _ThreadRuntime()}
    )
    with TestClient(app) as client:
        assert _running(client) == 1
