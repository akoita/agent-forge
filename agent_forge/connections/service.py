"""Add, check, review and sign in connections. The CLI and Studio both call this."""

from __future__ import annotations

import asyncio
from contextlib import suppress
from typing import TYPE_CHECKING, Any

from pydantic import ValidationError

from agent_forge import host_programs
from agent_forge.connections.model import (
    Connection,
    ConnectionSetupError,
    ServiceDefinition,
    load_catalog,
    validate_name,
)
from agent_forge.connections.policy import project_facts
from agent_forge.connections.session import (
    CheckedTool,
    OpenConnection,
    open_connection,
    server_settings,
)
from agent_forge.connections.store import ConnectionStore

if TYPE_CHECKING:
    from collections.abc import Awaitable, Callable, Iterable
    from pathlib import Path


def from_catalog(service_id: str, name: str = "") -> Connection:
    """Describe a connection to a service in the catalog, without saving it.

    Raises:
        ConnectionSetupError: The catalog has no such service, or the name is not valid.
    """
    if service_id not in load_catalog():
        known = ", ".join(sorted(load_catalog()))
        msg = f"'{service_id}' is not in the catalog ({known}). Give --url or a command instead."
        raise ConnectionSetupError(msg)
    return Connection(name=validate_name(name or service_id), catalog=service_id)


def from_description(name: str, **details: Any) -> Connection:
    """Describe a connection to any other MCP server, without saving it.

    Args:
        name: What to call the connection.
        details: Fields of :class:`ServiceDefinition`. ``program`` may be a plain
            name, which is looked up once and kept as a full path.

    Raises:
        ConnectionSetupError: A value is missing or not allowed.
    """
    validate_name(name)
    if name in load_catalog():
        msg = f"'{name}' is the name of a service in the catalog. Choose another name."
        raise ConnectionSetupError(msg)
    if details.get("program"):
        details["program"] = find_program(details["program"])
    try:
        return Connection(name=name, custom=ServiceDefinition(**details))
    except ValidationError as exc:
        detail = exc.errors()[0]["msg"].removeprefix("Value error, ")
        raise ConnectionSetupError(detail) from exc


async def check(
    connection: Connection, store: ConnectionStore, project_dir: str | Path | None
) -> OpenConnection:
    """Reach the service and classify its tools. Close the result after use."""
    facts = await asyncio.to_thread(project_facts, project_dir)
    return await open_connection(connection, store, facts, needs_project=False)


async def connect(
    connection: Connection,
    store: ConnectionStore,
    project_dir: str | Path | None,
    *,
    token: str = "",
) -> OpenConnection:
    """Try a new connection, and keep nothing of its sign-in when it does not work.

    The caller saves the connection. Until the user reviews a server's tools they
    stay off, so saving before the review is safe.

    Args:
        connection: The connection to try, from :func:`from_catalog` or
            :func:`from_description`.
        store: Where the token is kept.
        project_dir: Project whose facts fill the limits.
        token: A token to keep for this connection. Empty when it is signed in already.

    Returns:
        The connection's state. Its link to the service is already closed.

    Raises:
        ConnectionSetupError: The name is taken, or the service cannot be reached.
    """
    if connection.name in store.load():
        msg = f"'{connection.name}' is already connected."
        raise ConnectionSetupError(msg)
    undo = store.save_token(connection, token.strip()) if token.strip() else None
    try:
        opened = await check(connection, store, project_dir)
    except BaseException:
        _forget_failed(connection, store, undo)
        raise
    with suppress(Exception):  # the tools are already read; a messy goodbye changes nothing
        await opened.close()
    if opened.error:
        _forget_failed(connection, store, undo)
        msg = f"Could not connect: {opened.error}"
        raise ConnectionSetupError(msg)
    return opened


def _forget_failed(
    connection: Connection, store: ConnectionStore, undo: Callable[[], None] | None
) -> None:
    if undo is not None:
        undo()  # a sign-in that already worked elsewhere stays as it was
    else:
        store.forget_sign_in(connection)


def suggested_reads(tools: Iterable[CheckedTool]) -> list[str]:
    """Tools the server itself labels read-only: a suggestion for the user to confirm."""
    return [tool.name for tool in tools if tool.labelled_read_only]


def needs_review(connection: Connection, tools: Iterable[CheckedTool]) -> list[CheckedTool]:
    """Tools that are new, or changed since the user reviewed them."""
    if connection.catalog or connection.service.program:
        return []
    return [tool for tool in tools if connection.reviewed.get(tool.name) != tool.digest]


def review(
    connection: Connection, tools: Iterable[CheckedTool], reads: Iterable[str]
) -> Connection:
    """Record that the user saw *tools* and lets *reads* run without asking.

    Raises:
        ConnectionSetupError: *reads* names a tool the service does not have, or the
            connection follows the catalog, which already says what only reads.
    """
    if connection.catalog:
        msg = "The catalog already says which of this service's tools only read."
        raise ConnectionSetupError(msg)
    if connection.custom is not None and connection.custom.program:
        return accept_commands(connection, reads)
    seen = {tool.name: tool.digest for tool in tools}
    chosen = sorted(set(reads))
    unknown = [name for name in chosen if name not in seen]
    if unknown:
        msg = f"{connection.name} has no tool called {', '.join(unknown)}."
        raise ConnectionSetupError(msg)
    return connection.model_copy(update={"reviewed": seen, "reads": chosen})


async def sign_in_with_browser(
    connection: Connection,
    store: ConnectionStore,
    *,
    show_url: Callable[[str], None],
    open_browser: Callable[[str], Awaitable[None] | None] | None = None,
) -> None:
    """Sign in to an HTTP server with OAuth, in the user's browser.

    Raises:
        ConnectionSetupError: The connection does not sign in this way.
    """
    from agent_forge import mcp_oauth

    if connection.service.auth != "oauth":
        msg = f"{connection.name} does not sign in through the browser."
        raise ConnectionSetupError(msg)
    await mcp_oauth.login(
        server_settings(connection, store), show_url=show_url, open_browser=open_browser
    )


def accept_commands(connection: Connection, reads: Iterable[str]) -> Connection:
    """Let a command-line tool's commands that start with *reads* run without asking.

    Raises:
        ConnectionSetupError: One is not a command's leading words.
    """
    details = connection.service.model_dump(exclude_defaults=True)
    wanted = sorted({" ".join(item.split()) for item in reads})
    return from_description(connection.name, **{**details, "read_commands": wanted})


def find_program(name: str) -> str:
    """Return the full path of a command-line tool, so that no other one runs in its place.

    Raises:
        ConnectionSetupError: It is not installed.
    """
    wanted = name.strip()
    found = host_programs.find_program(wanted)
    if found is None:
        inside = host_programs.INSIDE_PROJECT in host_programs.program_path(wanted)
        msg = (
            f"The program '{name}' was found only inside the project, where the agent can "
            "write, so it is not used. Install it outside the project."
            if inside
            else f"There is no program called '{name}' on this computer. Install it first."
        )
        raise ConnectionSetupError(msg)
    return found


def check_allowed_changes(
    values: Iterable[str], store: ConnectionStore | None = None
) -> frozenset[str]:
    """Check the changes a user allows for one run, each as ``connection:tool``.

    Raises:
        ConnectionSetupError: One names no connected service or no tool it offers.
    """
    allowed: set[str] = set()
    connections = (store or ConnectionStore()).load()
    for value in values:
        name, _, tool = value.partition(":")
        if not name or not tool:
            msg = f"'{value}' must look like connection:tool, for example github:issue_write."
            raise ConnectionSetupError(msg)
        connection = connections.get(name)
        if connection is None:
            msg = f"No connection named '{name}'."
            raise ConnectionSetupError(msg)
        if connection.service.program:
            msg = f"{name} is a command-line tool: with nobody there, only its reads run."
            raise ConnectionSetupError(msg)
        offered = (
            connection.service.change_tools if connection.catalog else list(connection.reviewed)
        )
        if tool not in offered:
            msg = (
                f"{name} offers no change called '{tool}'. See: agent-forge connections show {name}"
            )
            raise ConnectionSetupError(msg)
        allowed.add(value)
    return frozenset(allowed)
