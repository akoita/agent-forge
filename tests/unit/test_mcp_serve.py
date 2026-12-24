"""``agent-forge mcp serve`` end to end (#290).

Agent Forge's own MCP client drives the server over Streamable HTTP: it starts
a verified run, polls it and fetches the patch. The run uses a scripted model
and a folder sandbox, so no tokens are spent. A second test drives the real CLI
over stdio.
"""

from __future__ import annotations

import asyncio
import json
import socket
import subprocess
import sys
import threading
import time
from typing import TYPE_CHECKING, Any

import httpx
import pytest

pytest.importorskip("mcp.server.mcpserver")

from waiting import polling

from agent_forge import Agent
from agent_forge.config import ForgeConfig, MCPServerSettings, MCPSettings
from agent_forge.eval.deterministic import SubprocessEvalSandbox
from agent_forge.mcp_server import RunRegistry, bearer_guard, build_server
from agent_forge.tools.base import ToolRegistry
from agent_forge.tools.mcp import MCPClientManager
from tests.unit.test_otel import _FolderSandbox, _ScriptedModel

if TYPE_CHECKING:
    from collections.abc import Iterator
    from pathlib import Path

TOKEN = "serve-test-token"  # noqa: S105 — test value


@pytest.fixture
def repo(tmp_path: Path) -> Path:
    path = tmp_path / "work" / "repo"
    path.mkdir(parents=True)
    (path / "calc.py").write_text("def add(a, b):\n    return a - b\n", encoding="utf-8")
    git = ["git", "-C", str(path), "-c", "user.email=t@t", "-c", "user.name=t"]
    subprocess.run([*git[:3], "init", "-q"], check=True)  # noqa: S603
    subprocess.run([*git, "add", "-A"], check=True)  # noqa: S603
    subprocess.run([*git, "commit", "-qm", "init"], check=True)  # noqa: S603
    return path


def _scripted_agent(options: dict[str, Any]) -> Agent:
    config = ForgeConfig()
    config.skills.enabled = False
    return Agent(
        provider="anthropic",
        model="claude-haiku-5-5",
        api_key="unused",
        config=config,
        sandbox_factory=lambda _cfg: _FolderSandbox(),
        provider_factory=lambda _provider, _key: _ScriptedModel(),
        max_iterations=4,
        **options,
    )


@pytest.fixture
def server_url(repo: Path, monkeypatch: pytest.MonkeyPatch) -> Iterator[str]:
    import uvicorn

    monkeypatch.setenv("HOME", str(repo.parent.parent))
    monkeypatch.setenv("NO_PROXY", "127.0.0.1,localhost")
    registry = RunRegistry(_scripted_agent, allowed_roots=[repo.parent], max_concurrent=1)
    app = bearer_guard(build_server(registry).streamable_http_app(host="127.0.0.1"), TOKEN)
    with socket.socket() as sock:
        sock.bind(("127.0.0.1", 0))
        port = sock.getsockname()[1]
    server = uvicorn.Server(uvicorn.Config(app, host="127.0.0.1", port=port, log_level="warning"))
    thread = threading.Thread(target=server.run, daemon=True)
    thread.start()
    deadline = time.monotonic() + 15
    while not server.started and time.monotonic() < deadline:
        time.sleep(0.05)
    try:
        yield f"http://127.0.0.1:{port}/mcp"
    finally:
        server.should_exit = True
        thread.join(timeout=10)


def _first_json(text: str) -> Any:
    """Return the first JSON value; the client appends structured content after it."""
    return json.JSONDecoder().raw_decode(text.strip())[0]


@pytest.mark.asyncio
async def test_client_starts_polls_and_fetches_a_verified_patch(
    server_url: str, repo: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setenv("FORGE_TOKEN", TOKEN)
    settings = MCPSettings(
        servers={
            "forge": MCPServerSettings(transport="http", url=server_url, auth_env="FORGE_TOKEN")
        }
    )
    manager = MCPClientManager.from_settings(settings)
    async with manager:
        [status] = manager.statuses()
        assert status.connected, status.error
        assert status.protocol_version == "2026-07-28"
        tools = ToolRegistry()
        manager.register_tools(tools)
        sandbox = SubprocessEvalSandbox()

        async def call(name: str, **args: Any) -> tuple[int, str]:
            res = await tools.get(f"mcp__forge__{name}").execute(args, sandbox)
            text = (res.output or res.error or "").strip()
            return res.exit_code, text

        code, out = await call(
            "start_verified_run",
            repo=str(repo),
            task="Fix add()",
            verify_command="python3 -c 'from calc import add; assert add(2, 3) == 5'",
        )
        assert code == 0, out
        run_id = _first_json(out)["run_id"]
        for _ in polling():
            code, out = await call("get_run_status", run_id=run_id)
            if _first_json(out)["done"]:
                break
            await asyncio.sleep(0.1)
        code, out = await call("get_run_result", run_id=run_id)
        result = _first_json(out)
    assert result["state"] == "completed"
    assert result["verified"] is True
    assert "+    return a + b" in result["patch"]
    assert result["report"]["passed"] is True
    assert (repo / "calc.py").read_text(encoding="utf-8").endswith("a - b\n")  # repo untouched


@pytest.mark.asyncio
async def test_requests_without_the_token_are_refused(server_url: str) -> None:
    async with httpx.AsyncClient(trust_env=False) as client:
        response = await client.post(server_url, json={"jsonrpc": "2.0", "id": 1, "method": "x"})
    assert response.status_code == 401


@pytest.mark.asyncio
async def test_repo_outside_the_allowed_folders_is_refused(repo: Path, tmp_path: Path) -> None:
    registry = RunRegistry(_scripted_agent, allowed_roots=[repo], max_concurrent=1)
    with pytest.raises(ValueError, match="outside the folders"):
        registry.start(repo=str(tmp_path), task="x", verify_command="true")
    with pytest.raises(ValueError, match="verify_command is required"):
        registry.start(repo=str(repo), task="x", verify_command="")


@pytest.mark.asyncio
async def test_cli_serves_the_four_tools_over_stdio(repo: Path, tmp_path: Path) -> None:
    settings = MCPSettings(
        servers={
            "forge": MCPServerSettings(
                command=sys.executable,
                args=[
                    "-c",
                    "from agent_forge.cli import main; main()",
                    "mcp",
                    "serve",
                    "--allow-repo",
                    str(repo.parent),
                ],
                env={"HOME": str(tmp_path)},
                startup_timeout_seconds=30,
            )
        }
    )
    manager = MCPClientManager.from_settings(settings)
    async with manager:
        [status] = manager.statuses()
        assert status.connected, status.error
        names = sorted(t.remote_name for t in manager.clients["forge"].tools)
    assert names == ["cancel_run", "get_run_result", "get_run_status", "start_verified_run"]
