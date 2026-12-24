"""How the Studio bridge lets invited people in and applies their roles (RFC-018, #875).

Who a person is and what a role allows are decided in :mod:`agent_forge.people`.
This module maps the bridge's routes to actions, redeems invites, and finds the
person behind a browser session.
"""

from __future__ import annotations

import ipaddress
import re
import time
from dataclasses import dataclass
from typing import TYPE_CHECKING, Any, cast

from fastapi import HTTPException, Request
from fastapi.responses import JSONResponse
from pydantic import BaseModel, Field

from agent_forge.config import MultiplayerSettings
from agent_forge.orchestration.team_queue import asking
from agent_forge.people import PeopleError, PeopleStore, Person, Revoked, authorize

#: How long a long connection trusts what it last read about its person.
_RECHECK_SECONDS = 0.5
#: Headers a proxy adds; a request that carries one did not start on this computer.
_FORWARDED_HEADERS = ("forwarded", "x-forwarded-for", "x-forwarded-proto", "x-real-ip")

if TYPE_CHECKING:
    from collections.abc import Callable, Mapping

    from fastapi import FastAPI, WebSocket

    from agent_forge.acp.ws_transport import ACPTransportAuth

PERSON_COOKIE_MAX_AGE = 400 * 24 * 3600
#: The person cookie goes only to the sign-in routes.
PERSON_COOKIE_PATH = "/auth"

#: Routes with their own sign-in rules, or with nothing private.
_OPEN_PREFIXES = ("/auth/", "/assets/", "/healthz")

#: What a person may read: the project, its changes, and what runs.
_VIEW_PREFIXES = (
    "/activity",
    "/preview/ports",
    "/preview/processes/",
    "/settings/layout",
    "/workspace/current",
    "/workspace/extensions",
    "/workspace/file",
    "/workspace/git/",
    "/workspace/image",
    "/workspace/memory",
    "/workspace/projects",
    "/workspace/super/",
    "/workspace/symbols",
    "/workspace/tree",
)

#: What a collaborator may change without the agent: files and saved memory.
#: Background threads, port forwarding and re-running commands skip the driver
#: seat and the approval cards, so they stay with the owner.
_DRIVE_PREFIXES = ("/workspace/file", "/workspace/memory/")

#: Answering and assigning a queue item: the handler also checks the person's ceiling (#876).
_QUEUE_ROUTE = re.compile(
    r"^/workspace/super/(threads/inbox/[^/]+/(resolve|assign)|inbox/resolve)$"
)


def http_action(method: str, path: str) -> str | None:
    """Return the action a request needs, or ``None`` for a route with its own rules.

    A route this table does not know needs ``admin``, so a new route is closed
    to invited people until someone decides otherwise.
    """
    if path == "/" or path.startswith(_OPEN_PREFIXES):
        return None
    if method in {"GET", "HEAD", "OPTIONS"}:
        return "view" if path.startswith(_VIEW_PREFIXES) else "admin"
    if path.startswith(_DRIVE_PREFIXES) or _QUEUE_ROUTE.match(path):
        return "drive"
    return "admin"


def _is_loopback(host: str | None) -> bool:
    if not host:
        return False
    try:
        return ipaddress.ip_address(host).is_loopback
    except ValueError:
        return host == "localhost"


@dataclass
class PeopleGate:
    """Finds the person behind a request and says whether they may do it.

    Args:
        auth: The bridge's sessions and cookies.
        store: Invites and people.
        settings: Returns the ``[multiplayer]`` settings in force.
    """

    auth: ACPTransportAuth
    store: PeopleStore
    settings: Callable[[], MultiplayerSettings]

    @property
    def cookie_name(self) -> str:
        """Name of the cookie that holds a person's secret."""
        return self.auth.cookie_name.replace("af_acp_session", "af_acp_person")

    def person(self, cookies: Mapping[str, str], authorization: str | None) -> Person | None:
        """Return the invited person behind a request, or ``None`` for the owner.

        A request with no valid sign-in also gives ``None``: the route's own
        check refuses it.

        Raises:
            Revoked: The session belongs to a person who is no longer let in.
        """
        if self.auth.verify_bearer(authorization):
            return None
        sid = cookies.get(self.auth.cookie_name)
        record = self.auth.get_session(sid)
        if record is None or not record.person_id:
            return None
        person = self.store.get(record.person_id) if self.settings().enabled else None
        if person is None:
            self.auth.revoke_session(sid)
            raise Revoked
        return person

    def resuming(self, cookies: Mapping[str, str]) -> Person | None:
        """Return the invited person whose browser asks for a new session, if any.

        The session cookie wins, so a browser keeps the identity it has. Without
        one, the person cookie signs the browser in again.

        Raises:
            Revoked: The browser belongs to a person who is no longer let in.
        """
        person = self.person(cookies, None)
        if person is not None or self.auth.get_session(cookies.get(self.auth.cookie_name)):
            return person
        secret = cookies.get(self.cookie_name)
        if not secret:
            return None
        person = self.store.by_secret(secret) if self.settings().enabled else None
        if person is None:
            raise Revoked
        return person

    def viewer_can_stop(self) -> bool:
        """The owner's choice on whether a viewer may stop a turn."""
        return self.settings().viewer_can_stop

    def two_person(self) -> frozenset[str]:
        """The approval categories the owner wants two different people for."""
        return frozenset(self.settings().two_person)

    def allows(self, person: Person | None, action: str) -> bool:
        """Return True when *person* may do *action* under the owner's settings."""
        if person is None:
            return True
        return authorize(person, action, viewer_can_stop=self.viewer_can_stop())

    def may_sign_in_from(self, host: str | None, *, forwarded: bool = False) -> bool:
        """Return True when a person's secret is safe on the way from *host*.

        A request a proxy passed on is not local, whatever address it comes from.
        """
        if self.auth.tls_enabled or self.settings().behind_tls_proxy:
            return True
        return _is_loopback(host) and not forwarded

    def ws_person(self, ws: WebSocket, action: str) -> tuple[Person | None, int | None]:
        """Return the person behind a WebSocket, and a close code when they may not open it."""
        try:
            person = self.person(ws.cookies, ws.headers.get("authorization"))
        except Revoked:
            return None, 4401
        return person, None if self.allows(person, action) else 4403

    def lookup_for(self, person: Person | None) -> Callable[[], Person | None]:
        """Return a function that gives *person* as they are now, for a long connection.

        Raises:
            Revoked: From the returned function, once the person is no longer let in.
        """
        if person is None:
            return lambda: None

        read_at = 0.0
        current: Person | None = person

        def _current() -> Person | None:
            # A session's events ask this often: read the file at most twice a second.
            nonlocal read_at, current
            if time.monotonic() - read_at > _RECHECK_SECONDS:
                current = self.store.get(person.id) if self.settings().enabled else None
                read_at = time.monotonic()
            if current is None:
                raise Revoked
            return current

        return _current

    def still_let_in(self, person: Person | None, action: str) -> Callable[[], bool]:
        """Return a check that *person* may still do *action*, for a long connection."""
        lookup = self.lookup_for(person)

        def _check() -> bool:
            try:
                return self.allows(lookup(), action)
            except Revoked:
                return False

        return _check


def cached_settings(
    config_loader: Callable[[], Any], *, seconds: float = 2.0
) -> Callable[[], MultiplayerSettings]:
    """Return the ``[multiplayer]`` settings, read again at most every *seconds*.

    A configuration that cannot be read turns sharing off.
    """
    state: dict[str, Any] = {"at": 0.0, "value": MultiplayerSettings()}

    def _settings() -> MultiplayerSettings:
        now = time.monotonic()
        if now - state["at"] >= seconds or state["at"] == 0.0:
            try:
                state["value"] = config_loader().multiplayer
            except Exception:  # noqa: BLE001 - a broken config must not open the bridge
                state["value"] = MultiplayerSettings()
            state["at"] = now
        return cast("MultiplayerSettings", state["value"])

    return _settings


class RedeemInvite(BaseModel):
    """The token of an invite link."""

    token: str = Field(min_length=20, max_length=200)


def person_payload(person: Person | None) -> dict[str, Any] | None:
    """What Studio learns about who it is signed in as; ``None`` for the owner."""
    if person is None:
        return None
    return {"id": person.id, "name": person.name, "role": person.role}


def attach_people_middleware(app: FastAPI, gate: PeopleGate) -> None:
    """Refuse what an invited person's role does not allow, on every HTTP route."""

    @app.middleware("http")
    async def _people(request: Request, call_next: Any) -> Any:
        action = http_action(request.method, request.url.path)
        if action is None:
            return await call_next(request)
        try:
            person = gate.person(request.cookies, request.headers.get("authorization"))
        except Revoked:
            return JSONResponse({"detail": "Authentication required"}, status_code=401)
        if not gate.allows(person, action):
            role = person.role if person is not None else ""
            return JSONResponse(
                {"detail": f"Your role ({role}) does not allow this."}, status_code=403
            )
        # Handlers that decide per item read who asks from here; the queue's view reads `asking`.
        request.state.asking_person = person
        token = asking.set(person)
        try:
            return await call_next(request)
        finally:
            asking.reset(token)


def register_invite_route(
    app: FastAPI,
    gate: PeopleGate,
    session_response: Callable[[Person], JSONResponse],
) -> None:
    """Add ``POST /auth/invite``: redeem an invite and sign its browser in as that person."""

    @app.post("/auth/invite")
    async def redeem_invite(request: Request, body: RedeemInvite) -> JSONResponse:
        if not gate.settings().enabled:
            raise HTTPException(status_code=403, detail="Sharing is turned off on this Studio.")
        forwarded = any(name in request.headers for name in _FORWARDED_HEADERS)
        if not gate.may_sign_in_from(
            request.client.host if request.client else None, forwarded=forwarded
        ):
            raise HTTPException(
                status_code=403,
                detail="Invites work only over HTTPS, or on the computer that runs Studio.",
            )
        try:
            person, secret = gate.store.redeem(body.token)
        except PeopleError as exc:
            raise HTTPException(status_code=401, detail=str(exc)) from exc
        response = session_response(person)
        response.set_cookie(
            key=gate.cookie_name,
            value=secret,
            max_age=PERSON_COOKIE_MAX_AGE,
            httponly=True,
            secure=gate.auth.tls_enabled or gate.settings().behind_tls_proxy,
            samesite="strict",
            path=PERSON_COOKIE_PATH,
        )
        return response


__all__ = [
    "PERSON_COOKIE_PATH",
    "PeopleGate",
    "Revoked",
    "attach_people_middleware",
    "cached_settings",
    "http_action",
    "person_payload",
    "register_invite_route",
]
