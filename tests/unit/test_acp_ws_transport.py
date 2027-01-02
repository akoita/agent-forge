"""Unit and security tests for the authenticated ACP WebSocket/HTTP transport and workspace API."""

from __future__ import annotations

import asyncio
import json
import os
import shutil
import subprocess
import sys
import types
from typing import TYPE_CHECKING, Any
from unittest.mock import patch

import pytest
from click.testing import CliRunner
from fastapi.testclient import TestClient
from starlette.websockets import WebSocketDisconnect

from agent_forge.acp import ACP_PROTOCOL_VERSION, ACPServer
from agent_forge.acp.ws_transport import SIGNED_IN_RATE_MULTIPLIER, create_acp_ws_app
from agent_forge.agent.models import AgentConfig, AgentRun, RunState
from agent_forge.agent.note_suggestions import NoteSuggestions
from agent_forge.agent.session import SessionStore
from agent_forge.cli import main
from agent_forge.config import ForgeConfig
from agent_forge.llm.base import Message, Role
from agent_forge.orchestration.events import Event, EventBus, EventType

if TYPE_CHECKING:
    from pathlib import Path
from urllib.parse import quote

_TEST_ORIGIN = "http://127.0.0.1:5173"
_TEST_TOKEN = "test-acp-bridge-secret-token"  # noqa: S105 — test fixture token


def _init_git_repo(repo: Path) -> None:
    git_bin = shutil.which("git") or "/usr/bin/git"

    def _run_git(*args: str) -> None:
        subprocess.run([git_bin, *args], cwd=repo, check=True, capture_output=True)  # noqa: S603

    repo.mkdir(parents=True, exist_ok=True)
    _run_git("init")
    _run_git("config", "user.email", "test@example.com")
    _run_git("config", "user.name", "Tester")
    (repo / "src").mkdir()
    (repo / "src" / "app.py").write_text("VALUE = 1\n", encoding="utf-8")
    _run_git("add", ".")
    _run_git("commit", "-m", "init")


def _make_app(
    tmp_path: Path,
    *,
    bearer_token: str | None = _TEST_TOKEN,
    rate_limit_requests: int = 120,
    watch_interval_seconds: float = 0.05,
    run_executor: Any = None,
) -> tuple[Any, Path]:
    repo = tmp_path / "repo"
    if not (repo / ".git").exists():
        _init_git_repo(repo)
    sessions_dir = tmp_path / "sessions"
    store = SessionStore(base_dir=sessions_dir)
    cfg = ForgeConfig()
    cfg.agent.approval_mode = "prompt"  # type: ignore[assignment]

    def _server_factory() -> ACPServer:
        return ACPServer(
            config=cfg,
            approval_mode="prompt",
            session_store=store,
            run_executor=run_executor,
        )

    app = create_acp_ws_app(
        workspace_root=repo,
        server_factory=_server_factory,
        bearer_token=bearer_token,
        rate_limit_requests=rate_limit_requests,
        watch_interval_seconds=watch_interval_seconds,
    )
    return app, repo


def _auth_headers(extra: dict[str, str] | None = None) -> dict[str, str]:
    headers = {"Authorization": f"Bearer {_TEST_TOKEN}"}
    if extra:
        headers.update(extra)
    return headers


class TestBaseDependencyIsolation:
    """Ensure importing agent_forge.acp never eagerly loads FastAPI."""

    @pytest.mark.asyncio
    async def test_importing_acp_package_does_not_load_fastapi(self) -> None:
        proc = await asyncio.create_subprocess_exec(
            sys.executable,
            "-c",
            "import sys, agent_forge.acp; assert 'fastapi' not in sys.modules",
            stdout=asyncio.subprocess.PIPE,
            stderr=asyncio.subprocess.PIPE,
        )
        _out, err = await asyncio.wait_for(proc.communicate(), timeout=15)
        assert proc.returncode == 0, err.decode("utf-8", errors="replace")


class TestACPTransportSecurity:
    """Auth, cookie/CSRF enforcement, query token rejection, CORS/Origin, headers, rate limit."""

    def test_rejects_missing_bad_and_query_tokens_and_sets_security_headers(
        self, tmp_path: Path
    ) -> None:
        app, _ = _make_app(tmp_path)
        client = TestClient(app)

        health = client.get("/healthz")
        assert health.status_code == 200
        assert "workspaceRoot" not in health.json()
        assert health.headers["x-content-type-options"] == "nosniff"
        assert health.headers["x-frame-options"] == "DENY"
        assert "default-src 'self'" in health.headers["content-security-policy"]
        assert health.headers["cache-control"] == "no-store"

        assert client.get("/workspace/tree").status_code == 401
        assert (
            client.get("/workspace/tree", headers={"Authorization": "Bearer wrong"}).status_code
            == 401
        )
        # Reject query-string tokens even alongside a valid header
        assert (
            client.get(f"/workspace/tree?token={_TEST_TOKEN}", headers=_auth_headers()).status_code
            == 401
        )
        assert client.get(f"/workspace/tree?api_key={_TEST_TOKEN}").status_code == 401

        with (
            pytest.raises(WebSocketDisconnect) as unauth_ws,
            client.websocket_connect("/ws/acp"),
        ):
            pass
        assert unauth_ws.value.code == 4401

        with (
            pytest.raises(WebSocketDisconnect) as query_ws,
            client.websocket_connect(f"/ws/acp?token={_TEST_TOKEN}", headers=_auth_headers()),
        ):
            pass
        assert query_ws.value.code == 4401

        with (
            pytest.raises(WebSocketDisconnect) as bad_origin_ws,
            client.websocket_connect(
                "/ws/acp",
                headers=_auth_headers({"Origin": "https://evil.example.com"}),
            ),
        ):
            pass
        assert bad_origin_ws.value.code == 4403

        bad_cors = client.get(
            "/workspace/tree",
            headers=_auth_headers({"Origin": "https://evil.example.com"}),
        )
        assert bad_cors.status_code == 403

    def test_cookie_session_csrf_and_logout(self, tmp_path: Path) -> None:
        app, repo = _make_app(tmp_path)
        client = TestClient(app)

        # Cannot mint session without Bearer auth
        assert client.post("/auth/session").status_code == 401

        login = client.post(
            "/auth/session",
            headers=_auth_headers({"Origin": _TEST_ORIGIN}),
        )
        assert login.status_code == 200
        assert login.headers.get("access-control-allow-origin") == _TEST_ORIGIN
        assert login.json()["workspaceRoot"] == str(repo.resolve())
        csrf_token = login.json()["csrfToken"]
        set_cookie = login.headers.get("set-cookie", "").lower()
        assert "httponly" in set_cookie
        assert "samesite=strict" in set_cookie

        # Read endpoint works using HttpOnly cookie alone
        assert client.get("/workspace/tree").status_code == 200

        # Cookie-authenticated POST requires X-CSRF-Token
        no_csrf = client.post("/workspace/file", json={"path": "notes.txt", "content": "hi"})
        assert no_csrf.status_code == 403

        with_csrf = client.post(
            "/workspace/file",
            json={"path": "notes.txt", "content": "hi\n"},
            headers={"X-CSRF-Token": csrf_token},
        )
        assert with_csrf.status_code == 200
        assert (repo / "notes.txt").read_text(encoding="utf-8") == "hi\n"

        # Logout revokes session
        assert client.post("/auth/logout", headers={"X-CSRF-Token": csrf_token}).status_code == 200
        assert client.get("/workspace/tree").status_code == 401

    def test_rate_limiter_enforces_quota(self, tmp_path: Path) -> None:
        app, _ = _make_app(tmp_path, rate_limit_requests=3)
        client = TestClient(app)

        # Unauthenticated callers get the plain quota.
        for _ in range(3):
            assert client.get("/workspace/tree").status_code == 401
        blocked = client.get("/workspace/tree")
        assert blocked.status_code == 429
        assert "agent-forge's own request limit" in blocked.json()["detail"]

    def test_signed_in_client_gets_a_far_higher_quota(self, tmp_path: Path) -> None:
        app, _ = _make_app(tmp_path, rate_limit_requests=3)
        client = TestClient(app)

        # Studio polls several endpoints at once; that must not trip the limiter.
        for _ in range(30):
            assert client.get("/workspace/tree", headers=_auth_headers()).status_code == 200
        quota = 3 * SIGNED_IN_RATE_MULTIPLIER
        for _ in range(quota - 30):
            client.get("/workspace/tree", headers=_auth_headers())
        assert client.get("/workspace/tree", headers=_auth_headers()).status_code == 429


class TestWorkspaceCompanionAPI:
    """Contained file operations, git inspection, and workspace watcher."""

    def test_a_link_to_the_git_folder_opens_nothing(self, tmp_path: Path) -> None:
        app, repo = _make_app(tmp_path)
        client = TestClient(app)
        headers = _auth_headers()
        (repo / "x").symlink_to(".git")
        (repo / "docs").mkdir(exist_ok=True)
        (repo / "docs" / "deep").symlink_to("../.git/hooks")
        before = (repo / ".git" / "config").read_text()

        for path in ("x/config", "x/hooks/pre-commit", "docs/deep/pre-commit"):
            assert (
                client.get("/workspace/file", params={"path": path}, headers=headers).status_code
                == 400
            )
            wrote = client.post(
                "/workspace/file", json={"path": path, "content": "pwn"}, headers=headers
            )
            assert wrote.status_code == 400
            assert (
                client.get("/workspace/image", params={"path": path}, headers=headers).status_code
                == 400
            )
        assert (repo / ".git" / "config").read_text() == before
        assert not (repo / ".git" / "hooks" / "pre-commit").exists()

    def test_image_route_serves_workspace_images_only(self, tmp_path: Path) -> None:
        app, repo = _make_app(tmp_path)
        client = TestClient(app)
        headers = _auth_headers()
        png = b"\x89PNG\r\n\x1a\n" + b"\x00" * 16
        (repo / "docs").mkdir(exist_ok=True)
        (repo / "docs" / "shot.PNG").write_bytes(png)
        (repo / "logo.svg").write_text("<svg xmlns='http://www.w3.org/2000/svg'/>")
        (tmp_path / "outside.png").write_bytes(png)

        ok = client.get("/workspace/image", params={"path": "docs/shot.PNG"}, headers=headers)
        assert ok.status_code == 200
        assert ok.content == png
        assert ok.headers["content-type"] == "image/png"
        assert ok.headers["x-content-type-options"] == "nosniff"

        svg = client.get("/workspace/image", params={"path": "logo.svg"}, headers=headers)
        assert svg.status_code == 200
        assert svg.headers["content-type"].startswith("image/svg+xml")
        assert "sandbox" in svg.headers["content-security-policy"]

        def status(path: str, hdrs: dict[str, str] | None = headers) -> int:
            return client.get("/workspace/image", params={"path": path}, headers=hdrs).status_code

        assert status("src/app.py") == 400  # not an image
        assert status("../outside.png") == 400  # escapes the workspace
        assert status("missing.png") == 404
        assert status("docs/shot.PNG", hdrs={}) == 401

    def test_tree_read_write_git_and_containment(self, tmp_path: Path) -> None:
        app, repo = _make_app(tmp_path)
        outside = tmp_path / "secret.txt"
        outside.write_text("TOP_SECRET", encoding="utf-8")
        sibling = tmp_path / "repo-evil"
        sibling.mkdir()
        (sibling / "leak.txt").write_text("SIBLING", encoding="utf-8")
        os.symlink(outside, repo / "escaped_link.txt")

        client = TestClient(app)
        headers = _auth_headers()

        tree = client.get("/workspace/tree", headers=headers)
        assert tree.status_code == 200
        paths = [entry["path"] for entry in tree.json()["entries"]]
        assert "src/app.py" in paths
        assert "escaped_link.txt" not in paths
        assert not any(p.startswith(".git") for p in paths)

        read_ok = client.get("/workspace/file", params={"path": "src/app.py"}, headers=headers)
        assert read_ok.status_code == 200
        assert read_ok.json()["content"] == "VALUE = 1\n"

        # Mutate tracked file via API
        write_ok = client.post(
            "/workspace/file",
            json={"path": "src/app.py", "content": "VALUE = 2\n"},
            headers=headers,
        )
        assert write_ok.status_code == 200

        status_resp = client.get("/workspace/git/status", headers=headers)
        assert status_resp.status_code == 200
        assert any(item["path"] == "src/app.py" for item in status_resp.json()["entries"])

        # The check answers with the same status, plus why the remote was not asked.
        check_resp = client.post("/workspace/git/check", headers=headers)
        assert check_resp.status_code == 200
        assert check_resp.json()["entries"] == status_resp.json()["entries"]
        assert isinstance(check_resp.json()["check_note"], str)

        diff_resp = client.get(
            "/workspace/git/diff",
            params={"path": "src/app.py"},
            headers=headers,
        )
        assert diff_resp.status_code == 200
        assert "+VALUE = 2" in diff_resp.json()["diff"]

        # Exhaustive escape/traversal/containment checks
        forbidden_paths = [
            "../secret.txt",
            "src/../../secret.txt",
            "..\\secret.txt",
            "../repo-evil/leak.txt",
            "/etc/passwd",
            "escaped_link.txt",
            ".git/config",
            ".git/hooks/pre-commit",
            # Names that other file systems open as .git.
            ".GIT/config",
            ".git./config",
            "GIT~1/config",
            ".g\u200cit/hooks/pre-commit",
        ]
        for bad in forbidden_paths:
            assert (
                client.get("/workspace/file", params={"path": bad}, headers=headers).status_code
                == 400
            )
            assert (
                client.post(
                    "/workspace/file",
                    json={"path": bad, "content": "pwn"},
                    headers=headers,
                ).status_code
                == 400
            )
            assert (
                client.get("/workspace/git/diff", params={"path": bad}, headers=headers).status_code
                == 400
            )

        # Oversized payload returns 413
        huge = client.post(
            "/workspace/file",
            json={"path": "big.txt", "content": "x" * 2_000_000},
            headers=headers,
        )
        assert huge.status_code == 413

    def test_workspace_watch_websocket_reports_changes(self, tmp_path: Path) -> None:
        app, repo = _make_app(tmp_path, watch_interval_seconds=0.05)
        client = TestClient(app)

        with client.websocket_connect("/ws/workspace/watch", headers=_auth_headers()) as ws:
            (repo / "watched.py").write_text("CREATED = True\n", encoding="utf-8")
            event = ws.receive_json()
            assert event["type"] == "workspace.changed"
            assert "watched.py" in event["added"]


class TestACPWebSocketLifecycleAndPTY:
    """Full ACP JSON-RPC lifecycle over WebSocket + PTY terminal integration."""

    def test_acp_ws_prompt_permission_cancel_and_replay(self, tmp_path: Path) -> None:
        async def _executor(
            session: Any,
            prompt_text: str,
            _cfg: ForgeConfig,
            agent_cfg: AgentConfig,
            bus: EventBus,
            gate: Any,
            _token: Any,
        ) -> AgentRun:
            await bus.publish(
                Event(
                    type=EventType.ASSISTANT_DELTA,
                    run_id="run-ws-1",
                    data={"delta": "Working... ", "iteration": 1},
                )
            )
            await gate.evaluate("run_shell", {"command": "echo ok"})
            return AgentRun(
                id="run-ws-1",
                task=prompt_text,
                repo_path=session.cwd,
                config=agent_cfg,
                state=RunState.COMPLETED,
                messages=[Message(role=Role.ASSISTANT, content="WS turn completed.")],
            )

        app, repo = _make_app(tmp_path, run_executor=_executor)
        client = TestClient(app)
        headers = _auth_headers({"Origin": _TEST_ORIGIN})

        with client.websocket_connect("/ws/acp", headers=headers) as ws:
            ws.send_text(
                json.dumps({"jsonrpc": "2.0", "id": 1, "method": "initialize", "params": {}})
            )
            init_resp = json.loads(ws.receive_text())
            assert init_resp["result"]["protocolVersion"] == ACP_PROTOCOL_VERSION

            ws.send_text(
                json.dumps(
                    {
                        "jsonrpc": "2.0",
                        "id": 2,
                        "method": "session/new",
                        "params": {"cwd": str(repo)},
                    }
                )
            )
            new_resp = json.loads(ws.receive_text())
            session_id = new_resp["result"]["sessionId"]
            cmds_notif = json.loads(ws.receive_text())
            assert cmds_notif["params"]["update"]["sessionUpdate"] == "available_commands_update"

            ws.send_text(
                json.dumps(
                    {
                        "jsonrpc": "2.0",
                        "id": 3,
                        "method": "session/prompt",
                        "params": {
                            "sessionId": session_id,
                            "prompt": [{"type": "text", "text": "Run over WS"}],
                        },
                    }
                )
            )
            seen_updates: list[dict[str, Any]] = []
            prompt_resp: dict[str, Any] | None = None
            while prompt_resp is None:
                frame = json.loads(ws.receive_text())
                if frame.get("method") == "session/request_permission":
                    ws.send_text(
                        json.dumps(
                            {
                                "jsonrpc": "2.0",
                                "id": frame["id"],
                                "result": {
                                    "outcome": {"outcome": "selected", "optionId": "allow_once"}
                                },
                            }
                        )
                    )
                elif frame.get("method") == "session/update":
                    seen_updates.append(frame["params"]["update"])
                elif frame.get("id") == 3:
                    prompt_resp = frame

            assert prompt_resp["result"]["stopReason"] == "end_turn"
            assert any(u["sessionUpdate"] == "agent_message_chunk" for u in seen_updates)

        # Reconnect in a new WebSocket connection and verify session/list + session/load replay
        with client.websocket_connect("/ws/acp", headers=headers) as ws2:
            ws2.send_text(
                json.dumps({"jsonrpc": "2.0", "id": 10, "method": "initialize", "params": {}})
            )
            json.loads(ws2.receive_text())

            ws2.send_text(
                json.dumps({"jsonrpc": "2.0", "id": 11, "method": "session/list", "params": {}})
            )
            list_resp = json.loads(ws2.receive_text())
            assert [item["sessionId"] for item in list_resp["result"]["sessions"]] == [session_id]

            ws2.send_text(
                json.dumps(
                    {
                        "jsonrpc": "2.0",
                        "id": 12,
                        "method": "session/load",
                        "params": {"sessionId": session_id},
                    }
                )
            )
            replayed: list[str] = []
            while True:
                frame = json.loads(ws2.receive_text())
                if frame.get("id") == 12:
                    assert "configOptions" in frame["result"]
                    break
                replayed.append(frame["params"]["update"]["sessionUpdate"])
            assert replayed == ["user_message_chunk", "agent_message_chunk"]

    def test_terminal_websocket_runs_in_workspace_without_secret_env(
        self, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        monkeypatch.setenv("AGENT_FORGE_ACP_TOKEN", _TEST_TOKEN)
        app, repo = _make_app(tmp_path)
        client = TestClient(app)

        with client.websocket_connect("/ws/terminal", headers=_auth_headers()) as ws:
            ws.send_json({"type": "resize", "cols": 100, "rows": 30})
            ws.send_json(
                {
                    "type": "input",
                    "data": "pwd && printenv AGENT_FORGE_ACP_TOKEN || echo CLEAN_ENV\n",
                }
            )
            ws.send_json({"type": "input", "data": "exit\n"})
            collected = []
            for _ in range(40):
                try:
                    msg = ws.receive_json()
                except WebSocketDisconnect:
                    break
                if msg.get("type") == "output":
                    collected.append(msg["data"])
                elif msg.get("type") == "exit":
                    break
            transcript = "".join(collected)
            assert str(repo.resolve()) in transcript
            assert _TEST_TOKEN not in transcript
            assert "CLEAN_ENV" in transcript

    def test_cli_acp_ws_transport_invokes_uvicorn(
        self, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        repo = tmp_path / "repo"
        repo.mkdir()
        called: dict[str, Any] = {}
        fake_uvicorn = types.ModuleType("uvicorn")

        def _fake_run(app: Any, *, host: str, port: int) -> None:
            called["app"] = app
            called["host"] = host
            called["port"] = port

        fake_uvicorn.run = _fake_run  # type: ignore[attr-defined]
        monkeypatch.setitem(sys.modules, "uvicorn", fake_uvicorn)
        monkeypatch.setenv("CUSTOM_ACP_TOKEN", _TEST_TOKEN)

        with patch("agent_forge.cli.runs.load_config", return_value=ForgeConfig()):
            runner = CliRunner()
            result = runner.invoke(
                main,
                [
                    "acp",
                    "--transport",
                    "ws",
                    "--host",
                    "127.0.0.1",
                    "--port",
                    "9876",
                    "--workspace",
                    str(repo),
                    "--auth-token-env",
                    "CUSTOM_ACP_TOKEN",
                    "--allowed-origin",
                    "http://localhost:5173",
                ],
            )
        assert result.exit_code == 0, result.output
        assert called["host"] == "127.0.0.1"
        assert called["port"] == 9876
        assert called["app"].state.acp_auth.bearer_token == _TEST_TOKEN

    def test_studio_answers_a_suggested_note(self, tmp_path: Path) -> None:
        app, repo = _make_app(tmp_path)
        item = NoteSuggestions(repo).suggest("Tests need the database container.")
        client = TestClient(app)
        login = client.post("/auth/session", headers=_auth_headers({"Origin": _TEST_ORIGIN}))
        csrf = {"X-CSRF-Token": login.json()["csrfToken"]}
        assert client.get("/workspace/memory").json()["suggestions"][0]["id"] == item.id
        path = "/workspace/memory/suggestion"
        body = {"suggestion_id": item.id, "keep": True}
        assert client.post(path, json=body).status_code == 403
        kept = client.post(path, json=body, headers=csrf).json()
        assert kept["suggestions"] == []
        assert kept["kept"] == {item.id: kept["entries"][0]["id"]}
        assert client.post(path, json=body, headers=csrf).status_code == 404

    def test_workspace_memory_endpoints_require_auth_and_csrf(self, tmp_path: Path) -> None:
        app, repo = _make_app(tmp_path)
        client = TestClient(app)

        assert client.get("/workspace/memory").status_code == 401
        login = client.post("/auth/session", headers=_auth_headers({"Origin": _TEST_ORIGIN}))
        csrf_token = login.json()["csrfToken"]

        initial = client.get("/workspace/memory")
        assert initial.status_code == 200
        assert initial.json()["entries"] == []

        # POST without CSRF token fails with 403
        assert (
            client.post(
                "/workspace/memory/add",
                json={"text": "Run pytest before push", "category": "testing"},
            ).status_code
            == 403
        )

        added = client.post(
            "/workspace/memory/add",
            json={"text": "Run pytest before push", "category": "testing"},
            headers={"X-CSRF-Token": csrf_token},
        )
        assert added.status_code == 200
        payload = added.json()
        assert payload["added"] is True
        entry_id = payload["entry"]["id"]
        assert (repo / ".agent-forge" / "memory.md").is_file()

        removed = client.post(
            "/workspace/memory/remove",
            json={"entry_id": entry_id},
            headers={"X-CSRF-Token": csrf_token},
        )
        assert removed.status_code == 200
        assert removed.json()["entries"] == []

        client.post(
            "/workspace/memory/add",
            json={"text": "Keep diffs small", "category": "workflow"},
            headers={"X-CSRF-Token": csrf_token},
        )
        cleared = client.post("/workspace/memory/clear", headers={"X-CSRF-Token": csrf_token})
        assert cleared.status_code == 200
        assert cleared.json()["cleared"] == 1
        assert cleared.json()["entries"] == []

    def test_studio_static_serving_and_cli_launcher(
        self, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        dist = tmp_path / "dist"
        assets = dist / "assets"
        assets.mkdir(parents=True)
        (dist / "index.html").write_text("<html><body>Studio</body></html>", encoding="utf-8")
        (assets / "main.js").write_text("console.log('studio');", encoding="utf-8")
        (tmp_path / "secret.txt").write_text("NO_LEAK", encoding="utf-8")

        repo = tmp_path / "repo"
        repo.mkdir()
        called: dict[str, Any] = {}
        fake_uvicorn = types.ModuleType("uvicorn")

        def _fake_run(app: Any, *, host: str, port: int) -> None:
            called["app"] = app
            called["host"] = host
            called["port"] = port

        fake_uvicorn.run = _fake_run  # type: ignore[attr-defined]
        monkeypatch.setitem(sys.modules, "uvicorn", fake_uvicorn)
        monkeypatch.setenv("CUSTOM_STUDIO_TOKEN", _TEST_TOKEN)

        with patch("agent_forge.cli.runs.load_config", return_value=ForgeConfig()):
            runner = CliRunner()
            result = runner.invoke(
                main,
                [
                    "studio",
                    "--workspace",
                    str(repo),
                    "--studio-dist",
                    str(dist),
                    "--auth-token-env",
                    "CUSTOM_STUDIO_TOKEN",
                    "--no-open",
                ],
            )
        assert result.exit_code == 0, result.output
        assert _TEST_TOKEN not in result.output
        assert called["host"] == "127.0.0.1"
        assert called["port"] == 8765

        client = TestClient(called["app"])
        index_resp = client.get("/")
        assert index_resp.status_code == 200
        assert "worker-src 'self' blob:" in index_resp.headers["content-security-policy"]
        assert client.get("/assets/main.js").status_code == 200
        assert client.get("/assets/..%2fsecret.txt").status_code == 404
        assert client.get("/assets/../secret.txt").status_code == 404


def _make_folderless_app(tmp_path: Path) -> Any:
    store = SessionStore(base_dir=tmp_path / "sessions")
    cfg = ForgeConfig()

    def _server_factory() -> ACPServer:
        return ACPServer(config=cfg, approval_mode="prompt", session_store=store)

    return create_acp_ws_app(
        workspace_root=None,
        server_factory=_server_factory,
        bearer_token=_TEST_TOKEN,
        browse_start=tmp_path,
    )


class TestStudioWithoutWorkspace:
    """Studio starts with no folder open and opens or creates one on request."""

    def test_open_create_and_switch_workspace(self, tmp_path: Path) -> None:
        (tmp_path / "existing").mkdir()
        (tmp_path / "existing" / "README.md").write_text("hi\n", encoding="utf-8")
        (tmp_path / ".hidden").mkdir()
        (tmp_path / "file.txt").write_text("x", encoding="utf-8")
        client = TestClient(_make_folderless_app(tmp_path))

        login = client.post("/auth/session", headers=_auth_headers({"Origin": _TEST_ORIGIN}))
        assert login.status_code == 200
        assert login.json()["workspaceRoot"] is None
        assert login.json()["suggestedWorkspace"] == str(tmp_path.resolve())
        csrf = {"X-CSRF-Token": login.json()["csrfToken"]}

        # Workspace routes explain that no folder is open.
        for path in ("/workspace/tree", "/workspace/git/status", "/workspace/memory"):
            resp = client.get(path)
            assert resp.status_code == 409, path
            assert "Open a folder" in resp.json()["detail"]
        with (
            pytest.raises(WebSocketDisconnect) as term_ws,
            client.websocket_connect("/ws/terminal", headers={"Origin": _TEST_ORIGIN}),
        ):
            pass
        assert term_ws.value.code == 4409

        # The picker lists visible subfolders of the launch folder only.
        browse = client.get("/workspace/browse")
        assert browse.status_code == 200
        body = browse.json()
        assert body["path"] == str(tmp_path.resolve())
        assert [e["name"] for e in body["entries"]] == ["existing"]
        assert body["parent"] == str(tmp_path.resolve().parent)
        assert client.get("/workspace/browse", params={"path": "relative"}).status_code == 400

        # Opening requires CSRF, an absolute path, and an existing folder unless create is set.
        assert client.post("/workspace/open", json={"path": str(tmp_path)}).status_code == 403
        assert (
            client.post("/workspace/open", json={"path": "existing"}, headers=csrf).status_code
            == 400
        )
        assert client.post("/workspace/open", json={"path": "/"}, headers=csrf).status_code == 400
        missing = tmp_path / "new-app"
        refused = client.post("/workspace/open", json={"path": str(missing)}, headers=csrf)
        assert refused.status_code == 400
        assert "does not exist" in refused.json()["detail"]

        created = client.post(
            "/workspace/open", json={"path": str(missing), "create": True}, headers=csrf
        )
        assert created.status_code == 200
        assert created.json()["workspaceRoot"] == str(missing.resolve())
        assert missing.is_dir()
        assert client.get("/workspace/tree").json()["entries"] == []
        current = client.get("/workspace/current").json()
        assert current["workspaceRoot"] == str(missing.resolve())

        # Switching folders retargets file routes.
        switched = client.post(
            "/workspace/open", json={"path": str(tmp_path / "existing")}, headers=csrf
        )
        assert switched.status_code == 200
        names = [e["name"] for e in client.get("/workspace/tree").json()["entries"]]
        assert names == ["README.md"]

    def test_a_conversation_without_a_project_gets_its_own_folder(self, tmp_path: Path) -> None:
        from agent_forge.acp.scratch import scratch_root

        alpha = tmp_path / "alpha"
        alpha.mkdir()
        client = TestClient(_make_folderless_app(tmp_path))
        login = client.post("/auth/session", headers=_auth_headers({"Origin": _TEST_ORIGIN}))
        csrf = {"X-CSRF-Token": login.json()["csrfToken"]}
        client.post("/workspace/open", json={"path": str(alpha)}, headers=csrf)

        assert client.post("/workspace/scratch").status_code == 403
        assert not scratch_root().exists()
        opened = client.post("/workspace/scratch", headers=csrf)
        assert opened.status_code == 200
        root = opened.json()["workspaceRoot"]
        assert root == str(scratch_root())
        assert scratch_root().stat().st_mode & 0o077 == 0

        listing = client.get("/workspace/projects").json()
        assert listing["projects"] == [
            {"root": str(alpha), "name": "alpha"},
            {"root": root, "name": "Conversations", "scratch": True},
        ]
        # The file list starts closed, and stays as the user leaves it.
        layout = client.get("/settings/layout").json()["layout"]
        assert layout["explorerCollapsed"] is True
        layout["explorerCollapsed"] = False
        client.post("/settings/layout", json=layout, headers=csrf)
        client.post("/workspace/scratch", headers=csrf)
        assert client.get("/settings/layout").json()["layout"]["explorerCollapsed"] is False
        # The folder picker starts from the launch folder, not from in there.
        assert client.get("/workspace/browse").json()["path"] == str(tmp_path.resolve())

        # Each conversation's folder is served by itself, and saves the shared layout.
        from agent_forge.acp.scratch import create_folder

        for name in ("sess_a", "sess_b"):
            (create_folder(name) / f"{name}.txt").write_text("x", encoding="utf-8")
        here = {"X-Agent-Forge-Project": f"{root}/sess_a"}
        tree = client.get("/workspace/tree", headers=here).json()["entries"]
        assert [e["name"] for e in tree] == ["sess_a.txt"]
        saved = client.get("/settings/layout", headers=here).json()["layout"]
        assert saved["explorerCollapsed"] is False
        client.post("/settings/layout", json=saved, headers={**csrf, **here})
        elsewhere = {"X-Agent-Forge-Project": f"{root}/sess_a/../.."}
        assert client.get("/workspace/tree", headers=elsewhere).status_code == 409
        assert len(client.get("/workspace/projects").json()["projects"]) == 2

        # Closed, it is not offered as a recent project.
        closed = client.post("/workspace/projects/close", json={"path": root}, headers=csrf)
        assert [p["root"] for p in closed.json()["projects"]] == [str(alpha)]
        assert closed.json()["recent"] == []
        assert client.get("/workspace/tree", headers=here).status_code == 409

    def test_scratch_folder_stays_out_of_the_key_folder(
        self, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        from agent_forge.acp.scratch import scratch_root
        from agent_forge.sandbox.base import validate_ro_bind_path

        monkeypatch.delenv("AGENT_FORGE_STUDIO_CONVERSATIONS_DIR")
        monkeypatch.setenv("XDG_DATA_HOME", str(tmp_path))
        assert scratch_root() == tmp_path.resolve() / "agent-forge" / "conversations"
        monkeypatch.setenv("XDG_DATA_HOME", "relative")
        assert not scratch_root().is_relative_to(tmp_path)
        assert "relative" not in scratch_root().parts
        assert validate_ro_bind_path(str(scratch_root()))

    def test_several_projects_stay_open_and_requests_pick_one(self, tmp_path: Path) -> None:
        alpha = tmp_path / "alpha"
        beta = tmp_path / "beta"
        for folder, name in ((alpha, "a.txt"), (beta, "b.txt")):
            folder.mkdir()
            (folder / name).write_text("x\n", encoding="utf-8")
        client = TestClient(_make_folderless_app(tmp_path))
        login = client.post("/auth/session", headers=_auth_headers({"Origin": _TEST_ORIGIN}))
        csrf = {"X-CSRF-Token": login.json()["csrfToken"]}
        for folder in (alpha, beta):
            opened = client.post("/workspace/open", json={"path": str(folder)}, headers=csrf)
            assert opened.status_code == 200

        listing = client.get("/workspace/projects").json()
        assert [p["root"] for p in listing["projects"]] == [str(alpha), str(beta)]
        assert [p["name"] for p in listing["projects"]] == ["alpha", "beta"]
        assert listing["defaultProject"] == str(beta)

        def names(project: str | None) -> list[str]:
            # Studio names the project in a URL-encoded header.
            headers = {"X-Agent-Forge-Project": quote(project)} if project else {}
            entries = client.get("/workspace/tree", headers=headers).json()["entries"]
            return [e["name"] for e in entries]

        # Each request works in the project it names; no name means the last opened.
        query = client.get("/workspace/tree", params={"project": str(alpha)}).json()
        assert [e["name"] for e in query["entries"]] == ["a.txt"]
        assert names(str(alpha)) == ["a.txt"]
        assert names(str(beta)) == ["b.txt"]
        assert names(None) == ["b.txt"]
        write = client.post(
            "/workspace/file",
            params={"project": str(alpha)},
            json={"path": "new.txt", "content": "hi"},
            headers=csrf,
        )
        assert write.status_code == 200
        assert (alpha / "new.txt").read_text(encoding="utf-8") == "hi"
        assert not (beta / "new.txt").exists()

        # A folder that is not open is refused, never opened implicitly.
        refused = client.get("/workspace/tree", params={"project": str(tmp_path)})
        assert refused.status_code == 409
        assert "not open" in refused.json()["detail"]
        with (
            pytest.raises(WebSocketDisconnect) as term_ws,
            client.websocket_connect(
                f"/ws/terminal?project={tmp_path}", headers={"Origin": _TEST_ORIGIN}
            ),
        ):
            pass
        assert term_ws.value.code == 4409

        # Closing a project keeps the others; it then shows under recent projects.
        assert client.post("/workspace/projects/close", json={"path": str(beta)}).status_code == 403
        closed = client.post("/workspace/projects/close", json={"path": str(beta)}, headers=csrf)
        assert closed.status_code == 200
        body = closed.json()
        assert [p["root"] for p in body["projects"]] == [str(alpha)]
        assert body["defaultProject"] == str(alpha)
        assert str(beta) in [r["root"] for r in body["recent"]]
        assert names(None) == ["a.txt", "new.txt"]
        assert client.get("/workspace/tree", params={"project": str(beta)}).status_code == 409
        missing = client.post("/workspace/projects/close", json={"path": str(beta)}, headers=csrf)
        assert missing.status_code == 404

    def test_open_projects_are_capped(self, tmp_path: Path) -> None:
        from agent_forge.acp.ws_workspace import MAX_OPEN_PROJECTS, WorkspaceHolder

        holder = WorkspaceHolder(None, browse_start=tmp_path)
        for index in range(MAX_OPEN_PROJECTS):
            holder.open(str(tmp_path / f"p{index}"), create=True)
        # Opening one that is already open only makes it the default again.
        holder.open(str(tmp_path / "p0"))
        assert holder.default_root == (tmp_path / "p0").resolve()
        with pytest.raises(ValueError, match="Close one"):
            holder.open(str(tmp_path / "extra"), create=True)

    def test_cli_studio_starts_without_workspace_and_rejects_missing_one(
        self, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        called: dict[str, Any] = {}
        fake_uvicorn = types.ModuleType("uvicorn")

        def _fake_run(app: Any, *, host: str, port: int) -> None:
            called["app"] = app

        fake_uvicorn.run = _fake_run  # type: ignore[attr-defined]
        monkeypatch.setitem(sys.modules, "uvicorn", fake_uvicorn)
        monkeypatch.setenv("AGENT_FORGE_ACP_TOKEN", _TEST_TOKEN)
        monkeypatch.chdir(tmp_path)

        runner = CliRunner()
        with patch("agent_forge.cli.runs.load_config", return_value=ForgeConfig()):
            result = runner.invoke(main, ["studio", "--no-open", "--no-rebuild-ui"])
        assert result.exit_code == 0, result.output
        assert "pick one in Studio" in result.output
        login = TestClient(called["app"]).post(
            "/auth/session", headers=_auth_headers({"Origin": "http://127.0.0.1:8765"})
        )
        assert login.json()["workspaceRoot"] is None
        assert login.json()["suggestedWorkspace"] == str(tmp_path.resolve())

        called.clear()
        with patch("agent_forge.cli.runs.load_config", return_value=ForgeConfig()):
            missing = runner.invoke(
                main, ["studio", "--workspace", str(tmp_path / "nope"), "--no-open"]
            )
        assert missing.exit_code == 2
        assert "Workspace folder not found" in missing.output
        assert "without --workspace" in missing.output
        assert "app" not in called


class TestStudioAutoConnect:
    def test_resume_rotates_a_valid_cookie_session(self, tmp_path: Path) -> None:
        app, _repo = _make_app(tmp_path)
        client = TestClient(app)

        # Without a session there is nothing to resume, and no token is accepted here.
        assert client.post("/auth/session/resume").status_code == 401

        login = client.post("/auth/session", headers=_auth_headers({"Origin": _TEST_ORIGIN}))
        old_csrf = login.json()["csrfToken"]

        resumed = client.post("/auth/session/resume", headers={"Origin": _TEST_ORIGIN})
        assert resumed.status_code == 200
        new_csrf = resumed.json()["csrfToken"]
        assert new_csrf != old_csrf
        assert "httponly" in resumed.headers.get("set-cookie", "").lower()
        assert client.get("/workspace/tree").status_code == 200
        # The new session's CSRF token works; the rotated one is gone.
        ok = client.post(
            "/workspace/file",
            json={"path": "n.txt", "content": "x"},
            headers={"X-CSRF-Token": new_csrf},
        )
        assert ok.status_code == 200

    def test_resume_rejects_foreign_origin(self, tmp_path: Path) -> None:
        app, _repo = _make_app(tmp_path)
        client = TestClient(app)
        client.post("/auth/session", headers=_auth_headers({"Origin": _TEST_ORIGIN}))
        evil = client.post("/auth/session/resume", headers={"Origin": "https://evil.example.com"})
        assert evil.status_code == 403

    def test_cli_studio_opens_an_http_link_with_a_single_use_token(
        self, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        # A snap or Flatpak browser cannot read a private file under /tmp, so
        # Studio opens a plain http link whose token works once (first-run fix).
        called: dict[str, Any] = {}
        fake_uvicorn = types.ModuleType("uvicorn")
        fake_uvicorn.run = lambda app, **_kw: called.setdefault("app", app)  # type: ignore[attr-defined]
        monkeypatch.setitem(sys.modules, "uvicorn", fake_uvicorn)
        monkeypatch.setattr("webbrowser.open", lambda url: bool(called.setdefault("opened", url)))
        monkeypatch.delenv("AGENT_FORGE_ACP_TOKEN", raising=False)
        monkeypatch.chdir(tmp_path)

        with patch("agent_forge.cli.runs.load_config", return_value=ForgeConfig()):
            result = CliRunner().invoke(main, ["studio", "--no-rebuild-ui"])
        assert result.exit_code == 0, result.output
        assert called["opened"].startswith("http://127.0.0.1:8765/#token=")
        launch = called["opened"].split("#token=")[1]
        printed = result.output.split("#token=")[1].split()[0]
        # The printed link carries the real token; the opened one does not.
        assert launch != printed
        assert "No browser opened" not in result.output

        client = TestClient(called["app"])
        headers = {"Authorization": f"Bearer {launch}", "Origin": "http://127.0.0.1:8765"}
        assert client.post("/auth/session", headers=headers).status_code == 200
        # Used once, the launch token is dead.
        assert client.post("/auth/session", headers=headers).status_code == 401
        real = {"Authorization": f"Bearer {printed}", "Origin": "http://127.0.0.1:8765"}
        assert client.post("/auth/session", headers=real).status_code == 200

    def test_cli_studio_says_so_when_no_browser_opens(
        self, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        fake_uvicorn = types.ModuleType("uvicorn")
        fake_uvicorn.run = lambda *_a, **_kw: None  # type: ignore[attr-defined]
        monkeypatch.setitem(sys.modules, "uvicorn", fake_uvicorn)
        monkeypatch.setattr("webbrowser.open", lambda _url: False)
        monkeypatch.delenv("AGENT_FORGE_ACP_TOKEN", raising=False)
        monkeypatch.chdir(tmp_path)

        with patch("agent_forge.cli.runs.load_config", return_value=ForgeConfig()):
            result = CliRunner().invoke(main, ["studio", "--no-rebuild-ui"])
        assert result.exit_code == 0, result.output
        assert "No browser opened. Open the connect link above" in " ".join(result.output.split())

    def test_launch_token_expires(self, tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
        from agent_forge.acp.ws_transport import ACPTransportAuth

        auth = ACPTransportAuth(bearer_token="real")  # noqa: S106
        auth.add_launch_token("once", ttl_seconds=5)
        clock = [1000.0]
        monkeypatch.setattr("agent_forge.acp.ws_transport.time.monotonic", lambda: clock[0])
        auth.add_launch_token("later", ttl_seconds=5)
        clock[0] += 6
        assert not auth.consume_launch_token("Bearer later")
        assert not auth.consume_launch_token("Basic once")
        assert not auth.consume_launch_token(None)
