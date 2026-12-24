"""Ask about one request in the terminal, with the answers Studio's card offers."""

from __future__ import annotations

import asyncio
import sys
from typing import TYPE_CHECKING

import click

from agent_forge.agent.access import AccessAnswer, can_remember, shell_command
from agent_forge.agent.approvals import CONNECTION_CHANGE_CATEGORY, suggest_command_pattern
from agent_forge.visible_text import one_line, quoted_lines, visible_text

if TYPE_CHECKING:
    from collections.abc import Awaitable, Callable

    from agent_forge.agent.approvals import ApprovalRequest


def terminal_asker() -> Callable[[ApprovalRequest], Awaitable[AccessAnswer]] | None:
    """The function that asks here, or ``None`` when no person is at the terminal."""
    return ask_in_terminal if sys.stdin.isatty() else None


def terminal_wait_asker() -> Callable[[int], Awaitable[bool]] | None:
    """Asks whether to wait for running threads, or ``None`` with no person to ask."""
    return _ask_to_wait if sys.stdin.isatty() else None


async def _ask_to_wait(count: int) -> bool:
    threads = "1 thread is" if count == 1 else f"{count} threads are"
    question = f"{threads} still running. Wait? No stops the work"
    return await asyncio.to_thread(click.confirm, question, default=True, err=True)


async def ask_in_terminal(request: ApprovalRequest) -> AccessAnswer:
    """Show *request* and read yes, no, or "always" for its kind or command."""
    return await asyncio.to_thread(_ask, request)


def _show(request: ApprovalRequest) -> None:
    """Print what the agent wants. Its text cannot hide or imitate the rest."""
    click.echo(one_line(f"{request.tool_name}: {request.reason}"), err=True)
    if command := shell_command(request):
        click.echo("\n".join(quoted_lines(command)), err=True)


def _ask(request: ApprovalRequest) -> AccessAnswer:
    if request.category == CONNECTION_CHANGE_CATEGORY or request.private_details:
        # What leaves the computer is shown in full, and each time.
        from agent_forge.cli.connections import render_change

        shown = render_change(request.reason, request.arguments, request.private_details)
        click.echo(shown, err=True)
        return AccessAnswer(click.confirm("Do it?", default=False, err=True))
    _show(request)
    command = shell_command(request)
    pattern = suggest_command_pattern(command) if command else ""
    choices, words = ["y", "n"], ["[y]es", "[n]o"]
    if can_remember(request.category):
        choices.append("a")
        words.append(f"[a]lways allow {request.category}")
    if pattern:
        choices.append("p")
        words.append(f"allow commands like [p] {visible_text(pattern)}")
    answer = click.prompt(
        f"Allow it? {', '.join(words)}",
        type=click.Choice(choices, case_sensitive=False),
        default="n",
        show_choices=False,
        err=True,
    )
    return AccessAnswer(
        approved=answer != "n", remember=answer == "a", pattern=pattern if answer == "p" else ""
    )
