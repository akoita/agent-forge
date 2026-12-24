"""Studio routes for the user's connections to services (ADR-064).

A thin layer over :mod:`agent_forge.connections.service`, which the CLI uses too.
Responses say how a connection is reached and what it may do, never its token.
Every write needs the session cookie plus the CSRF header.
"""

from __future__ import annotations

import asyncio
import shlex
from contextlib import suppress
from dataclasses import dataclass
from typing import TYPE_CHECKING, Any

import httpx
from fastapi import HTTPException, Request
from pydantic import BaseModel, Field

from agent_forge.auth import sign_out
from agent_forge.connections import (
    Connection,
    ConnectionSetupError,
    ConnectionStore,
    load_catalog,
)
from agent_forge.connections import service as connections

if TYPE_CHECKING:
    from collections.abc import Awaitable, Callable
    from pathlib import Path

    from fastapi import FastAPI

    from agent_forge.connections.session import OpenConnection


class ConnectionName(BaseModel):
    """Names the connection a request is about."""

    name: str


class AddConnection(BaseModel):
    """A service from the catalog, or an MCP server the user describes."""

    catalog: str = ""
    name: str = ""
    url: str = ""
    command: str = ""
    """Command line of a local server, quoted as in a shell. No shell runs it."""
    program: str = ""
    """Name or path of a command-line tool."""
    read_commands: list[str] = Field(default_factory=list, alias="readCommands")
    auth: str = "none"
    token_env: str = Field(default="", alias="tokenEnv")
    limits: dict[str, str] = Field(default_factory=dict)
    # Not constrained: a validation error would echo the token back.
    token: str = ""


class SignInConnection(ConnectionName):
    """A new token, or none to sign in through the browser."""

    token: str = ""


class ReviewConnection(ConnectionName):
    """The tools the user saw, by digest, and those that may run without asking."""

    seen: dict[str, str]
    reads: list[str]


@dataclass
class _SignIn:
    """A browser sign-in the user has not finished yet."""

    connection: Connection
    task: asyncio.Task[None]
    is_new: bool


def _summary(connection: Connection) -> dict[str, Any]:
    service = connection.service
    return {
        "name": connection.name,
        "title": connection.title,
        "where": service.where,
        "kind": "web" if service.url else "program" if service.program else "server",
        "readCommands": service.read_commands,
        "auth": service.auth,
        "catalog": bool(connection.catalog),
        "tokenHelp": service.token_help,
    }


def _details(connection: Connection, opened: OpenConnection) -> dict[str, Any]:
    tools = opened.checked_tools()
    unreviewed = {tool.name for tool in connections.needs_review(connection, tools)}
    suggested = set(connection.reads if connection.reviewed else connections.suggested_reads(tools))
    return {
        **_summary(connection),
        "error": opened.error,
        "problem": opened.limits.problem,
        "limits": opened.limits.fixed,
        "tools": [
            {
                "name": tool.name,
                "description": tool.description,
                "rule": tool.rule.kind,
                "reason": tool.rule.reason,
                "digest": tool.digest,
                "needsReview": tool.name in unreviewed,
                "suggestedRead": tool.name in suggested,
            }
            for tool in tools
        ],
    }


class ConnectionRoutes:
    """Connection operations behind the Studio routes."""

    def __init__(self, store: Callable[[], ConnectionStore] = ConnectionStore) -> None:
        """Read connections from *store*, opened again for each request."""
        self._store = store
        self._sign_ins: dict[str, _SignIn] = {}

    def list(self) -> dict[str, Any]:
        """Return the connections, and the catalog services not connected yet."""
        store = self._store()
        saved = store.load()
        used = {item.catalog for item in saved.values()}
        available = []
        for key, entry in load_catalog().items():
            if key in used:
                continue
            draft = connections.from_catalog(key)
            available.append(
                {
                    **_summary(draft),
                    "summary": entry.summary,
                    "website": entry.website,
                    "tokenFrom": store.token(draft)[1],
                }
            )
        return {
            "connections": [_summary(item) for item in saved.values()],
            "available": available,
        }

    def sign_out(self, service_id: str) -> dict[str, Any]:
        """Delete the saved sign-in of a catalog service that is not connected."""
        store = self._store()
        credential = connections.from_catalog(service_id).service.credential
        if credential:
            sign_out(credential, store.credentials)
        return {}

    async def add(self, body: AddConnection, project: Path | None) -> dict[str, Any]:
        """Connect a service, or start its browser sign-in and return the page to open."""
        store = self._store()
        if body.catalog:
            connection = connections.from_catalog(body.catalog)
        else:
            words = _split(body.command)
            connection = connections.from_description(
                body.name,
                url=body.url.strip(),
                command=words[0] if words else "",
                args=words[1:],
                program=body.program.strip(),
                read_commands=body.read_commands,
                auth=body.auth,
                token_env=body.token_env,
                limits=body.limits,
            )
        if connection.name in store.load():
            msg = f"'{connection.name}' is already connected. Choose another name."
            raise ConnectionSetupError(msg)
        if connection.service.auth == "oauth":
            return await self._start_sign_in(connection, store, is_new=True)
        return await self._connect(connection, store, project, body.token)

    async def _connect(
        self, connection: Connection, store: ConnectionStore, project: Path | None, token: str = ""
    ) -> dict[str, Any]:
        opened = await connections.connect(connection, store, project, token=token)
        store.save(connection)
        return {"connection": _details(connection, opened)}

    async def _start_sign_in(
        self, connection: Connection, store: ConnectionStore, *, is_new: bool
    ) -> dict[str, Any]:
        await self.cancel(connection.name)
        page: asyncio.Future[str] = asyncio.get_running_loop().create_future()

        def _show(url: str) -> None:
            if not page.done():
                page.set_result(url)

        # Studio opens the page itself, so the bridge does not.
        task = asyncio.create_task(
            connections.sign_in_with_browser(
                connection, store, show_url=_show, open_browser=lambda _url: None
            )
        )
        self._sign_ins[connection.name] = _SignIn(connection, task, is_new)
        waiting: set[asyncio.Future[Any]] = {task, page}
        await asyncio.wait(waiting, return_when=asyncio.FIRST_COMPLETED)
        if not page.done():
            del self._sign_ins[connection.name]
            await _finished(task)
            msg = "The server did not ask for a sign-in."
            raise ConnectionSetupError(msg)
        return {"signInUrl": page.result()}

    async def finish(self, name: str, project: Path | None) -> dict[str, Any]:
        """Wait until the user signed in through the browser, then connect."""
        pending = self._sign_ins.get(name)
        if pending is None:
            msg = f"No sign-in to {name} is waiting."
            raise ConnectionSetupError(msg)
        try:
            # Shielded: a dropped request does not end the sign-in; cancel() does.
            await _finished(asyncio.shield(pending.task))
        finally:
            if pending.task.done() and self._sign_ins.get(name) is pending:
                del self._sign_ins[name]
        store = self._store()
        if pending.is_new:
            return await self._connect(pending.connection, store, project)
        return await self.test(name, project)

    async def cancel(self, name: str) -> dict[str, Any]:
        """Stop waiting for a browser sign-in."""
        pending = self._sign_ins.pop(name, None)
        if pending is not None:
            pending.task.cancel()
            await asyncio.wait({pending.task})
        return {}

    async def sign_in(self, body: SignInConnection, project: Path | None) -> dict[str, Any]:
        """Replace a connection's token, or sign in again through the browser."""
        store = self._store()
        connection = store.get(body.name)
        if connection.service.auth == "oauth":
            return await self._start_sign_in(connection, store, is_new=False)
        if connection.service.auth == "none":
            msg = f"{body.name} needs no sign-in."
            raise ConnectionSetupError(msg)
        if not body.token.strip():
            msg = "The token is empty."
            raise ConnectionSetupError(msg)
        store.save_token(connection, body.token.strip())
        return await self.test(body.name, project)

    async def test(self, name: str, project: Path | None) -> dict[str, Any]:
        """Reach the service and return what an agent may do with it in *project*."""
        connection, opened = await self._check(name, project)
        return {"connection": _details(connection, opened)}

    async def _check(self, name: str, project: Path | None) -> tuple[Connection, OpenConnection]:
        store = self._store()
        connection = store.get(name)
        opened = await connections.check(connection, store, project)
        with suppress(Exception):  # the tools are already read
            await opened.close()
        return connection, opened

    async def review(self, body: ReviewConnection, project: Path | None) -> dict[str, Any]:
        """Record the user's choice, only if the tools are still the ones they saw."""
        connection, opened = await self._check(body.name, project)
        if opened.error:
            msg = f"Could not connect: {opened.error}"
            raise ConnectionSetupError(msg)
        tools = opened.checked_tools()
        changed = {tool.name: tool.digest for tool in tools} != body.seen
        if changed and not connection.service.program:
            raise HTTPException(
                status_code=409, detail="The tools changed while you looked. Look again."
            )
        reviewed = connections.review(connection, tools, body.reads)
        self._store().save(reviewed)
        opened.connection = reviewed
        return {"connection": _details(reviewed, opened)}

    async def remove(self, name: str) -> dict[str, Any]:
        """Disconnect a service and delete its sign-in."""
        await self.cancel(name)
        self._store().remove(name)
        return {}


def _split(command: str) -> list[str]:
    try:
        return shlex.split(command)
    except ValueError as exc:
        msg = "The command has a quote that is not closed."
        raise ConnectionSetupError(msg) from exc


async def _answer(result: Awaitable[dict[str, Any]]) -> dict[str, Any]:
    try:
        return await result
    except ConnectionSetupError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc


async def _finished(task: Awaitable[None]) -> None:
    from agent_forge.mcp_oauth import OAuthError

    try:
        await task
    except asyncio.CancelledError as exc:
        if (current := asyncio.current_task()) is not None and current.cancelling():
            raise
        msg = "The sign-in was cancelled."
        raise ConnectionSetupError(msg) from exc
    except (OAuthError, httpx.HTTPError, OSError, ValueError) as exc:
        msg = f"Sign-in failed: {exc}"
        raise ConnectionSetupError(msg) from exc


def register_connection_routes(
    app: FastAPI, auth: Any, workspace_root: Callable[[], Path | None]
) -> None:
    """Add the ``/settings/connections`` routes to *app*.

    Args:
        app: The bridge app.
        auth: Session checks.
        workspace_root: Callable returning this request's project folder, or ``None``.
    """
    routes = ConnectionRoutes()
    app.state.connections = routes
    _register_sign_in_routes(app, auth, workspace_root, routes)

    @app.get("/settings/connections")
    async def list_connections(request: Request) -> dict[str, Any]:
        auth.authenticate_http(request)
        return await _answer(asyncio.to_thread(routes.list))

    @app.post("/settings/connections/add")
    async def add_connection(request: Request, body: AddConnection) -> dict[str, Any]:
        auth.authenticate_http(request, require_csrf=True)
        return await _answer(routes.add(body, workspace_root()))

    @app.post("/settings/connections/test")
    async def test_connection(request: Request, body: ConnectionName) -> dict[str, Any]:
        auth.authenticate_http(request, require_csrf=True)
        return await _answer(routes.test(body.name, workspace_root()))

    @app.post("/settings/connections/review")
    async def review_connection(request: Request, body: ReviewConnection) -> dict[str, Any]:
        auth.authenticate_http(request, require_csrf=True)
        return await _answer(routes.review(body, workspace_root()))

    @app.post("/settings/connections/remove")
    async def remove_connection(request: Request, body: ConnectionName) -> dict[str, Any]:
        auth.authenticate_http(request, require_csrf=True)
        return await _answer(routes.remove(body.name))

    @app.post("/settings/connections/sign-out")
    async def sign_out_service(request: Request, body: ConnectionName) -> dict[str, Any]:
        auth.authenticate_http(request, require_csrf=True)
        return await _answer(asyncio.to_thread(routes.sign_out, body.name))


def _register_sign_in_routes(
    app: FastAPI, auth: Any, workspace_root: Callable[[], Path | None], routes: ConnectionRoutes
) -> None:
    @app.post("/settings/connections/sign-in")
    async def sign_in_connection(request: Request, body: SignInConnection) -> dict[str, Any]:
        auth.authenticate_http(request, require_csrf=True)
        return await _answer(routes.sign_in(body, workspace_root()))

    @app.post("/settings/connections/sign-in/finish")
    async def finish_sign_in(request: Request, body: ConnectionName) -> dict[str, Any]:
        auth.authenticate_http(request, require_csrf=True)
        return await _answer(routes.finish(body.name, workspace_root()))

    @app.post("/settings/connections/sign-in/cancel")
    async def cancel_sign_in(request: Request, body: ConnectionName) -> dict[str, Any]:
        auth.authenticate_http(request, require_csrf=True)
        return await _answer(routes.cancel(body.name))


__all__ = ["ConnectionRoutes", "register_connection_routes"]
