"""`agent-forge held`: new files that a command left and that wait for your answer."""

from __future__ import annotations

from pathlib import Path

import click


@click.group("held", invoke_without_command=True)
@click.pass_context
def held_group(ctx: click.Context) -> None:
    """New editor settings, hooks and plugins held outside your projects.

    Without a subcommand, list them.
    """
    if ctx.invoked_subcommand is None:
        ctx.invoke(held_list)


@held_group.command("list")
def held_list() -> None:
    """List what waits for an answer, in every project."""
    from agent_forge.held_files import list_held
    from agent_forge.visible_text import one_line

    waiting = list_held()
    if not waiting:
        click.echo("Nothing is held.")
        return
    for held in waiting:
        click.echo(f"{held.id}  {one_line(held.project)}")
        for path in held.paths[:20]:
            click.echo(f"    {one_line(path)}")
        if len(held.paths) > 20:
            click.echo(f"    and {len(held.paths) - 20} more")
    click.echo("See the content: agent-forge held show <id>. Then keep or remove <id>.")


@held_group.command("show")
@click.argument("held_id")
def held_show(held_id: str) -> None:
    """Show the files of HELD_ID with their content."""
    from agent_forge.agent.new_protected_files import question_lines
    from agent_forge.held_files import HeldFilesError, describe, find_held

    try:
        click.echo("\n".join(question_lines(describe(find_held(held_id)))))
    except HeldFilesError as exc:
        raise click.ClickException(str(exc)) from exc


@held_group.command("keep")
@click.argument("held_id")
@click.option(
    "--into",
    type=click.Path(exists=True, file_okay=False, path_type=Path),
    default=None,
    help="Put them in this folder instead of the project they came from.",
)
def held_keep(held_id: str, into: Path | None) -> None:
    """Put the files of HELD_ID back in the project, as they were."""
    from agent_forge.held_files import HeldFilesError, find_held
    from agent_forge.protected_files import answer

    try:
        kept = answer(find_held(held_id), keep=True, into=into)
    except HeldFilesError as exc:
        raise click.ClickException(str(exc)) from exc
    click.echo(f"Put back {len(kept)} file{'' if len(kept) == 1 else 's'}.")


@held_group.command("remove")
@click.argument("held_id")
@click.option("--yes", is_flag=True, help="Do not ask first.")
def held_remove(held_id: str, *, yes: bool) -> None:
    """Delete the files of HELD_ID for good."""
    from agent_forge.held_files import HeldFilesError, find_held
    from agent_forge.protected_files import answer

    try:
        held = find_held(held_id)
        if not yes:
            commits = " This also deletes the commits in it." if held.has_repository else ""
            click.confirm(f"Delete {len(held.paths)} held file(s) for good?{commits}", abort=True)
        answer(held, keep=False)
    except HeldFilesError as exc:
        raise click.ClickException(str(exc)) from exc
    click.echo("Removed.")
