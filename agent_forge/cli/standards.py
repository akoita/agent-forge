"""`agent-forge skills`, `plugins` and `hooks`: list and validate what a run loads."""

from __future__ import annotations

import json
import sys
from typing import Any

import click
from rich.table import Table

from agent_forge.cli._console import console, err_console

_repo_option = click.option(
    "--repo",
    default=".",
    type=click.Path(exists=True, file_okay=False),
    help="Project folder.",
)
_format_option = click.option(
    "--output-format",
    default="text",
    type=click.Choice(["text", "json"], case_sensitive=False),
    help="Output format.",
)


def _inventory(repo: str) -> dict[str, Any]:
    from agent_forge.config import load_config
    from agent_forge.plugins.inventory import build_inventory

    return build_inventory(load_config(), repo)


def _print_extras(inventory: dict[str, Any], kind: str) -> None:
    for item in inventory["blocked"]:
        if item["kind"] == kind:
            console.print(
                f"[yellow]Not loaded:[/yellow] {item['path']} is in the project. "
                f"Set {item['allow']} in ~/.agent-forge/config.toml to allow it."
            )
    for note in inventory["warnings"]:
        err_console.print(f"[dim]! {note}[/dim]")


def _emit(rows: list[dict[str, Any]], output_format: str) -> bool:
    if output_format.lower() == "json":
        click.echo(json.dumps(rows, indent=2))
        return True
    return False


@click.group("skills")
def skills_group() -> None:
    """List and validate Agent Skills (agentskills.io)."""


@skills_group.command("list")
@_repo_option
@_format_option
def skills_list(repo: str, output_format: str) -> None:
    """List the skills a run in this folder can load."""
    inventory = _inventory(repo)
    if _emit(inventory["skills"], output_format):
        return
    if not inventory["skills"]:
        console.print("[dim]No skills found.[/dim]")
    else:
        table = Table(title="Skills")
        table.add_column("Skill", style="cyan")
        table.add_column("From")
        table.add_column("Description")
        for skill in inventory["skills"]:
            origin = f"plugin {skill['plugin']}" if skill["plugin"] else skill["scope"]
            table.add_row(skill["name"], origin, skill["description"][:90])
        console.print(table)
    _print_extras(inventory, "skill")


@skills_group.command("validate")
@click.argument("folder", type=click.Path(exists=True))
def skills_validate(folder: str) -> None:
    """Check a skill folder against the Agent Skills specification."""
    from agent_forge.skills.loader import validate_skill

    problems = validate_skill(folder)
    for problem in problems:
        err_console.print(f"[red]✗[/red] {problem}")
    if problems:
        sys.exit(1)
    console.print(f"[green]✓[/green] {folder} follows the Agent Skills specification.")


@click.group("plugins")
def plugins_group() -> None:
    """List and validate plugin packages (agent-plugins.org)."""


@plugins_group.command("list")
@_repo_option
@_format_option
def plugins_list(repo: str, output_format: str) -> None:
    """List the plugins a run in this folder loads."""
    inventory = _inventory(repo)
    if _emit(inventory["plugins"], output_format):
        return
    if not inventory["plugins"]:
        console.print(
            "[dim]No plugins found. Put a plugin folder in ~/.agent-forge/plugins/.[/dim]"
        )
    else:
        table = Table(title="Plugins")
        table.add_column("Plugin", style="cyan")
        table.add_column("Version")
        table.add_column("Skills", justify="right")
        table.add_column("MCP servers", justify="right")
        table.add_column("Hooks", justify="right")
        table.add_column("Location")
        for plugin in inventory["plugins"]:
            name = plugin["name"] + ("" if plugin["enabled"] else " (disabled)")
            table.add_row(
                name,
                plugin["version"],
                str(len(plugin["skills"])),
                str(len(plugin["mcpServers"])),
                str(plugin["hooks"]),
                plugin["location"],
            )
        console.print(table)
    _print_extras(inventory, "plugin")


@plugins_group.command("validate")
@click.argument("folder", type=click.Path(exists=True, file_okay=False))
def plugins_validate(folder: str) -> None:
    """Check a plugin folder against the Agent Plugins specification."""
    from agent_forge.plugins.loader import load_plugin
    from agent_forge.plugins.manifest import PluginManifestError

    try:
        plugin = load_plugin(folder)
    except PluginManifestError as exc:
        err_console.print(f"[red]✗[/red] {folder}: rejected, {exc}")
        sys.exit(1)
    for note in plugin.notes:
        err_console.print(f"[yellow]![/yellow] {note}")
    console.print(
        f"[green]✓[/green] {plugin.name} ({plugin.layout}): {len(plugin.skills)} skills, "
        f"{len(plugin.mcp_servers)} MCP servers, {len(plugin.hooks)} hooks."
    )
    if plugin.notes:
        sys.exit(1)


@click.group("hooks")
def hooks_group() -> None:
    """List the lifecycle hooks a run uses."""


@hooks_group.command("list")
@_repo_option
@_format_option
def hooks_list(repo: str, output_format: str) -> None:
    """List active hooks and where each one is configured."""
    inventory = _inventory(repo)
    if _emit(inventory["hooks"], output_format):
        return
    if not inventory["hooks"]:
        console.print("[dim]No hooks are active.[/dim]")
    else:
        table = Table(title="Hooks")
        table.add_column("Event", style="cyan")
        table.add_column("Matcher")
        table.add_column("Runs")
        table.add_column("From")
        for hook in inventory["hooks"]:
            table.add_row(
                hook["standardEvent"], hook["matcher"] or "*", hook["command"], hook["source"]
            )
        console.print(table)
    _print_extras(inventory, "hooks")
