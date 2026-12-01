"""Unit tests for Super-Agent CLI commands, ACP integration, and Studio Companion API."""

from __future__ import annotations

import asyncio
import json
import os
import subprocess
from typing import TYPE_CHECKING, Any

import pytest
from click.testing import CliRunner
from fastapi.testclient import TestClient

from agent_forge.acp.protocol import (
    ACP_AVAILABLE_COMMANDS,
    build_super_plan_update,
    map_stream_event_to_acp_updates,
)
from agent_forge.acp.server import ACPServer
from agent_forge.acp.ws_transport import create_acp_ws_app
from agent_forge.cli import main as cli_main
from agent_forge.orchestration import (
    EventType,
    ProjectInput,
    RiskLevel,
    StreamEvent,
    Ticket,
    TicketKind,
    TicketState,
    load_super_ledger,
)

if TYPE_CHECKING:
    from pathlib import Path


def _git(cwd: Path, *args: str) -> str:
    env = {
        "PATH": os.environ.get("PATH", os.defpath),
        "GIT_CONFIG_NOSYSTEM": "1",
        "GIT_CONFIG_GLOBAL": os.devnull,
        "GIT_TERMINAL_PROMPT": "0",
    }
    proc = subprocess.run(  # noqa: S603
        ["git", "-c", f"core.hooksPath={os.devnull}", *args],  # noqa: S607
        cwd=cwd,
        env=env,
        capture_output=True,
        text=True,
        check=True,
        timeout=15,
    )
    return proc.stdout.strip()


def _init_repo(path: Path) -> Path:
    path.mkdir(parents=True, exist_ok=True)
    _git(path, "init", "-b", "main")
    _git(path, "config", "user.name", "Test User")
    _git(path, "config", "user.email", "test@example.com")
    (path / "app.py").write_text("VALUE = 1\n", encoding="utf-8")
    _git(path, "add", ".")
    _git(path, "commit", "-m", "initial")
    return path


class TestSuperAgentCLI:
    """Tests for ``agent-forge super run|status|inbox|approve|integrate``."""

    def test_cli_plan_only_status_inbox_and_approve_flow(self, tmp_path: Path) -> None:
        repo = _init_repo(tmp_path / "repo")
        ledger_dir = tmp_path / "ledger"
        runner = CliRunner()

        run_res = runner.invoke(
            cli_main,
            [
                "super",
                "run",
                "1. Add helper module\n2. Run git push --force to prod",
                "--repo",
                str(repo),
                "--ledger-dir",
                str(ledger_dir),
                "--plan-only",
                "--output-format",
                "json",
            ],
        )
        assert run_res.exit_code == 0, run_res.output
        run_data = json.loads(run_res.output)
        assert run_data["summary"]["total"] == 2
        assert len(run_data["admitted_ids"]) == 1
        assert len(run_data["blocked_ids"]) == 1

        status_res = runner.invoke(
            cli_main,
            [
                "super",
                "status",
                "--repo",
                str(repo),
                "--ledger-dir",
                str(ledger_dir),
                "--output-format",
                "json",
            ],
        )
        assert status_res.exit_code == 0
        assert json.loads(status_res.output)["summary"]["blocked"] == 1

        inbox_res = runner.invoke(
            cli_main,
            [
                "super",
                "inbox",
                "--repo",
                str(repo),
                "--ledger-dir",
                str(ledger_dir),
                "--output-format",
                "json",
            ],
        )
        assert inbox_res.exit_code == 0
        items = json.loads(inbox_res.output)["items"]
        assert len(items) == 1
        item_id = items[0]["item_id"]

        approve_res = runner.invoke(
            cli_main,
            [
                "super",
                "approve",
                item_id,
                "--repo",
                str(repo),
                "--ledger-dir",
                str(ledger_dir),
                "--decision",
                "approve",
                "--note",
                "Approved in CLI test",
                "--output-format",
                "json",
            ],
        )
        assert approve_res.exit_code == 0, approve_res.output
        approve_data = json.loads(approve_res.output)
        assert approve_data["transitioned_ids"] == run_data["blocked_ids"]
        assert approve_data["summary"]["unresolved_inbox"] == 0

        missing_res = runner.invoke(
            cli_main,
            [
                "super",
                "approve",
                "ibx-missing",
                "--repo",
                str(repo),
                "--ledger-dir",
                str(ledger_dir),
            ],
        )
        assert missing_res.exit_code == 1

    def test_cli_super_integrate_merges_ready_branch(self, tmp_path: Path) -> None:
        repo = _init_repo(tmp_path / "repo")
        _git(repo, "checkout", "-b", "agent-forge/super/tkt-ready")
        (repo / "feature.py").write_text("READY = True\n", encoding="utf-8")
        _git(repo, "add", ".")
        _git(repo, "commit", "-m", "Add feature")
        _git(repo, "checkout", "main")

        ledger, ledger_dir = load_super_ledger(repo, ledger_dir=tmp_path / "ledger")
        p_in = ledger.record_input(
            ProjectInput(source="cli", raw_text="Ready", repo_path=str(repo))
        )
        ledger.add_ticket(
            Ticket(
                ticket_id="tkt-ready",
                parent_input_id=p_in.input_id,
                title="Ready ticket",
                goal="Add feature.py",
                kind=TicketKind.IMPLEMENT,
                state=TicketState.READY_FOR_REVIEW,
                branch="agent-forge/super/tkt-ready",
                verification_summary="tests passed",
            )
        )

        runner = CliRunner()
        res = runner.invoke(
            cli_main,
            [
                "super",
                "integrate",
                "--repo",
                str(repo),
                "--ledger-dir",
                str(ledger_dir),
                "--output-format",
                "json",
            ],
        )
        assert res.exit_code == 0, res.output
        data = json.loads(res.output)
        assert data["integrated_ids"] == ["tkt-ready"]
        assert (repo / "feature.py").is_file()


class _FakeReader:
    def __init__(
        self,
        messages: list[dict[str, Any]],
        *,
        wait_for_ids: list[int] | None = None,
        writer: _FakeWriter | None = None,
    ) -> None:
        self._lines = [(json.dumps(m) + "\n").encode("utf-8") for m in messages]
        self._idx = 0
        self._wait_for_ids = wait_for_ids or []
        self._writer = writer

    async def readline(self) -> bytes:
        if self._idx > 0 and self._idx - 1 < len(self._wait_for_ids) and self._writer is not None:
            wanted = self._wait_for_ids[self._idx - 1]
            while not any(m.get("id") == wanted for m in self._writer.messages):
                await asyncio.sleep(0.01)
        await asyncio.sleep(0.01)
        if self._idx >= len(self._lines):
            return b""
        line = self._lines[self._idx]
        self._idx += 1
        return line


class _FakeWriter:
    def __init__(self) -> None:
        self.messages: list[dict[str, Any]] = []

    def write(self, data: bytes) -> None:
        for line in data.decode("utf-8").splitlines():
            if line.strip():
                self.messages.append(json.loads(line))

    async def drain(self) -> None:
        return None

    def close(self) -> None:
        return None


class TestSuperAgentACPAndCompanionAPI:
    """Tests for standard ACP mapping, ``/super`` slash commands, and Studio companion routes."""

    def test_protocol_commands_plan_and_event_mapping(self) -> None:
        names = {item["name"] for item in ACP_AVAILABLE_COMMANDS}
        assert "super" in names

        t = Ticket(
            ticket_id="tkt-1",
            parent_input_id="inp-1",
            title="Implement X",
            goal="Goal X",
            state=TicketState.INTEGRATED,
            risk_level=RiskLevel.HIGH,
        )
        plan_payload = build_super_plan_update("sess-1", [t])
        assert plan_payload["update"]["sessionUpdate"] == "plan"
        assert plan_payload["update"]["entries"] == [
            {
                "content": "[tkt-1] (integrated) Implement X",
                "priority": "high",
                "status": "completed",
            }
        ]

        ev = StreamEvent(
            seq=1,
            type=EventType.SUPER_TICKET_VERIFIED.value,
            run_id="inp-1",
            timestamp="2026-11-27T00:00:00Z",
            data={"ticket_id": "tkt-1", "verification_reason": "verified"},
        )
        updates = map_stream_event_to_acp_updates(ev, "sess-1")
        assert len(updates) == 1
        assert updates[0]["update"]["sessionUpdate"] == "agent_thought_chunk"
        assert "verified ticket tkt-1" in updates[0]["update"]["content"]["text"]

    @pytest.mark.asyncio
    async def test_acp_server_handles_super_slash_commands(
        self,
        tmp_path: Path,
        monkeypatch: pytest.MonkeyPatch,
    ) -> None:
        monkeypatch.setattr(
            "agent_forge.orchestration.super_agent_store.USER_CONFIG_DIR",
            tmp_path / "user-cfg",
        )
        repo = _init_repo(tmp_path / "repo")
        server = ACPServer()
        reader = _FakeReader(
            [
                {
                    "jsonrpc": "2.0",
                    "id": 1,
                    "method": "initialize",
                    "params": {"protocolVersion": 1},
                },
                {
                    "jsonrpc": "2.0",
                    "id": 2,
                    "method": "session/new",
                    "params": {"cwd": str(repo), "mcpServers": []},
                },
                {
                    "jsonrpc": "2.0",
                    "id": 3,
                    "method": "session/prompt",
                    "params": {
                        "sessionId": "__REPLACE__",
                        "prompt": [{"type": "text", "text": "/super run Add utils.py"}],
                    },
                },
            ]
        )
        writer = _FakeWriter()

        # Run initialize + session/new first, patch dynamic sessionId for turn 3 cleanly.
        reader._lines = reader._lines[:2]
        await server.serve(reader, writer)
        sess_id = next(m["result"]["sessionId"] for m in writer.messages if m.get("id") == 2)

        writer2 = _FakeWriter()
        reader2 = _FakeReader(
            [
                {
                    "jsonrpc": "2.0",
                    "id": 3,
                    "method": "session/prompt",
                    "params": {
                        "sessionId": sess_id,
                        "prompt": [{"type": "text", "text": "/super run Add utils.py"}],
                    },
                },
                {
                    "jsonrpc": "2.0",
                    "id": 4,
                    "method": "session/prompt",
                    "params": {
                        "sessionId": sess_id,
                        "prompt": [{"type": "text", "text": "/super status"}],
                    },
                },
            ],
            wait_for_ids=[3, 4],
            writer=writer2,
        )
        await server.serve(reader2, writer2)
        plan_updates = [
            m
            for m in writer2.messages
            if m.get("method") == "session/update"
            and m["params"]["update"].get("sessionUpdate") == "plan"
        ]
        assert len(plan_updates) >= 2
        responses = {m["id"]: m["result"] for m in writer2.messages if "id" in m and "result" in m}
        assert responses[3]["stopReason"] == "end_turn"
        assert responses[4]["stopReason"] == "end_turn"

    def test_ws_transport_super_routes_enforce_auth_csrf_and_serve_diffs(
        self,
        tmp_path: Path,
        monkeypatch: pytest.MonkeyPatch,
    ) -> None:
        monkeypatch.setattr(
            "agent_forge.orchestration.super_agent_store.USER_CONFIG_DIR",
            tmp_path / "user-cfg",
        )
        repo = _init_repo(tmp_path / "repo")
        _git(repo, "checkout", "-b", "agent-forge/super/tkt-diff")
        (repo / "app.py").write_text("VALUE = 42\n", encoding="utf-8")
        _git(repo, "add", ".")
        _git(repo, "commit", "-m", "Update VALUE")
        _git(repo, "checkout", "main")

        ledger, _dir = load_super_ledger(repo)
        p_in = ledger.record_input(
            ProjectInput(source="studio", raw_text="Fix", repo_path=str(repo))
        )
        ledger.add_ticket(
            Ticket(
                ticket_id="tkt-diff",
                parent_input_id=p_in.input_id,
                title="Update VALUE",
                goal="Set VALUE = 42",
                kind=TicketKind.IMPLEMENT,
                state=TicketState.READY_FOR_REVIEW,
                branch="agent-forge/super/tkt-diff",
                verification_summary="pytest passed",
            )
        )

        app = create_acp_ws_app(
            workspace_root=repo,
            server_factory=ACPServer,
            bearer_token="secret-token",  # noqa: S106
        )
        client = TestClient(app)

        assert client.get("/workspace/super/state").status_code == 401

        auth_resp = client.post("/auth/session", headers={"Authorization": "Bearer secret-token"})
        assert auth_resp.status_code == 200
        csrf = auth_resp.json()["csrfToken"]

        state_resp = client.get("/workspace/super/state")
        assert state_resp.status_code == 200
        assert state_resp.json()["summary"]["ready_for_review"] == 1

        diff_resp = client.get("/workspace/super/ticket/tkt-diff/diff")
        assert diff_resp.status_code == 200
        diff_data = diff_resp.json()
        assert len(diff_data["files"]) == 1
        assert diff_data["files"][0]["path"] == "app.py"
        assert "VALUE = 1" in diff_data["files"][0]["oldText"]
        assert "VALUE = 42" in diff_data["files"][0]["newText"]

        assert (
            client.post("/workspace/super/route", json={"raw_text": "1. Do X"}).status_code == 403
        )
        route_resp = client.post(
            "/workspace/super/route",
            headers={"X-CSRF-Token": csrf},
            json={"raw_text": "1. Push git push --force"},
        )
        assert route_resp.status_code == 200
        item_id = route_resp.json()["inbox"][0]["item_id"]

        resolve_resp = client.post(
            "/workspace/super/inbox/resolve",
            headers={"X-CSRF-Token": csrf},
            json={"item_id": item_id, "decision": "reject", "note": "No force push"},
        )
        assert resolve_resp.status_code == 200
        assert resolve_resp.json()["summary"]["unresolved_inbox"] == 0

        int_resp = client.post(
            "/workspace/super/integrate",
            headers={"X-CSRF-Token": csrf},
            json={"strategy": "merge"},
        )
        assert int_resp.status_code == 200
        assert int_resp.json()["integrated_ids"] == ["tkt-diff"]
        assert "VALUE = 42" in (repo / "app.py").read_text(encoding="utf-8")

    def test_ws_integrate_skips_unchecked_ticket_until_named(
        self,
        tmp_path: Path,
        monkeypatch: pytest.MonkeyPatch,
    ) -> None:
        monkeypatch.setattr(
            "agent_forge.orchestration.super_agent_store.USER_CONFIG_DIR",
            tmp_path / "user-cfg",
        )
        repo = _init_repo(tmp_path / "repo")
        _git(repo, "checkout", "-b", "agent-forge/super/tkt-unchecked")
        (repo / "app.py").write_text("VALUE = 7\n", encoding="utf-8")
        _git(repo, "add", ".")
        _git(repo, "commit", "-m", "Update VALUE")
        _git(repo, "checkout", "main")

        ledger, _dir = load_super_ledger(repo)
        p_in = ledger.record_input(
            ProjectInput(source="studio", raw_text="Fix", repo_path=str(repo))
        )
        ledger.add_ticket(
            Ticket(
                ticket_id="tkt-unchecked",
                parent_input_id=p_in.input_id,
                title="Update VALUE",
                goal="Set VALUE = 7",
                kind=TicketKind.IMPLEMENT,
                state=TicketState.READY_FOR_REVIEW,
                branch="agent-forge/super/tkt-unchecked",
                verification_summary="Not checked",
                metadata={"verification_reason": "unverified"},
            )
        )
        app = create_acp_ws_app(
            workspace_root=repo,
            server_factory=ACPServer,
            bearer_token="secret-token",  # noqa: S106
        )
        client = TestClient(app)
        auth_resp = client.post("/auth/session", headers={"Authorization": "Bearer secret-token"})
        csrf = auth_resp.json()["csrfToken"]

        state = client.get("/workspace/super/state").json()
        assert state["summary"]["unverified"] == 1
        assert "configured_verify_command" in state

        skipped = client.post("/workspace/super/integrate", headers={"X-CSRF-Token": csrf}, json={})
        assert skipped.status_code == 200
        assert skipped.json()["integrated_ids"] == []
        assert "VALUE = 7" not in (repo / "app.py").read_text(encoding="utf-8")

        named = client.post(
            "/workspace/super/integrate",
            headers={"X-CSRF-Token": csrf},
            json={"ticket_ids": ["tkt-unchecked"]},
        )
        assert named.status_code == 200
        assert named.json()["integrated_ids"] == ["tkt-unchecked"]
        assert "VALUE = 7" in (repo / "app.py").read_text(encoding="utf-8")
