"""`agent-forge merged`: the changes made with Agent Forge that reached the main branch."""

from __future__ import annotations

import json
from datetime import datetime
from pathlib import Path

import click

_KIND = {"session": "chat", "thread": "thread"}


@click.command()
@click.option(
    "--repo",
    default=".",
    type=click.Path(exists=True, file_okay=False),
    help="Repository directory.",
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
def merged(repo: str, sessions_dir: Path | None, output_format: str) -> None:
    """Count and list the changes made here that are on the main branch.

    Read from this computer only: nothing is sent, and the remote is not asked.
    """
    from agent_forge.agent.session import SessionStore
    from agent_forge.merged_changes import merged_changes
    from agent_forge.visible_text import one_line

    found = merged_changes(repo, session_store=SessionStore(sessions_dir))
    if output_format.lower() == "json":
        click.echo(json.dumps(found.to_json(), indent=2))
        return
    count = len(found.changes)
    if count:
        what, verb = ("change", "is") if count == 1 else ("changes", "are")
        click.echo(f"{count} {what} made with Agent Forge {verb} on {found.branch}:")
    elif found.branch:
        click.echo(f"No merged changes yet. A change counts once it is on {found.branch}.")
    for change in found.changes:
        day = datetime.fromisoformat(change.date).astimezone().date()
        title = one_line(" ".join(change.title.split()))
        click.echo(f"  {day}  {change.commit[:7]}  {_KIND[change.kind]:<6}  {title}")
    if found.not_pulled:
        noun = "pull request was" if found.not_pulled == 1 else "pull requests were"
        click.echo(f"{found.not_pulled} more {noun} merged. Pull {found.branch} to count them.")
    if found.note:
        click.echo(found.note)
