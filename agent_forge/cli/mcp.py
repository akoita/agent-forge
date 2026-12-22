"""`agent-forge mcp`: list, inspect and serve MCP."""

from __future__ import annotations

import asyncio
import json
import os
import sys
from pathlib import Path
from typing import Any

import click
from rich.table import Table

from agent_forge.cli._console import console, err_console
from agent_forge.cli._extras import missing_extra_message
from agent_forge.config import load_config

# ---------------------------------------------------------------------------
# mcp
# ---------------------------------------------------------------------------


@click.group()
def mcp() -> None:
    """Inspect the MCP servers in agent-forge.toml, or serve verified runs over MCP."""


@mcp.command("list")
def mcp_list() -> None:
    """List configured external MCP servers."""
    cfg = load_config()
    if not cfg.mcp.servers:
        console.print("[dim]No MCP servers configured.[/dim]")
        return
    table = Table(title="Configured MCP Servers")
    table.add_column("Name", style="cyan")
    table.add_column("Transport")
    table.add_column("Enabled", justify="center")
    table.add_column("Approval")
    table.add_column("Endpoint / Command")
    for name, srv in sorted(cfg.mcp.servers.items()):
        endpoint = (
            srv.url if srv.transport == "http" else " ".join([srv.command, *srv.args]).strip()
        )
        table.add_row(
            name,
            srv.transport,
            "yes" if (cfg.mcp.enabled and srv.enabled) else "no",
            srv.approval_mode,
            endpoint or "-",
        )
    console.print(table)


async def _inspect_mcp_servers(server_name: str | None) -> dict[str, Any]:
    from agent_forge.config import MCPSettings
    from agent_forge.tools.mcp import MCPClientManager

    cfg = load_config()
    if server_name is not None:
        if server_name not in cfg.mcp.servers:
            msg = f"Unknown MCP server: {server_name}"
            raise KeyError(msg)
        selected = MCPSettings(enabled=True, servers={server_name: cfg.mcp.servers[server_name]})
    else:
        selected = cfg.mcp

    manager = MCPClientManager.from_settings(selected)
    async with manager:
        statuses = manager.statuses()
        server_rows = [
            {
                "name": st.name,
                "transport": st.transport,
                "connected": st.connected,
                "protocol_version": st.protocol_version,
                "tool_count": st.tool_count,
                "circuit_state": st.circuit_state,
                "error": st.error,
                "tools": [
                    {
                        "name": desc.registered_name,
                        "remote_name": desc.remote_name,
                        "read_only_hint": desc.annotations.read_only,
                        "destructive_hint": desc.annotations.destructive,
                    }
                    for desc in manager.clients[st.name].tools
                ],
            }
            for st in statuses
        ]
    return {"mcp_enabled": cfg.mcp.enabled, "servers": server_rows}


@mcp.command("inspect")
@click.argument("server_name", required=False)
@click.option(
    "--output-format",
    "output_format",
    default="text",
    type=click.Choice(["text", "json"], case_sensitive=False),
    show_default=True,
)
def mcp_inspect(server_name: str | None, output_format: str) -> None:
    """Connect to configured MCP servers and report discovered tools and health."""
    try:
        payload = asyncio.run(_inspect_mcp_servers(server_name))
    except KeyError as exc:
        err_console.print(f"[red]{exc}[/red]")
        sys.exit(1)

    if output_format.lower() == "json":
        click.echo(json.dumps(payload, indent=2))
        return

    servers = payload["servers"]
    if not servers:
        console.print("[dim]No enabled MCP servers to inspect.[/dim]")
        return
    for srv in servers:
        state_badge = "[green]connected[/green]" if srv["connected"] else "[red]error[/red]"
        version = f", MCP {srv['protocol_version']}" if srv.get("protocol_version") else ""
        console.print(f"[bold]{srv['name']}[/bold] ({srv['transport']}{version}) — {state_badge}")
        if srv["error"]:
            console.print(f"  [red]error:[/red] {srv['error']}")
        for tool in srv["tools"]:
            console.print(
                f"  - [cyan]{tool['name']}[/cyan] (remote: {tool['remote_name']}, "
                f"read_only={tool['read_only_hint']}, destructive={tool['destructive_hint']})"
            )


@mcp.command("serve")
@click.option(
    "--transport",
    type=click.Choice(["stdio", "http"], case_sensitive=False),
    default="stdio",
    show_default=True,
)
@click.option("--host", default="127.0.0.1", show_default=True, help="HTTP bind address.")
@click.option("--port", default=8765, show_default=True, type=int, help="HTTP port.")
@click.option(
    "--token-env",
    default="AGENT_FORGE_MCP_SERVE_TOKEN",
    show_default=True,
    help="Env var holding the bearer token HTTP clients must send.",
)
@click.option(
    "--allow-repo",
    "allow_repos",
    multiple=True,
    type=click.Path(exists=True, file_okay=False, path_type=Path),
    help="Folder whose repositories callers may use (repeatable; default: current folder).",
)
@click.option("--max-concurrent", default=2, show_default=True, type=click.IntRange(1, 16))
@click.option("--provider", default=None, help="LLM provider for runs (default: config).")
@click.option("--model", default=None, help="Model for runs (default: config).")
def mcp_serve(
    transport: str,
    host: str,
    port: int,
    token_env: str,
    allow_repos: tuple[Path, ...],
    max_concurrent: int,
    provider: str | None,
    model: str | None,
) -> None:
    """Expose verified runs as MCP tools for other agents and IDEs.

    Tools: start_verified_run, get_run_status, get_run_result, cancel_run.
    HTTP binds to loopback and requires a bearer token; stdio inherits the
    caller's trust. Runs use your config's budgets and approval policy, with
    "prompt" treated as "deny" because no one is there to answer.
    """
    import secrets as _secrets

    from agent_forge.config import load_config
    from agent_forge.mcp_server import RunRegistry, bearer_guard, build_server, is_loopback
    from agent_forge.sdk import Agent

    cfg = load_config()
    approval = "deny" if cfg.agent.approval_mode == "prompt" else cfg.agent.approval_mode

    ceiling = cfg.agent.max_cost_usd

    def _agent(options: dict[str, Any]) -> Agent:
        # A caller may lower the spend cap, never raise it above the server's.
        if ceiling is not None and options.get("max_cost_usd", ceiling) > ceiling:
            options["max_cost_usd"] = ceiling
        return Agent(provider=provider, model=model, config=cfg, approval_mode=approval, **options)

    roots = list(allow_repos) or [Path.cwd()]
    registry = RunRegistry(_agent, allowed_roots=roots, max_concurrent=max_concurrent)
    try:
        server = build_server(registry)
    except ImportError as exc:
        cause = exc.__cause__ if isinstance(exc.__cause__, ImportError) else exc
        err_console.print(missing_extra_message("agent-forge mcp serve", "mcp", cause))
        sys.exit(1)

    if transport.lower() == "stdio":
        asyncio.run(server.run_stdio_async())
        return

    token = os.environ.get(token_env, "").strip()
    if not is_loopback(host) and not token:
        err_console.print(f"[red]Binding {host} needs a token you choose: set {token_env}.[/red]")
        sys.exit(1)
    if not token:
        token = _secrets.token_urlsafe(32)
        err_console.print(f"Bearer token for this session (set {token_env} to choose one):")
        err_console.print(token, markup=False)
    import uvicorn

    app = bearer_guard(server.streamable_http_app(host=host), token)
    err_console.print(
        f"Serving MCP on http://{host}:{port}/mcp (roots: {', '.join(map(str, roots))})"
    )
    uvicorn.run(app, host=host, port=port, log_level="warning")
