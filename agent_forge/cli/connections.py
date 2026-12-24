"""`agent-forge connections`: the services and tools the user's agents may use."""

from __future__ import annotations

import asyncio
import json
import shlex
import sys
import unicodedata
from contextlib import suppress
from pathlib import Path
from typing import TYPE_CHECKING, Any, NoReturn

import click
from rich.markup import escape

from agent_forge.cli._console import console, err_console

if TYPE_CHECKING:
    from collections.abc import Sequence

    from agent_forge.agent.private_details import PrivateDetail
    from agent_forge.connections import Connection, ConnectionStore
    from agent_forge.connections.session import CheckedTool, OpenConnection


def printable(text: str) -> str:
    """Show invisible and control characters, so text cannot hide or move other text."""
    return "".join(
        char
        if char in "\n\t" or unicodedata.category(char) not in ("Cc", "Cf")
        else f"\\u{ord(char):04x}"
        for char in text
    )


def render_change(
    reason: str, arguments: dict[str, Any], private_details: Sequence[PrivateDetail] = ()
) -> str:
    """Show a change in a connected service in full, before the user decides on it."""
    lines = ["", reason]
    for key, value in arguments.items():
        if isinstance(value, str):
            text = value
        elif value and isinstance(value, list) and all(isinstance(item, str) for item in value):
            text = shlex.join(value)
        else:
            text = json.dumps(value, ensure_ascii=False, indent=2)
        shown = printable(text)
        if "\n" in shown:
            lines.append(f"  {key}:")
            lines.extend(f"    | {line}" for line in shown.split("\n"))
        else:
            lines.append(f"  {key}: {shown}")
    if private_details:
        lines += ["", "Check before you say yes. This text includes:"]
        lines += [f"  ! {item.label}: {printable(item.text)}" for item in private_details]
    return "\n".join(lines)


def _fail(error: Exception | str) -> NoReturn:
    err_console.print(f"[red]{escape(str(error))}[/red]")
    sys.exit(1)


def _store() -> ConnectionStore:
    from agent_forge.connections import ConnectionStore

    return ConnectionStore()


async def _check(connection: Connection, store: ConnectionStore, repo: Path) -> OpenConnection:
    from agent_forge.connections.service import check

    opened = await check(connection, store, repo)
    with suppress(Exception):  # the tools are already read; a messy goodbye changes nothing
        await opened.close()
    return opened


_REPO_OPTION = click.option(
    "--repo",
    default=".",
    type=click.Path(exists=True, file_okay=False, path_type=Path),
    help="Project whose limits to show (default: current folder).",
)


@click.group(invoke_without_command=True)
@click.pass_context
def connections(ctx: click.Context) -> None:
    """Connect services and tools for your agents, in the CLI and in Studio.

    Reads you accepted run freely. Every change asks you first and shows its full
    content. Sign-ins stay on this computer, out of the model's sight.
    """
    if ctx.invoked_subcommand is None:
        ctx.invoke(connections_list)


@connections.command("list")
@click.option("--output-format", type=click.Choice(["text", "json"]), default="text")
def connections_list(output_format: str = "text") -> None:
    """List your connections, and the services that are ready to connect."""
    from agent_forge.connections import ConnectionSetupError, load_catalog

    try:
        saved = _store().load()
        rows = [
            {
                "name": item.name,
                "title": item.title,
                "where": item.service.where,
                "enabled": item.enabled,
            }
            for item in saved.values()
        ]
    except ConnectionSetupError as exc:
        _fail(exc)
    used = {item.catalog for item in saved.values()}
    ready = [
        {"id": key, "title": entry.title, "summary": entry.summary}
        for key, entry in load_catalog().items()
        if key not in used
    ]
    if output_format == "json":
        click.echo(json.dumps({"connections": rows, "available": ready}, indent=2))
        return
    if not rows:
        console.print("Nothing is connected yet.")
    for row in rows:
        off = "" if row["enabled"] else " (off)"
        console.print(f"[bold]{row['name']}[/bold]{off}  {escape(str(row['where']))}")
    if ready:
        console.print("\nReady to connect:")
        for entry in ready:
            console.print(f"  agent-forge connections add {entry['id']}  {entry['summary']}")


@connections.command("add")
@click.argument("name")
@click.argument("command", nargs=-1)
@click.option("--url", default="", help="Address of an MCP server (https://...).")
@click.option("--program", default="", help="A command-line tool your agents may run, e.g. gh.")
@click.option("--oauth", is_flag=True, help="Sign in through the browser (with --url).")
@click.option("--token", "wants_token", is_flag=True, help="Sign in with a token (with --url).")
@click.option(
    "--token-env", default="", help="Variable that gives a local server its token (with a command)."
)
@click.option("--token-stdin", is_flag=True, help="Read the token from standard input.")
@click.option(
    "--limit",
    "limits",
    multiple=True,
    metavar="ARG=VALUE",
    help="Fix an argument of every call, e.g. team=OPS or 'repo={repo.name}' (repeatable).",
)
@click.option(
    "--read",
    "reads",
    multiple=True,
    metavar="TOOL",
    help="Let this tool, or a command starting with these words, run without asking (repeatable).",
)
@click.option("--yes", is_flag=True, help="Start a local command without asking to confirm it.")
@_REPO_OPTION
def connections_add(
    name: str,
    command: tuple[str, ...],
    url: str,
    program: str,
    oauth: bool,
    wants_token: bool,
    token_env: str,
    token_stdin: bool,
    limits: tuple[str, ...],
    reads: tuple[str, ...],
    yes: bool,
    repo: Path,
) -> None:
    """Connect a service from the catalog, or any MCP server.

    \b
    agent-forge connections add github
    agent-forge connections add tracker --url https://mcp.example.com/mcp --oauth
    agent-forge connections add notes --token-env NOTES_TOKEN -- npx -y notes-mcp@1.2.0
    agent-forge connections add gh --program gh --read "issue list" --read "pr view"
    """
    from agent_forge.connections import ConnectionSetupError
    from agent_forge.connections.service import (
        connect,
        from_catalog,
        from_description,
    )

    store = _store()
    try:
        if name in store.load():
            _fail(f"'{name}' is already connected. Remove it first, or choose another name.")
        if url or command or program:
            connection = from_description(
                name,
                url=url,
                command=command[0] if command else "",
                args=list(command[1:]),
                program=program,
                read_commands=list(reads) if program else [],
                auth=_auth(oauth, wants_token or bool(token_env)),
                token_env=token_env,
                limits=_parse_limits(limits),
            )
        else:
            if oauth or wants_token or token_env or limits or reads:
                _fail("A service from the catalog brings its own sign-in, limits and reads.")
            connection = from_catalog(name)
    except ConnectionSetupError as exc:
        _fail(exc)

    if (command or program) and not yes:
        _confirm_program(connection)
    try:
        token = _sign_in(connection, store, token_stdin=token_stdin, reuse=True)
        opened = asyncio.run(connect(connection, store, repo, token=token))
        if program:
            connection = connection if reads else _ask_reads(connection)
        elif connection.custom is not None:
            connection = _review(connection, opened.checked_tools(), reads)
        store.save(connection)
    except (ConnectionSetupError, click.Abort) as exc:
        store.forget_sign_in(connection)
        _fail(str(exc) or "Nothing was connected.")
    console.print(f"[green]{escape(connection.title)} is connected.[/green]")
    opened.connection = connection
    _print_tools(opened)


def _auth(oauth: bool, token: bool) -> str:
    return "oauth" if oauth else "token" if token else "none"


def _confirm_program(connection: Connection) -> None:
    """Show what would run on the user's computer, and stop unless they agree."""
    if connection.service.program:
        intro = "Agents will run this program on your computer, with your account:"
        question = "Connect it? Each command asks you first, except the ones you accept as reads."
    else:
        intro = "This starts a program on your computer, outside the sandbox:"
        question = "Start it, now and each time an agent runs?"
    console.print(intro)
    click.echo(f"\n  {printable(connection.service.where)}\n")
    if not click.confirm(question, default=False):
        _fail("Nothing was connected.")


def _parse_limits(values: tuple[str, ...]) -> dict[str, str]:
    limits: dict[str, str] = {}
    for value in values:
        argument, separator, fixed = value.partition("=")
        if not argument or not separator or not fixed:
            _fail(f"'{value}' must look like argument=value.")
        limits[argument] = fixed
    return limits


def _sign_in(
    connection: Connection, store: ConnectionStore, *, token_stdin: bool, reuse: bool
) -> str:
    """Sign in, and return the token the user gave, for the caller to keep."""
    from agent_forge.connections.service import sign_in_with_browser

    service = connection.service
    if service.auth == "oauth":

        def _show(url: str) -> None:
            console.print("Sign in with your browser. If it did not open, visit:")
            click.echo(url)

        try:
            asyncio.run(sign_in_with_browser(connection, store, show_url=_show))
        except Exception as exc:  # network, server or user stopped it
            from agent_forge.connections import ConnectionSetupError

            msg = f"Sign-in failed: {exc}"
            raise ConnectionSetupError(msg) from exc
    elif service.auth == "token":
        if token_stdin:
            return _nonempty(sys.stdin.read())
        token, source = store.token(connection) if reuse else ("", "")
        if token:
            from agent_forge.auth import mask_token

            console.print(f"Using the token from {source} ({mask_token(token)}).")
            return ""
        if service.token_help:
            click.echo(service.token_help)
        return _nonempty(click.prompt(f"Token for {connection.title}", hide_input=True))
    return ""


def _nonempty(token: str) -> str:
    from agent_forge.connections import ConnectionSetupError

    if not token.strip():
        msg = "The token is empty."
        raise ConnectionSetupError(msg)
    return token.strip()


def _ask_reads(connection: Connection) -> Connection:
    """Ask which of a command-line tool's commands run without asking."""
    from agent_forge.connections.service import accept_commands

    answer = click.prompt(
        "Commands that run without asking, by their first words and separated by commas, "
        "or 'none'. Example: issue list, pr view",
        default=", ".join(connection.service.read_commands) or "none",
    )
    chosen = [] if answer.strip() == "none" else [part for part in answer.split(",") if part]
    return accept_commands(connection, chosen)


def _review(connection: Connection, tools: list[CheckedTool], reads: tuple[str, ...]) -> Connection:
    """Show a server's tools and record which the user lets run without asking."""
    from agent_forge.connections.service import needs_review, review, suggested_reads

    console.print(f"{escape(connection.name)} offers {len(tools)} tools:")
    new = {tool.name for tool in needs_review(connection, tools)} if connection.reviewed else set()
    for tool in tools:
        mark = " [yellow](new or changed)[/yellow]" if tool.name in new else ""
        label = " [dim](the server says it only reads)[/dim]" if tool.labelled_read_only else ""
        console.print(f"  [cyan]{escape(printable(tool.name))}[/cyan]{label}{mark}")
        click.echo(f"      {printable(' '.join(tool.description.split()))}")
    if reads:
        return review(connection, tools, reads)
    default = connection.reads if connection.reviewed else suggested_reads(tools)
    default = [name for name in default if name in {tool.name for tool in tools}]
    console.print("\nTools that run without asking you. Every other one asks each time.")
    answer = click.prompt(
        "Names separated by spaces, or 'none'", default=" ".join(default) or "none"
    )
    chosen = [] if answer.strip() == "none" else answer.replace(",", " ").split()
    return review(connection, tools, chosen)


def _print_tools(opened: OpenConnection) -> None:
    limits = opened.limits
    if limits.problem:
        console.print(f"[yellow]{escape(limits.problem)} Its tools stay off here.[/yellow]")
    elif limits.fixed:
        fixed = ", ".join(f"{key} = {value}" for key, value in limits.fixed.items())
        console.print(f"Limited to {escape(fixed)}")
    tools = opened.checked_tools()
    for kind, heading in (("read", "Runs without asking"), ("change", "Asks you each time")):
        names = [tool.name for tool in tools if tool.rule.kind == kind]
        if names:
            console.print(f"[bold]{heading}:[/bold] {escape(printable(', '.join(names)))}")
    off = [tool for tool in tools if tool.rule.kind == "off"]
    if off and opened.connection.catalog and not limits.problem:
        console.print(f"[dim]{len(off)} more tools of this service are not offered.[/dim]")
    elif off and not limits.problem:
        console.print("[bold]Off:[/bold]")
        for tool in off:
            console.print(f"  {escape(printable(tool.name))}: {escape(tool.rule.reason)}")


@connections.command("show")
@click.argument("name")
@click.option("--output-format", type=click.Choice(["text", "json"]), default="text")
@_REPO_OPTION
def connections_show(name: str, output_format: str, repo: Path) -> None:
    """Test a connection and show what an agent may do with it in this project."""
    from agent_forge.connections import ConnectionSetupError

    store = _store()
    try:
        connection = store.get(name)
        opened = asyncio.run(_check(connection, store, repo))
        where = connection.service.where
    except ConnectionSetupError as exc:
        _fail(exc)
    if output_format == "json":
        payload = {
            "name": name,
            "where": where,
            "connected": not opened.error,
            "error": opened.error,
            "limits": opened.limits.fixed,
            "problem": opened.limits.problem,
            "tools": [
                {"name": tool.name, "rule": tool.rule.kind, "reason": tool.rule.reason}
                for tool in opened.checked_tools()
            ],
        }
        click.echo(json.dumps(payload, indent=2))
        sys.exit(1 if opened.error else 0)
    console.print(f"[bold]{escape(connection.title)}[/bold]  {escape(where)}")
    if opened.error:
        _fail(f"Could not connect: {opened.error}")
    _print_tools(opened)


@connections.command("review")
@click.argument("name")
@click.option("--read", "reads", multiple=True, metavar="TOOL", help="Let this tool run freely.")
@_REPO_OPTION
def connections_review(name: str, reads: tuple[str, ...], repo: Path) -> None:
    """Look at a server's tools again, and choose which run without asking."""
    from agent_forge.connections import ConnectionSetupError
    from agent_forge.connections.service import accept_commands

    store = _store()
    try:
        connection = store.get(name)
        if connection.catalog:
            _fail("The catalog already says which of this service's tools only read.")
        if connection.service.program:
            store.save(accept_commands(connection, reads) if reads else _ask_reads(connection))
            console.print("[green]Saved.[/green]")
            return
        opened = asyncio.run(_check(connection, store, repo))
        if opened.error:
            _fail(f"Could not connect: {opened.error}")
        store.save(_review(connection, opened.checked_tools(), reads))
    except ConnectionSetupError as exc:
        _fail(exc)
    console.print("[green]Saved.[/green]")


@connections.command("sign-in")
@click.argument("name")
@click.option("--token-stdin", is_flag=True, help="Read the token from standard input.")
def connections_sign_in(name: str, token_stdin: bool) -> None:
    """Sign in again, or replace a connection's token."""
    from agent_forge.connections import ConnectionSetupError

    store = _store()
    try:
        connection = store.get(name)
        if connection.service.auth == "none":
            _fail(f"{name} needs no sign-in.")
        token = _sign_in(connection, store, token_stdin=token_stdin, reuse=False)
        if token:
            store.save_token(connection, token)
    except ConnectionSetupError as exc:
        _fail(exc)
    console.print("[green]Signed in.[/green]")


@connections.command("remove")
@click.argument("name")
def connections_remove(name: str) -> None:
    """Disconnect a service and delete its sign-in from this computer."""
    from agent_forge.connections import ConnectionSetupError

    try:
        _store().remove(name)
    except ConnectionSetupError as exc:
        _fail(exc)
    console.print(f"[green]{escape(name)} is disconnected.[/green]")
    console.print("[dim]To cancel the token itself, delete it in the service's settings.[/dim]")
