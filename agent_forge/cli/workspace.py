"""Local setup commands: doctor, config, serve, extensions, worktrees."""

from __future__ import annotations

import asyncio
import sys
from pathlib import Path
from typing import Any

import click
from rich.json import JSON
from rich.panel import Panel
from rich.table import Table

from agent_forge.cli._console import console, err_console
from agent_forge.cli.studio import _REPO_STUDIO_APP
from agent_forge.config import load_config

# ---------------------------------------------------------------------------
# list
# ---------------------------------------------------------------------------


@click.command()
def doctor() -> None:
    """Check that this machine has what a real run needs, and say how to fix gaps."""
    from agent_forge.doctor import run_checks

    cfg = load_config()
    checks = run_checks(cfg, studio_app=_REPO_STUDIO_APP)
    marks = {"ok": "[green]✓[/green]", "missing": "[red]✗[/red]", "optional": "[yellow]![/yellow]"}
    for check in checks:
        console.print(f"{marks[check.status]} [bold]{check.name}[/bold]: {check.detail}")
        if check.hint and check.status != "ok":
            console.print(f"    {check.hint}")
    if any(check.status == "missing" for check in checks):
        console.print("\n[red]Fix the ✗ lines above before a real run.[/red]")
        sys.exit(1)
    console.print("\n[green]Ready.[/green] Try the quick start in README.md.")


# ---------------------------------------------------------------------------
# config
# ---------------------------------------------------------------------------


@click.command()
def config() -> None:
    """Show the resolved configuration."""
    cfg = load_config()
    console.print(
        Panel(
            JSON(cfg.model_dump_json(indent=2)),
            title="[bold]Resolved Configuration",
            border_style="blue",
        )
    )


# ---------------------------------------------------------------------------
# serve
# ---------------------------------------------------------------------------


@click.command()
@click.option("--host", default=None, help="Bind host override.")
@click.option("--port", default=None, type=int, help="Bind port override.")
@click.option(
    "--service-root",
    type=click.Path(file_okay=False, path_type=Path),
    default=None,
    help="Override the hosted service root directory.",
)
@click.option(
    "--persona",
    default=None,
    help="Agent profile to bind this instance to (multi-instance mode).",
)
@click.option(
    "--instance-id",
    default=None,
    help="Unique instance ID for workspace isolation (multi-instance mode).",
)
def serve(
    host: str | None,
    port: int | None,
    service_root: Path | None,
    persona: str | None,
    instance_id: str | None,
) -> None:
    """Run the hosted FastAPI service."""
    try:
        import uvicorn

        from agent_forge.service import create_app
    except ImportError:
        err_console.print(
            "[red]Hosted service dependencies missing.[/red] "
            "Install with: pip install 'agent-forge\\[service]'"
        )
        sys.exit(1)

    cli_overrides: dict[str, Any] = {}
    if host is not None:
        cli_overrides["service.host"] = host
    if port is not None:
        cli_overrides["service.port"] = port
    if service_root is not None:
        cli_overrides["service.root_dir"] = str(service_root)

    cfg = load_config(cli_overrides=cli_overrides or None)

    try:
        app = create_app(
            service_root=Path(cfg.service.root_dir).expanduser(),
            config=cfg,
            instance_id=instance_id,
            persona=persona,
        )
    except (ImportError, RuntimeError) as exc:
        from rich.markup import escape

        err_console.print(f"[red]Hosted service unavailable:[/red] {escape(str(exc))}")
        sys.exit(1)

    uvicorn.run(app, host=cfg.service.host, port=cfg.service.port)


# ---------------------------------------------------------------------------
# extensions
# ---------------------------------------------------------------------------


@click.group()
def extensions() -> None:
    """Manage Agent Forge extensions."""


@extensions.command("list")
def extensions_list() -> None:
    """List installed Agent Forge extensions."""
    from agent_forge.extensions.discovery import (
        discover_extension_profile_dirs,
        discover_extension_workflow_dirs,
        discover_extensions,
    )
    from agent_forge.tools.plugins import discover_tool_plugins

    exts = discover_extensions()

    # Also discover standalone profile/workflow dirs and tool plugins for
    # extensions that only register profiles, workflows, or tools (no metadata).
    profile_dirs = discover_extension_profile_dirs()
    workflow_dirs = discover_extension_workflow_dirs()
    tool_plugins = discover_tool_plugins()

    if not exts and not profile_dirs and not workflow_dirs and not tool_plugins:
        console.print("[dim]No extensions installed.[/dim]")
        return

    table = Table(title="Installed Extensions")
    table.add_column("Extension", style="cyan")
    table.add_column("Version", justify="center")
    table.add_column("Profiles", style="green")
    table.add_column("Tools", style="yellow")
    table.add_column("Prompts", style="magenta")
    table.add_column("Workflows", style="blue")
    table.add_column("Description")

    for ext in exts:
        table.add_row(
            ext.name,
            ext.version or "—",
            ", ".join(ext.profiles) if ext.profiles else "—",
            ", ".join(ext.tools) if ext.tools else "—",
            ", ".join(ext.prompts) if ext.prompts else "—",
            ", ".join(ext.workflows) if ext.workflows else "—",
            ext.description or "—",
        )

    # Show orphan profile dirs (registered via agent_forge.profiles but
    # not via agent_forge.extensions).
    known_names = {ext.name for ext in exts}
    for pdir in profile_dirs:
        if pdir.name not in known_names:
            table.add_row(
                f"(profiles: {pdir.name})",
                "—",
                str(pdir),
                "—",
                "—",
                "—",
                "Profile directory (no extension metadata)",
            )

    # Show orphan workflow dirs.
    for wdir in workflow_dirs:
        if wdir.name not in known_names:
            workflows = [f.stem for f in sorted(wdir.iterdir()) if f.suffix == ".md"]
            table.add_row(
                f"(workflows: {wdir.name})",
                "—",
                "—",
                "—",
                "—",
                ", ".join(workflows) if workflows else str(wdir),
                "Workflow directory (no extension metadata)",
            )

    # Show orphan tool plugins.
    known_tools: set[str] = set()
    for ext in exts:
        known_tools.update(ext.tools)
    for tp in tool_plugins:
        if tp.name not in known_tools:
            table.add_row(
                f"(tool: {tp.name})",
                "—",
                "—",
                tp.name,
                "—",
                "—",
                f"Tool plugin ({tp.value})",
            )

    console.print(table)


# ---------------------------------------------------------------------------
# init-extension
# ---------------------------------------------------------------------------


@click.command("init-extension")
@click.argument("name")
@click.option(
    "--target-dir",
    type=click.Path(file_okay=False, path_type=Path),
    default=None,
    help="Parent directory to create the project in (defaults to cwd).",
)
def init_extension(name: str, target_dir: Path | None) -> None:
    """Scaffold a new Agent Forge extension project.

    Creates a canonical extension project structure with pre-configured
    entry points, a sample profile, and a sample tool.
    """
    from agent_forge.extensions.scaffolding import ScaffoldError, scaffold_extension

    try:
        project_path = scaffold_extension(name, target_dir=target_dir)
    except ScaffoldError as exc:
        err_console.print(f"[red]{exc}[/red]")
        sys.exit(1)

    console.print(f"[green]✓[/green] Extension project created at [bold]{project_path}[/bold]")
    console.print()
    console.print("Next steps:")
    console.print(f"  cd {project_path.name}")
    console.print("  pip install -e '.[dev]'")
    console.print("  pytest")
    console.print("  agent-forge extensions list")


# ---------------------------------------------------------------------------
# worktrees
# ---------------------------------------------------------------------------


def _build_cli_worktree_manager(repo: str) -> tuple[Any, Any]:
    from agent_forge.orchestration.worktree import WorktreeError, WorktreeManager

    cfg = load_config()
    try:
        manager = WorktreeManager(
            repo,
            worktrees_root=cfg.queue.worktree_root or None,
            branch_prefix=cfg.queue.worktree_branch_prefix,
        )
    except WorktreeError as exc:
        err_console.print(f"[red]{exc}[/red]")
        sys.exit(1)
    return manager, cfg


@click.group()
def worktrees() -> None:
    """Inspect, clean up, and integrate isolated run worktrees."""


@worktrees.command("list")
@click.option("--repo", default=".", show_default=True, help="Path to Git repository.")
def worktrees_list(repo: str) -> None:
    """List Git worktrees associated with this repository."""
    manager, _cfg = _build_cli_worktree_manager(repo)
    items = asyncio.run(manager.list_worktrees())
    table = Table(title="Git Worktrees")
    table.add_column("Path", style="cyan")
    table.add_column("Branch", style="green")
    table.add_column("HEAD")
    table.add_column("Managed", justify="center")
    table.add_column("Run ID")
    for item in items:
        table.add_row(
            str(item.path),
            item.branch or "(detached)",
            item.head[:10] if item.head else "-",
            "yes" if item.managed else "no",
            item.run_id or "-",
        )
    console.print(table)


@worktrees.command("cleanup")
@click.option("--repo", default=".", show_default=True, help="Path to Git repository.")
@click.option("--keep-branches", is_flag=True, help="Preserve unmerged run branches.")
def worktrees_cleanup(repo: str, keep_branches: bool) -> None:
    """Remove orphan worktrees and stale run branches."""
    manager, _cfg = _build_cli_worktree_manager(repo)
    cleaned = asyncio.run(manager.cleanup_orphans(remove_branches=not keep_branches))
    if not cleaned:
        console.print("[dim]No orphan worktrees found.[/dim]")
        return
    for entry in cleaned:
        console.print(f"[green]Removed:[/green] {entry}")


@worktrees.command("integrate")
@click.argument("target_ref")
@click.option("--repo", default=".", show_default=True, help="Path to Git repository.")
@click.option("--target", default=None, help="Destination branch (defaults to current HEAD).")
@click.option(
    "--strategy",
    type=click.Choice(["merge", "rebase"], case_sensitive=False),
    default=None,
    help="Git integration strategy (merge or rebase).",
)
@click.option("--keep-branch", is_flag=True, help="Keep the run branch after integration.")
def worktrees_integrate(
    target_ref: str,
    repo: str,
    target: str | None,
    strategy: str | None,
    keep_branch: bool,
) -> None:
    """Integrate a completed run branch or run ID into the target branch."""
    manager, cfg = _build_cli_worktree_manager(repo)
    chosen_strategy = (strategy or cfg.queue.merge_strategy).lower()
    branch = (
        target_ref
        if "/" in target_ref or manager._branch_exists_sync(target_ref)
        else f"{manager.branch_prefix}/{target_ref}"
    )
    run_id = target_ref.removeprefix(f"{manager.branch_prefix}/")
    result = asyncio.run(
        manager.integrate_branch(
            branch,
            run_id=run_id,
            target_branch=target,
            strategy=chosen_strategy,
            delete_branch_on_success=not keep_branch,
        )
    )
    if result.status == "merged":
        console.print(
            f"[green]Integrated[/green] {result.branch} -> {result.target_branch} "
            f"({result.merged_revision})"
        )
        return
    if result.status == "no_changes":
        console.print(f"[yellow]No changes[/yellow] on {result.branch} to integrate.")
        return
    if result.status == "conflict":
        err_console.print(
            f"[red]Conflict[/red] integrating {result.branch} into {result.target_branch}: "
            f"{', '.join(result.conflicted_files) or result.detail}"
        )
        sys.exit(1)
    err_console.print(f"[red]Integration failed:[/red] {result.detail}")
    sys.exit(1)
