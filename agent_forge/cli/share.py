"""`agent-forge share`: invite people to this computer's Studio and manage them."""

from __future__ import annotations

import json
import sys
from datetime import UTC, datetime

import click

from agent_forge.cli._console import console, err_console

_DEFAULT_URL = "http://127.0.0.1:8765"


_UNITS = {"m": 60.0, "h": 3600.0, "d": 86400.0}


def _seconds(text: str) -> float:
    """Read a duration such as ``7d``, ``12h`` or ``30m``."""
    value = text.strip().lower()
    try:
        return float(value[:-1]) * _UNITS[value[-1]]
    except (KeyError, ValueError, IndexError):
        raise click.BadParameter("use a number and a unit, such as 7d, 12h or 30m") from None


@click.group("share", invoke_without_command=True)
@click.option("--name", default=None, help="Who the invite is for, as the others will see it.")
@click.option(
    "--role",
    type=click.Choice(["collaborator", "viewer"]),
    default="viewer",
    show_default=True,
    help="A viewer watches and may stop a turn. A collaborator may also drive.",
)
@click.option(
    "--ceiling",
    default=None,
    help="Highest access level this person's approvals reach (review, boundary, auto, full).",
)
@click.option("--expires", default="7d", show_default=True, help="How long the link works.")
@click.option(
    "--url",
    default=_DEFAULT_URL,
    show_default=True,
    help="Address at which the person reaches your Studio.",
)
@click.pass_context
def share_group(
    ctx: click.Context, name: str | None, role: str, ceiling: str | None, expires: str, url: str
) -> None:
    """Invite a person to your Studio sessions: ``agent-forge share --name ben``.

    Prints a single-use link, shown once. ``share list`` and ``share remove``
    manage the people you let in. Sharing is off until ``[multiplayer]
    enabled = true`` is in your own ``~/.agent-forge/config.toml``.
    """
    if ctx.invoked_subcommand is not None:
        return
    if not name:
        click.echo(ctx.get_help())
        return
    _invite(name, role, ceiling, _seconds(expires), url)


def _invite(name: str, role: str, ceiling: str | None, expires_in: float, url: str) -> None:
    from agent_forge.config import load_config
    from agent_forge.people import PeopleError, PeopleStore

    try:
        invite = PeopleStore().invite(
            name,
            role,
            **({"ceiling": ceiling} if ceiling else {}),
            expires_in=expires_in,
        )
    except PeopleError as exc:
        err_console.print(f"[red]{exc}[/red]")
        sys.exit(1)
    console.print(f"Invite for [bold]{invite.name}[/bold] ({invite.role}), valid once:")
    click.echo(f"{url.rstrip('/')}/#invite={invite.token}")
    console.print("Send it over a private channel. Whoever opens it first becomes this person.")
    if not load_config().multiplayer.enabled:
        console.print("[yellow]Sharing is off.[/yellow] To turn it on, add this to")
        click.echo(
            "~/.agent-forge/config.toml and restart Studio:\n\n[multiplayer]\nenabled = true"
        )


@share_group.command("list")
@click.option("--json", "as_json", is_flag=True, help="Print JSON.")
def share_list(as_json: bool) -> None:
    """List the people you let in and the invites nobody used yet."""
    from agent_forge.people import PeopleStore

    store = PeopleStore()
    people, invites = store.people(), store.open_invites()
    if as_json:
        click.echo(
            json.dumps(
                {
                    "people": [
                        {"id": p.id, "name": p.name, "role": p.role, "ceiling": p.ceiling}
                        for p in people
                    ],
                    "invites": [
                        {
                            "id": i.id,
                            "name": i.name,
                            "role": i.role,
                            "ceiling": i.ceiling,
                            "expiresAt": datetime.fromtimestamp(i.expires_at, UTC).isoformat(),
                        }
                        for i in invites
                    ],
                },
                indent=2,
            )
        )
        return
    if not people and not invites:
        console.print("Nobody is invited.")
        return
    for person in people:
        console.print(f"{person.id}  {person.name}  {person.role}  up to {person.ceiling}")
    for invite in invites:
        expires = datetime.fromtimestamp(invite.expires_at, UTC).strftime("%Y-%m-%d %H:%M UTC")
        console.print(
            f"{invite.id}  {invite.name}  {invite.role}  invite not used, expires {expires}"
        )


@share_group.command("remove")
@click.argument("who")
def share_remove(who: str) -> None:
    """Remove a person or an unused invite, by id or name. It takes effect at once."""
    from agent_forge.people import PeopleStore

    if not PeopleStore().remove(who):
        err_console.print(f"[red]Nobody and no invite is called {who!r}.[/red]")
        sys.exit(1)
    console.print(f"Removed {who}.")
