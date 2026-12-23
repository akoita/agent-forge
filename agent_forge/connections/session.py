"""Open the user's connections for a run, a chat or a check."""

from __future__ import annotations

import asyncio
import os
from dataclasses import dataclass, field, replace
from typing import TYPE_CHECKING, Any

from agent_forge.config import MCPServerSettings
from agent_forge.connections.model import Connection, ConnectionSetupError
from agent_forge.connections.policy import (
    Kind,
    Limits,
    Rule,
    project_facts,
    resolve_limits,
    rule_for,
    tool_digest,
)
from agent_forge.connections.program import ProgramTool
from agent_forge.connections.store import ConnectionStore
from agent_forge.connections.tool import ConnectionTool, ServiceTool
from agent_forge.observability import get_logger
from agent_forge.tools.mcp import (
    HttpMCPTransport,
    MCPError,
    MCPServerClient,
    MCPToolDescriptor,
    MCPTransport,
)

if TYPE_CHECKING:
    from collections.abc import Callable, Iterator
    from pathlib import Path

    from agent_forge.tools.base import ToolRegistry

logger = get_logger("connections")

_NOTE = """

## Outside services

Tools named `mcp__<service>__<tool>` or `cli__<service>__<tool>` reach services the user \
connected. Use them when the request involves that service. The user is asked before each \
change and sees its full content, so make the call instead of asking in chat first.
When a request needs a service you have no tool for, say so and tell the user they can connect \
it with `agent-forge connections add`, or in Studio under Extensions, Connections. \
Never ask for a password or token in the chat.

Other people may read what you send or draft for a service. Leave out the private details of \
the user's computer: home folders and other absolute paths, account and computer names, keys and \
tokens. Write paths relative to the project, and use placeholder values in examples."""
_UNAVAILABLE_NOTE = """
Connected, but not usable when this conversation started: {names}. \
`agent-forge connections show <name>` tells the user why."""


@dataclass(frozen=True)
class ConnectionOptions:
    """How one run uses the user's connections."""

    project_dir: str | Path | None = None
    """Project whose facts fill the limits. The run's own folder when unset."""
    allow_changes: frozenset[str] = frozenset()
    """Changes, as ``connection:tool``, that the user allowed for this run only."""
    on_outside_text: Callable[[], None] | None = None
    """Called after the agent reads a service's answer."""
    store: ConnectionStore | None = None


@dataclass(frozen=True)
class CheckedTool:
    """One tool a service has, and what the connection lets it do."""

    name: str
    description: str
    rule: Rule
    labelled_read_only: bool
    digest: str


@dataclass
class OpenConnection:
    """A connection after an attempt to reach its service."""

    connection: Connection
    limits: Limits = field(default_factory=Limits)
    client: MCPServerClient | None = None
    error: str = ""
    facts: dict[str, str] = field(default_factory=dict)

    @property
    def tools(self) -> list[tuple[MCPToolDescriptor, Rule]]:
        """Every tool the service has, with its rule."""
        if self.client is None:
            return []
        return [(tool, rule_for(self.connection, tool, self.limits)) for tool in self.client.tools]

    def checked_tools(self) -> list[CheckedTool]:
        """The tools, described for a person who decides about them."""
        service = self.connection.service
        if service.program and not self.error:
            return [
                *(
                    CheckedTool(f"{words} ...", "", Rule("read"), False, "")
                    for words in service.read_commands
                ),
                CheckedTool("every other command", "", Rule("change"), False, ""),
            ]
        prefix = f"[MCP:{self.connection.name}] "
        return [
            CheckedTool(
                name=tool.remote_name,
                description=tool.description.removeprefix(prefix),
                rule=rule,
                labelled_read_only=tool.annotations.read_only
                and tool.annotations.destructive is not True,
                digest=tool_digest(tool),
            )
            for tool, rule in self.tools
        ]

    async def close(self) -> None:
        """Close the link to the service."""
        if self.client is not None:
            await self.client.close()


@dataclass
class ConnectionSession:
    """The connections open for one run."""

    opened: list[OpenConnection] = field(default_factory=list)

    @property
    def note(self) -> str:
        """Prompt text for an agent that can use connections.

        It holds no text from a service, and names no tool, so it stays true when
        the user adds a connection later in the conversation.
        """
        missing = ", ".join(item.connection.name for item in self.opened if item.error)
        return _NOTE + (_UNAVAILABLE_NOTE.format(names=missing) if missing else "")

    async def close(self) -> None:
        """Close every link."""
        await asyncio.gather(*(item.close() for item in self.opened), return_exceptions=True)


def server_settings(connection: Connection, store: ConnectionStore) -> MCPServerSettings:
    """Describe a connection's server to the MCP client. The result holds no token."""
    service = connection.service
    if service.url:
        return MCPServerSettings(
            transport="http",
            url=service.url,
            headers=dict(service.headers),
            oauth=service.auth == "oauth",
            follow_redirects=False,
        )
    return MCPServerSettings(
        command=service.command,
        args=list(service.args),
        cwd=str(store.server_dir(connection.name)),
        expand_env=False,
        # A package runner may download the server on its first start.
        startup_timeout_seconds=60.0,
    )


def _token(connection: Connection, store: ConnectionStore) -> str:
    if connection.service.auth != "token":
        return ""
    token, _source = store.token(connection)
    if not token:
        msg = f"Not signed in. Run: agent-forge connections sign-in {connection.name}"
        raise ConnectionSetupError(msg)
    return token


def _client(connection: Connection, store: ConnectionStore) -> MCPServerClient:
    service = connection.service
    settings = server_settings(connection, store)
    transport: MCPTransport | None = None
    token = _token(connection, store)
    if token:
        if service.url:

            async def _provide() -> str:
                return token

            transport = HttpMCPTransport(settings, token_provider=_provide)
        else:
            settings.env = {service.token_env: token}
    return MCPServerClient(connection.name, settings, transport=transport)


async def open_connection(
    connection: Connection,
    store: ConnectionStore,
    facts: dict[str, str],
    *,
    needs_project: bool = True,
) -> OpenConnection:
    """Reach a connection's service and read its tools. Problems land in ``error``.

    Args:
        connection: The connection to open.
        store: Where its token is kept.
        facts: The project's facts, from :func:`project_facts`.
        needs_project: Do not contact a service that this project cannot use.
    """
    opened = OpenConnection(connection, facts=facts)
    try:
        opened.limits = resolve_limits(connection.service, facts)
        if opened.limits.problem and needs_project:
            opened.error = opened.limits.problem
            return opened
        if program := connection.service.program:
            _token(connection, store)
            if not os.access(program, os.X_OK):
                opened.error = f"{program} is not a program on this computer."
            return opened
        client = _client(connection, store)
    except (ConnectionSetupError, OSError) as exc:
        opened.error = str(exc)
        return opened
    try:
        await client.connect()
    except (MCPError, OSError) as exc:
        opened.error = str(exc) or type(exc).__name__
        await client.close()
        return opened
    opened.client = client
    return opened


def _agent_tools(
    opened: OpenConnection, options: ConnectionOptions, store: ConnectionStore
) -> Iterator[ServiceTool]:
    connection = opened.connection
    service = connection.service
    folder = str(options.project_dir or "")
    if service.program:
        kinds: list[Kind] = ["read", "change"] if service.read_commands else ["change"]
        for kind in kinds:
            yield ProgramTool(
                connection,
                kind=kind,
                folder=store.server_dir(connection.name),
                token=_token(connection, store),
                facts=opened.facts,
                on_outside_text=options.on_outside_text,
                project_folder=folder,
            )
        return
    if opened.client is None:
        return
    for descriptor, rule in opened.tools:
        if rule.kind != "off":
            yield ConnectionTool(
                descriptor,
                opened.client,
                kind=rule.kind,
                limits=opened.limits,
                allowed=f"{connection.name}:{descriptor.remote_name}" in options.allow_changes,
                on_outside_text=options.on_outside_text,
                project_folder=folder,
            )


async def attach_connections(
    cfg: Any,
    tools: ToolRegistry,
    options: ConnectionOptions | None,
    repo_path: str | Path | None,
) -> ConnectionSession | None:
    """Open the user's connections and add their tools to *tools*.

    Call it before other MCP servers are attached, so that none of them can take
    the name of a connection's tool.

    Args:
        cfg: Resolved configuration; ``[connections] enabled = false`` turns this off.
        tools: Registry that receives the tools.
        options: How this run uses connections, or ``None`` for a run without any.
        repo_path: The run's folder.

    Returns:
        The open session to close after the run, or ``None`` when connections are off.
    """
    if options is None or not cfg.connections.enabled:
        return None
    options = replace(options, project_dir=options.project_dir or repo_path)
    store = options.store or ConnectionStore()
    session = ConnectionSession()
    try:
        saved = [item for item in store.load().values() if item.enabled]
    except ConnectionSetupError as exc:
        logger.warning("connections_unreadable", error=str(exc))
        return session
    if not saved:
        return session
    facts = await asyncio.to_thread(project_facts, options.project_dir)
    session.opened = list(
        await asyncio.gather(*(open_connection(item, store, facts) for item in saved))
    )
    for opened in session.opened:
        if opened.error:
            # A project that a connection does not cover is normal, not a fault.
            log = logger.info if opened.limits.problem else logger.warning
            log("connection_unavailable", connection=opened.connection.name, reason=opened.error)
            continue
        for tool in _agent_tools(opened, options, store):
            try:
                tools.register(tool)
            except ValueError:
                logger.warning("connection_tool_name_taken", tool=tool.name)
    return session
