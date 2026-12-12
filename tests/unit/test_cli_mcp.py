"""`agent-forge mcp inspect` and `mcp serve` without a network or model (#607)."""

from __future__ import annotations

import json
from types import SimpleNamespace
from typing import TYPE_CHECKING, Any

import pytest
from click.testing import CliRunner

from agent_forge.cli import mcp as cli_mcp
from agent_forge.config import ForgeConfig, MCPServerSettings, MCPSettings

if TYPE_CHECKING:
    from pathlib import Path


def _config(**servers: MCPServerSettings) -> ForgeConfig:
    cfg = ForgeConfig()
    cfg.mcp = MCPSettings(enabled=True, servers=servers)
    return cfg


class _Manager:
    """Stands in for MCPClientManager: one connected and one failed server."""

    seen: MCPSettings | None = None

    def __init__(self, settings: MCPSettings) -> None:
        self.settings = settings
        tool = SimpleNamespace(
            registered_name="mcp__docs__search",
            remote_name="search",
            annotations=SimpleNamespace(read_only=True, destructive=False),
        )
        self.clients = {
            name: SimpleNamespace(tools=[tool] if name == "docs" else [])
            for name in settings.servers
        }

    @classmethod
    def from_settings(cls, settings: MCPSettings) -> _Manager:
        cls.seen = settings
        return cls(settings)

    async def __aenter__(self) -> _Manager:
        return self

    async def __aexit__(self, *exc: object) -> None:
        return None

    def statuses(self) -> list[Any]:
        return [
            SimpleNamespace(
                name=name,
                transport="stdio",
                connected=name == "docs",
                protocol_version="2026-07-28" if name == "docs" else "",
                tool_count=len(self.clients[name].tools),
                circuit_state="closed",
                error="" if name == "docs" else "spawn failed",
            )
            for name in self.settings.servers
        ]


@pytest.fixture
def inspect_env(monkeypatch: pytest.MonkeyPatch) -> None:
    cfg = _config(
        docs=MCPServerSettings(command="docs-server"),
        broken=MCPServerSettings(command="nope"),
    )
    monkeypatch.setattr(cli_mcp, "load_config", lambda: cfg)
    monkeypatch.setattr("agent_forge.tools.mcp.MCPClientManager", _Manager)
    _Manager.seen = None


def test_inspect_json_reports_tools_and_errors(inspect_env: None) -> None:
    result = CliRunner().invoke(cli_mcp.mcp, ["inspect", "--output-format", "json"])

    assert result.exit_code == 0, result.output
    payload = json.loads(result.output)
    assert payload["mcp_enabled"] is True
    by_name = {s["name"]: s for s in payload["servers"]}
    assert by_name["docs"]["tools"] == [
        {
            "name": "mcp__docs__search",
            "remote_name": "search",
            "read_only_hint": True,
            "destructive_hint": False,
        }
    ]
    assert by_name["broken"]["error"] == "spawn failed"


def test_inspect_one_server_connects_only_to_that_server(inspect_env: None) -> None:
    result = CliRunner().invoke(cli_mcp.mcp, ["inspect", "docs"])

    assert result.exit_code == 0, result.output
    assert _Manager.seen is not None
    assert list(_Manager.seen.servers) == ["docs"]
    assert "docs" in result.output
    assert "mcp__docs__search" in result.output
    assert "broken" not in result.output


def test_inspect_text_shows_the_error_of_a_failed_server(inspect_env: None) -> None:
    result = CliRunner().invoke(cli_mcp.mcp, ["inspect"])

    assert result.exit_code == 0, result.output
    assert "spawn failed" in result.output


def test_inspect_unknown_server_exits_1(inspect_env: None) -> None:
    result = CliRunner().invoke(cli_mcp.mcp, ["inspect", "missing"])

    assert result.exit_code == 1
    assert _Manager.seen is None


def test_inspect_with_no_servers_says_so(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(cli_mcp, "load_config", lambda: _config())
    monkeypatch.setattr("agent_forge.tools.mcp.MCPClientManager", _Manager)

    result = CliRunner().invoke(cli_mcp.mcp, ["inspect"])

    assert result.exit_code == 0
    assert "No enabled MCP servers" in result.output


def test_list_shows_configured_servers(monkeypatch: pytest.MonkeyPatch) -> None:
    cfg = _config(
        web=MCPServerSettings(transport="http", url="https://mcp.example/mcp"),
        local=MCPServerSettings(command="srv", args=["--flag"], enabled=False),
    )
    monkeypatch.setattr(cli_mcp, "load_config", lambda: cfg)

    result = CliRunner().invoke(cli_mcp.mcp, ["list"])

    assert result.exit_code == 0, result.output
    assert "https://mcp.example/mcp" in result.output
    assert "srv --flag" in result.output


# --- serve --------------------------------------------------------------------


class _Server:
    def __init__(self) -> None:
        self.stdio_runs = 0
        self.http_host = ""

    async def run_stdio_async(self) -> None:
        self.stdio_runs += 1

    def streamable_http_app(self, host: str) -> str:
        self.http_host = host
        return "asgi-app"


@pytest.fixture
def serve_env(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> dict[str, Any]:
    """Patch the server pieces `mcp serve` imports; record what it builds."""
    seen: dict[str, Any] = {"server": _Server()}
    cfg = ForgeConfig()
    cfg.agent.approval_mode = "prompt"
    cfg.agent.max_cost_usd = 1.0
    seen["cfg"] = cfg

    class _Registry:
        def __init__(self, factory: Any, *, allowed_roots: list[Path], max_concurrent: int) -> None:
            seen["factory"] = factory
            seen["roots"] = allowed_roots
            seen["max_concurrent"] = max_concurrent

    def _guard(app: Any, token: str) -> tuple[Any, str]:
        seen["token"] = token
        return (app, token)

    def _uvicorn_run(app: Any, *, host: str, port: int, log_level: str) -> None:
        seen["uvicorn"] = (app, host, port)

    class _Agent:
        def __init__(self, **kwargs: Any) -> None:
            seen["agent_kwargs"] = kwargs

    monkeypatch.setattr("agent_forge.config.load_config", lambda: cfg)
    monkeypatch.setattr("agent_forge.mcp_server.RunRegistry", _Registry)
    monkeypatch.setattr("agent_forge.mcp_server.build_server", lambda _registry: seen["server"])
    monkeypatch.setattr("agent_forge.mcp_server.bearer_guard", _guard)
    monkeypatch.setattr("agent_forge.sdk.Agent", _Agent)
    monkeypatch.setattr("uvicorn.run", _uvicorn_run)
    monkeypatch.delenv("AGENT_FORGE_MCP_SERVE_TOKEN", raising=False)
    monkeypatch.chdir(tmp_path)
    return seen


def test_serve_stdio_runs_the_server_over_stdio(serve_env: dict[str, Any], tmp_path: Path) -> None:
    result = CliRunner().invoke(cli_mcp.mcp, ["serve"])

    assert result.exit_code == 0, result.output
    assert serve_env["server"].stdio_runs == 1
    assert serve_env["roots"] == [tmp_path]
    assert serve_env["max_concurrent"] == 2
    assert "uvicorn" not in serve_env


def test_serve_never_prompts_and_never_raises_the_spend_cap(serve_env: dict[str, Any]) -> None:
    CliRunner().invoke(cli_mcp.mcp, ["serve", "--model", "m"])
    factory = serve_env["factory"]

    factory({"max_cost_usd": 50.0})
    assert serve_env["agent_kwargs"]["approval_mode"] == "deny"
    assert serve_env["agent_kwargs"]["max_cost_usd"] == 1.0
    assert serve_env["agent_kwargs"]["model"] == "m"

    factory({"max_cost_usd": 0.25})
    assert serve_env["agent_kwargs"]["max_cost_usd"] == 0.25


def test_serve_http_on_loopback_generates_a_token(serve_env: dict[str, Any]) -> None:
    result = CliRunner().invoke(cli_mcp.mcp, ["serve", "--transport", "http", "--port", "9999"])

    assert result.exit_code == 0, result.output
    token = serve_env["token"]
    assert len(token) >= 32
    assert serve_env["uvicorn"] == (("asgi-app", token), "127.0.0.1", 9999)
    assert serve_env["server"].http_host == "127.0.0.1"


def test_serve_http_uses_the_token_from_the_environment(
    serve_env: dict[str, Any], monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setenv("MY_TOKEN", "  chosen-value  ")
    result = CliRunner().invoke(
        cli_mcp.mcp, ["serve", "--transport", "http", "--token-env", "MY_TOKEN"]
    )

    assert result.exit_code == 0, result.output
    assert serve_env["token"] == "chosen-value"  # noqa: S105


def test_serve_refuses_a_public_bind_without_a_chosen_token(serve_env: dict[str, Any]) -> None:
    result = CliRunner().invoke(cli_mcp.mcp, ["serve", "--transport", "http", "--host", "0.0.0.0"])  # noqa: S104

    assert result.exit_code == 1
    assert "uvicorn" not in serve_env
    assert "token" not in serve_env


def test_serve_without_the_mcp_extra_exits_1(
    serve_env: dict[str, Any], monkeypatch: pytest.MonkeyPatch
) -> None:
    def _missing(registry: Any) -> Any:
        raise ImportError("install agent-forge[mcp]")

    monkeypatch.setattr("agent_forge.mcp_server.build_server", _missing)

    result = CliRunner().invoke(cli_mcp.mcp, ["serve"])

    assert result.exit_code == 1
    assert serve_env["server"].stdio_runs == 0
