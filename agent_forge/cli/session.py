"""`agent-forge session`: list, show, compact and delete chat sessions."""

from __future__ import annotations

import json
import sys
from pathlib import Path
from typing import Any

import click
from rich.panel import Panel
from rich.table import Table

from agent_forge.cli._console import console, err_console
from agent_forge.config import load_config


@click.group("session")
def session_group() -> None:
    """Inspect, compact, and manage durable multi-turn development sessions."""


def _serialize_session_summary(item: Any) -> dict[str, Any]:
    return {
        "id": item.id,
        "repo_path": item.repo_path,
        "title": item.title,
        "provider": item.provider,
        "model": item.model,
        "turns": item.turn_count,
        "messages": item.message_count,
        "total_tokens": item.total_tokens.total_tokens,
        "created_at": item.created_at.isoformat(),
        "updated_at": item.updated_at.isoformat(),
    }


@session_group.command("list")
@click.option(
    "--repo",
    default=None,
    type=click.Path(exists=True, file_okay=False),
    help="Filter sessions by repository path.",
)
@click.option("--limit", default=None, type=int, help="Maximum number of sessions to show.")
@click.option(
    "--sessions-dir",
    type=click.Path(file_okay=False, path_type=Path),
    default=None,
    help="Directory holding stored sessions.",
)
@click.option(
    "--output-format",
    default="text",
    type=click.Choice(["text", "json"], case_sensitive=False),
    help="Output format.",
)
@click.option(
    "--all",
    "show_all",
    is_flag=True,
    default=False,
    help="Include sessions that never ran a turn (for example idle IDE sessions).",
)
def session_list(
    repo: str | None,
    limit: int | None,
    sessions_dir: Path | None,
    output_format: str,
    show_all: bool,
) -> None:
    """List saved interactive and ACP development sessions."""
    from agent_forge.agent.session import SessionStore

    store = SessionStore(base_dir=sessions_dir)
    summaries = store.list_sessions(repo_path=repo)
    hidden = 0
    # JSON output stays complete for scripts; the table hides idle sessions.
    if not show_all and output_format.lower() != "json":
        kept = [s for s in summaries if s.turn_count > 0]
        hidden = len(summaries) - len(kept)
        summaries = kept
    if limit is not None:
        summaries = summaries[:limit]
    if output_format.lower() == "json":
        click.echo(json.dumps([_serialize_session_summary(s) for s in summaries], indent=2))
        return

    if not summaries:
        console.print("[dim]No stored sessions found.[/dim]")
        if hidden:
            console.print(f"[dim]{hidden} empty session(s) hidden; pass --all to show.[/dim]")
        return

    table = Table(title="Development Sessions")
    table.add_column("ID", style="bold")
    table.add_column("Title")
    table.add_column("Model")
    table.add_column("Turns", justify="right")
    table.add_column("Tokens", justify="right")
    table.add_column("Updated")
    for s in summaries:
        table.add_row(
            s.id,
            (s.title[:36] + "...") if len(s.title) > 39 else (s.title or "(empty)"),
            f"{s.provider}/{s.model}",
            str(s.turn_count),
            f"{s.total_tokens.total_tokens:,}",
            s.updated_at.strftime("%Y-%m-%d %H:%M"),
        )
    console.print(table)
    if hidden:
        console.print(f"[dim]{hidden} empty session(s) hidden; pass --all to show.[/dim]")


@session_group.command("show")
@click.argument("session_id")
@click.option(
    "--sessions-dir",
    type=click.Path(file_okay=False, path_type=Path),
    default=None,
    help="Directory holding stored sessions.",
)
@click.option(
    "--output-format",
    default="text",
    type=click.Choice(["text", "json"], case_sensitive=False),
    help="Output format.",
)
def session_show(session_id: str, sessions_dir: Path | None, output_format: str) -> None:
    """Show metadata, turns, and context budget stats for a stored session."""
    from agent_forge.agent.session import SessionStore

    store = SessionStore(base_dir=sessions_dir)
    try:
        dev_session = store.load(session_id)
    except (FileNotFoundError, ValueError) as exc:
        err_console.print(f"[red]{exc}[/red]")
        sys.exit(1)

    engine = dev_session.build_context_engine()
    stats = engine.stats_dict()
    if output_format.lower() == "json":
        payload = {
            **_serialize_session_summary(dev_session.to_summary()),
            "turns_detail": [t.to_dict() for t in dev_session.turns],
            "context_stats": stats,
        }
        click.echo(json.dumps(payload, indent=2))
        return

    table = Table(show_header=False, padding=(0, 2))
    table.add_column("Key", style="bold")
    table.add_column("Value")
    table.add_row("Session ID", dev_session.id)
    table.add_row("Repo", dev_session.repo_path)
    table.add_row("Model", f"{dev_session.provider}/{dev_session.model}")
    table.add_row("Turns", str(len(dev_session.turns)))
    table.add_row("Messages", str(len(dev_session.messages)))
    table.add_row("Compactions", str(stats["compactions"]))
    table.add_row("Working Set Files", str(len(stats["working_set_files"])))
    table.add_row("Total Tokens", f"{dev_session.total_tokens.total_tokens:,}")
    console.print(Panel(table, title=f"Session {dev_session.id}"))


@session_group.command("compact")
@click.argument("session_id")
@click.option(
    "--keep-recent",
    default=None,
    type=int,
    help="Recent turns to keep uncompacted (default: context policy keep_recent_turns).",
)
@click.option(
    "--sessions-dir",
    type=click.Path(file_okay=False, path_type=Path),
    default=None,
    help="Directory holding stored sessions.",
)
@click.option(
    "--output-format",
    default="text",
    type=click.Choice(["text", "json"], case_sensitive=False),
    help="Output format.",
)
def session_compact(
    session_id: str,
    keep_recent: int | None,
    sessions_dir: Path | None,
    output_format: str,
) -> None:
    """Compact an existing stored session offline and persist the snapshot."""
    from agent_forge.agent.chat import ChatSessionRuntime
    from agent_forge.agent.session import SessionStore

    store = SessionStore(base_dir=sessions_dir)
    try:
        dev_session = store.load(session_id)
    except (FileNotFoundError, ValueError) as exc:
        err_console.print(f"[red]{exc}[/red]")
        sys.exit(1)

    cfg = load_config()
    runtime = ChatSessionRuntime(cfg, dev_session, store, approval_mode=dev_session.approval_mode)
    assembly = runtime.compact(keep_recent_turns=keep_recent)
    payload = {
        "session_id": dev_session.id,
        "compaction_epoch": assembly.compaction_epoch,
        "raw_prompt_tokens": assembly.raw_prompt_tokens,
        "assembled_prompt_tokens": assembly.assembled_prompt_tokens,
        "tokens_saved": assembly.tokens_saved,
    }
    if output_format.lower() == "json":
        click.echo(json.dumps(payload, indent=2))
        return
    console.print(
        f"[green]Compacted {dev_session.id}[/green] (epoch {assembly.compaction_epoch}): "
        f"{assembly.raw_prompt_tokens:,} -> {assembly.assembled_prompt_tokens:,} tokens "
        f"(saved {assembly.tokens_saved:,})."
    )


@session_group.command("delete")
@click.argument("session_id")
@click.option(
    "--sessions-dir",
    type=click.Path(file_okay=False, path_type=Path),
    default=None,
    help="Directory holding stored sessions.",
)
@click.option(
    "--output-format",
    default="text",
    type=click.Choice(["text", "json"], case_sensitive=False),
    help="Output format.",
)
def session_delete(session_id: str, sessions_dir: Path | None, output_format: str) -> None:
    """Delete a stored development session from disk."""
    from agent_forge.agent.session import SessionStore

    store = SessionStore(base_dir=sessions_dir)
    try:
        deleted = store.delete(session_id)
    except ValueError as exc:
        err_console.print(f"[red]{exc}[/red]")
        sys.exit(1)

    if output_format.lower() == "json":
        click.echo(json.dumps({"session_id": session_id, "deleted": deleted}, indent=2))
    elif deleted:
        console.print(f"[green]Deleted session {session_id}[/green]")
    else:
        err_console.print(f"[red]Session not found:[/red] {session_id}")
    if not deleted:
        sys.exit(1)
