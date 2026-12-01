"""Rerun a command from the Studio verification panel in the session sandbox (#334)."""

from __future__ import annotations

from typing import TYPE_CHECKING, Any

import pytest

from agent_forge.acp import preview
from agent_forge.acp.preview import PortForwarder, PreviewError
from agent_forge.sandbox.base import ExecResult

if TYPE_CHECKING:
    from pathlib import Path


class _Sandbox:
    def __init__(self, result: ExecResult) -> None:
        self.result = result
        self.commands: list[tuple[str, int]] = []

    async def exec(self, command: str, *, timeout_seconds: int = 30) -> ExecResult:
        self.commands.append((command, timeout_seconds))
        return self.result


class _Lease:
    def __init__(self, sandbox: Any) -> None:
        self.sandbox = sandbox
        self.touches = 0

    def touch(self) -> None:
        self.touches += 1


class _Pool:
    def __init__(self, sandboxes: dict[str, Any]) -> None:
        self.leases = {sid: _Lease(sb) for sid, sb in sandboxes.items()}

    def running(self) -> dict[str, Any]:
        return {sid: lease.sandbox for sid, lease in self.leases.items()}

    def get(self, session_id: str) -> _Lease | None:
        return self.leases.get(session_id)


@pytest.mark.asyncio
async def test_rerun_runs_in_the_session_sandbox_and_keeps_it_warm() -> None:
    sandbox = _Sandbox(ExecResult(exit_code=1, stdout="1 failed\n", stderr="E assert 1 == 2\n"))
    pool = _Pool({"s1": sandbox})
    forwarder = PortForwarder(pool)  # type: ignore[arg-type]
    result = await forwarder.run_command("s1", "pytest -q")
    assert sandbox.commands == [("pytest -q", preview.RERUN_TIMEOUT_SECONDS)]
    assert result["exitCode"] == 1
    assert result["output"] == "1 failed\nE assert 1 == 2\n"
    assert result["durationMs"] >= 0
    assert pool.leases["s1"].touches == 1
    with pytest.raises(PreviewError, match="not running"):
        await forwarder.run_command("other", "pytest -q")


@pytest.mark.asyncio
async def test_rerun_keeps_the_end_of_a_long_log(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(preview, "RERUN_OUTPUT_CHARS", 10)
    sandbox = _Sandbox(ExecResult(exit_code=1, stdout="a" * 50 + "FAILED x", stderr=""))
    forwarder = PortForwarder(_Pool({"s1": sandbox}))  # type: ignore[arg-type]
    result = await forwarder.run_command("s1", "pytest")
    assert result["output"] == "[earlier output cut]\naa" + "FAILED x"


def test_rerun_route_requires_auth_and_csrf(tmp_path: Path) -> None:
    from fastapi.testclient import TestClient

    from agent_forge.acp.server import ACPServer
    from agent_forge.acp.ws_transport import create_acp_ws_app
    from agent_forge.config import ForgeConfig

    token = "t" * 32
    app = create_acp_ws_app(
        workspace_root=tmp_path,
        server_factory=lambda: ACPServer(config=ForgeConfig()),
        bearer_token=token,
        sandbox_idle_timeout_seconds=None,
    )
    body = {"sessionId": "s1", "command": "pytest -q"}
    with TestClient(app) as client:
        assert client.post("/preview/rerun", json=body).status_code == 401
        session = client.post("/auth/session", headers={"Authorization": f"Bearer {token}"})
        csrf = session.json()["csrfToken"]
        assert client.post("/preview/rerun", json=body).status_code == 403
        stopped = client.post("/preview/rerun", json=body, headers={"X-CSRF-Token": csrf})
        assert stopped.status_code == 409
        assert "not running" in stopped.json()["detail"]
        empty = client.post(
            "/preview/rerun",
            json={"sessionId": "s1", "command": ""},
            headers={"X-CSRF-Token": csrf},
        )
        assert empty.status_code == 422
