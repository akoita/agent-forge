"""Authenticated FastAPI WebSocket/HTTP transport for ACP and workspace companion API."""

from __future__ import annotations

import asyncio
import contextlib
import hmac
import logging
import os
import secrets
import time
from collections import defaultdict, deque
from dataclasses import dataclass
from pathlib import Path
from typing import TYPE_CHECKING, Any, Literal
from urllib.parse import unquote

try:
    from fastapi import FastAPI, HTTPException, Request, WebSocket, WebSocketDisconnect
    from fastapi.responses import FileResponse, JSONResponse, Response
except ImportError as exc:
    msg = (
        "ACP WebSocket/HTTP transport requires optional dependencies. "
        "Install with: pip install 'agent-forge[service]'"
    )
    raise ImportError(msg) from exc

from pydantic import BaseModel, ConfigDict, Field

from agent_forge import __version__
from agent_forge.acp.activity import register_activity_route
from agent_forge.acp.browser_signin import COOKIE_MAX_AGE
from agent_forge.acp.preview import PREVIEW_HOST, PortForwarder, PreviewError
from agent_forge.acp.provider_keys import ProviderKeyService, register_provider_key_routes
from agent_forge.acp.sandbox_images import register_sandbox_image_routes
from agent_forge.acp.scratch import (
    SCRATCH_NAME,
    ensure_scratch_root,
    is_conversation_folder,
    scratch_root,
)
from agent_forge.acp.server_shared import running_turns
from agent_forge.acp.studio_layout import LayoutStore, StudioLayout, register_layout_routes
from agent_forge.acp.studio_open_projects import OpenProjects, register_shown_route
from agent_forge.acp.terminal import WorkspaceTerminalSession
from agent_forge.acp.ws_connections import register_connection_routes
from agent_forge.acp.ws_extensions import register_extension_routes
from agent_forge.acp.ws_factory import register_factory_report_route
from agent_forge.acp.ws_merged import register_merged_changes_route
from agent_forge.acp.ws_people import (
    PERSON_COOKIE_PATH,
    PeopleGate,
    Revoked,
    attach_people_middleware,
    cached_settings,
    person_payload,
    register_invite_route,
)
from agent_forge.acp.ws_super_routes import (
    _register_folder_routes,
    _register_kept_work_routes,
    _register_swarm_action_routes,
    _register_swarm_routes,
    _register_thread_action_routes,
    _register_thread_batch_routes,
    _register_thread_inbox_routes,
    _register_thread_landing_routes,
    _register_thread_message_routes,
    _register_thread_routes,
    _register_workspace_super_routes,
)
from agent_forge.acp.ws_workspace import (
    PROJECT_HEADER,
    PROJECT_QUERY_KEY,
    WorkspaceHolder,
    _list_host_directories,
)
from agent_forge.agent.memory import RepoMemoryStore
from agent_forge.agent.session import SessionStore
from agent_forge.config import load_config
from agent_forge.llm.credentials import CredentialStore
from agent_forge.orchestration.session_hub import SessionHub
from agent_forge.people import PeopleStore, Person
from agent_forge.sandbox.image_build import SandboxImageBuilder
from agent_forge.sandbox.warm import DEFAULT_SESSION_IDLE_TIMEOUT_SECONDS, WarmSandboxPool
from agent_forge.super_agent.super_dispatch import DispatchFn, SuperDispatchRunner
from agent_forge.super_agent.super_swarms import SwarmService
from agent_forge.super_agent.super_threads import ThreadService
from agent_forge.workspace_files import PayloadTooLargeError

if TYPE_CHECKING:
    from collections.abc import AsyncIterator, Callable

    from agent_forge.acp.browser_signin import BrowserSignIn, BrowserSignInStore
    from agent_forge.acp.server import ACPServer
    from agent_forge.acp.workspace import WorkspaceBridge
    from agent_forge.config import ForgeConfig

_logger = logging.getLogger(__name__)

DEFAULT_TOKEN_ENV_VAR = "AGENT_FORGE_ACP_TOKEN"  # noqa: S105 — env var name, not a secret
DEFAULT_ALLOWED_ORIGINS: tuple[str, ...] = (
    "http://127.0.0.1:5173",
    "http://localhost:5173",
)
_FORBIDDEN_QUERY_TOKEN_KEYS = frozenset({"token", "api_key", "access_token", "auth"})
_CSP_POLICY = (
    "default-src 'self'; script-src 'self'; object-src 'none'; "
    "frame-ancestors 'none'; base-uri 'self'"
)
_STUDIO_CSP_POLICY = (
    "default-src 'self'; script-src 'self'; style-src 'self' 'unsafe-inline'; "
    "img-src 'self' data:; worker-src 'self' blob:; connect-src 'self' ws: wss:; "
    # The preview pane frames forwarded sandbox servers, each on its own
    # loopback origin, so they cannot read Studio's session.
    f"frame-src http://{PREVIEW_HOST}:*; "
    "object-src 'none'; frame-ancestors 'none'; base-uri 'self'"
)

# Workspace images can be SVG; if one is opened as a page, the sandbox stops
# its scripts from running on Studio's origin.
_IMAGE_CSP_POLICY = "default-src 'none'; style-src 'unsafe-inline'; sandbox"


class WriteFileBody(BaseModel):
    """Request body for writing a workspace file."""

    model_config = ConfigDict(extra="forbid")

    path: str = Field(min_length=1, max_length=1024)
    content: str


class MemoryAddBody(BaseModel):
    """Request body for adding a persistent repository memory entry."""

    model_config = ConfigDict(extra="forbid")

    text: str = Field(min_length=1, max_length=2000)
    category: str = Field(default="general", max_length=64)


class MemoryRemoveBody(BaseModel):
    """Request body for removing a repository memory entry by ID or prefix."""

    model_config = ConfigDict(extra="forbid")

    entry_id: str = Field(min_length=1, max_length=64)


class ForwardPortBody(BaseModel):
    """Request body for forwarding a sandbox port to a loopback preview URL."""

    model_config = ConfigDict(extra="forbid")

    port: int = Field(ge=1, le=65535)
    session_id: str | None = Field(default=None, alias="sessionId", max_length=128)


class RerunCommandBody(BaseModel):
    """Request body for running a command again in a session's sandbox."""

    model_config = ConfigDict(extra="forbid", populate_by_name=True)

    session_id: str = Field(alias="sessionId", min_length=1, max_length=128)
    command: str = Field(min_length=1, max_length=8_000)


class OpenWorkspaceBody(BaseModel):
    """Request body for opening (and optionally creating) a Studio workspace folder."""

    model_config = ConfigDict(extra="forbid")

    path: str = Field(min_length=1, max_length=4096)
    create: bool = False


@dataclass
class _SessionRecord:
    expires_at: float
    csrf_token: str
    browser_id: str = ""
    # Set for an invited person; empty for the owner (RFC-018).
    person_id: str = ""


class SlidingWindowRateLimiter:
    """In-memory per-client sliding-window request rate limiter."""

    def __init__(self, *, max_requests: int = 120, window_seconds: float = 60.0) -> None:
        self._max_requests = max(1, max_requests)
        self._window_seconds = max(1.0, window_seconds)
        self._hits: dict[str, deque[float]] = defaultdict(deque)

    def allow(self, client_key: str) -> bool:
        """Record one attempt for *client_key* and return True if within quota."""
        now = time.monotonic()
        cutoff = now - self._window_seconds
        bucket = self._hits[client_key]
        while bucket and bucket[0] <= cutoff:
            bucket.popleft()
        if len(bucket) >= self._max_requests:
            return False
        bucket.append(now)
        return True


class ACPTransportAuth:
    """Bearer + CSPRNG HttpOnly cookie + CSRF authenticator for the ACP bridge."""

    def __init__(
        self,
        *,
        bearer_token: str | None = None,
        token_env_var: str = DEFAULT_TOKEN_ENV_VAR,
        session_ttl_seconds: int = 3600,
        tls_enabled: bool = False,
        allowed_origins: tuple[str, ...] = DEFAULT_ALLOWED_ORIGINS,
        browsers: BrowserSignInStore | None = None,
        cookie_suffix: str = "",
    ) -> None:
        """Set up the authenticator.

        ``browsers`` remembers signed-in browsers across restarts; without it a
        sign-in ends with the process. ``cookie_suffix`` keeps the cookies of two
        bridges on one host apart, because cookies ignore ports.
        """
        env_token = os.environ.get(token_env_var, "").strip() if token_env_var else ""
        if bearer_token is not None and bearer_token.strip():
            self._bearer_token = bearer_token.strip()
            self.ephemeral = False
        elif env_token:
            self._bearer_token = env_token
            self.ephemeral = False
        else:
            # TODO(security): set AGENT_FORGE_ACP_TOKEN in multi-instance setups
            _logger.warning("Generating ephemeral ACP transport bearer token (instance-isolated).")
            self._bearer_token = secrets.token_urlsafe(32)
            self.ephemeral = True
        self._session_ttl = max(60, session_ttl_seconds)
        self._tls_enabled = tls_enabled
        # TODO(security): enable tls_enabled=True behind HTTPS outside local loopback dev
        prefix = "__Host-" if tls_enabled else ""
        self._cookie_name = f"{prefix}af_acp_session{cookie_suffix}"
        # Not "__Host-": that prefix requires Path=/, and this cookie is scoped.
        self._browser_cookie_name = f"af_acp_browser{cookie_suffix}"
        self.browsers = browsers
        self._allowed_origins = frozenset(
            origin.rstrip("/") for origin in allowed_origins if origin.strip() and origin != "*"
        )
        self._sessions: dict[str, _SessionRecord] = {}
        self._launch_tokens: dict[str, float] = {}

    @property
    def bearer_token(self) -> str:
        """Active bridge bearer token (never logged or returned over HTTP)."""
        return self._bearer_token

    @property
    def cookie_name(self) -> str:
        """Configured session cookie name."""
        return self._cookie_name

    @property
    def browser_cookie_name(self) -> str:
        """Name of the cookie that remembers a signed-in browser."""
        return self._browser_cookie_name

    @property
    def session_ttl_seconds(self) -> int:
        """Session lifetime in seconds."""
        return self._session_ttl

    @property
    def tls_enabled(self) -> bool:
        """Whether Secure cookies and __Host- prefix are active."""
        return self._tls_enabled

    def is_origin_allowed(self, origin: str | None) -> bool:
        """Validate an HTTP or WebSocket ``Origin`` header when provided."""
        if origin is None or not origin.strip():
            return True
        return origin.rstrip("/") in self._allowed_origins

    def has_forbidden_query_token(self, query_keys: Any) -> bool:
        """Reject any credentials passed via URL query parameters."""
        return any(str(k).lower() in _FORBIDDEN_QUERY_TOKEN_KEYS for k in query_keys)

    def verify_bearer(self, auth_header: str | None) -> bool:
        """Constant-time validation for an ``Authorization: Bearer ...`` header."""
        if not auth_header:
            return False
        scheme, _, token = auth_header.partition(" ")
        if scheme.lower() != "bearer" or not token.strip():
            return False
        return hmac.compare_digest(token.strip(), self._bearer_token)

    def add_launch_token(self, token: str, ttl_seconds: float = 300.0) -> None:
        """Accept ``token`` once, within ``ttl_seconds``, in place of the bearer token.

        ``agent-forge studio`` opens the browser on a link that carries this
        single-use token instead of the real one. A sandboxed browser (snap,
        Flatpak, WSL) can open an ``http://`` link but often not a private file,
        and a token seen on the launcher's command line is dead once used.
        """
        if token.strip():
            self._launch_tokens[token.strip()] = time.monotonic() + max(1.0, ttl_seconds)

    def consume_launch_token(self, auth_header: str | None) -> bool:
        """Accept a ``Bearer`` launch token once and forget it; False otherwise."""
        if not auth_header or not self._launch_tokens:
            return False
        scheme, _, token = auth_header.partition(" ")
        token = token.strip()
        if scheme.lower() != "bearer" or not token:
            return False
        now = time.monotonic()
        for candidate, expires_at in list(self._launch_tokens.items()):
            if now >= expires_at:
                self._launch_tokens.pop(candidate, None)
            elif hmac.compare_digest(candidate, token):
                self._launch_tokens.pop(candidate, None)
                return True
        return False

    def create_session(self, browser_id: str = "", person_id: str = "") -> tuple[str, str]:
        """Issue a CSPRNG session token and bound CSRF token.

        ``browser_id`` ties it to a remembered browser and ``person_id`` to an
        invited person; a session with neither is the owner's.
        """
        self._prune_expired()
        sid = secrets.token_urlsafe(32)
        csrf = secrets.token_urlsafe(24)
        self._sessions[sid] = _SessionRecord(
            expires_at=time.monotonic() + self._session_ttl,
            csrf_token=csrf,
            browser_id=browser_id,
            person_id=person_id,
        )
        return sid, csrf

    def get_session(self, sid: str | None) -> _SessionRecord | None:
        """Return valid active session record, pruning if expired."""
        if not sid:
            return None
        rec = self._sessions.get(sid)
        if rec is None:
            return None
        if time.monotonic() >= rec.expires_at:
            self._sessions.pop(sid, None)
            return None
        return rec

    def revoke_session(self, sid: str | None) -> None:
        """Invalidate an active browser session immediately."""
        if sid:
            self._sessions.pop(sid, None)

    def remember_browser(self, known_token: str | None) -> BrowserSignIn | None:
        """Remember a browser that just signed in, replacing the sign-in it had."""
        if self.browsers is None:
            return None
        known = self.browsers.renew(known_token)
        if known is not None:
            self.forget_browser(known.id)
        return self.browsers.remember()

    def resume(
        self, sid: str | None, browser_token: str | None
    ) -> tuple[BrowserSignIn | None, str] | None:
        """End session *sid* and say whether the browser may get a new one.

        Returns the remembered browser, if its token was presented, and the browser
        id the new session belongs to; ``None`` when neither cookie is valid.
        """
        session = self.get_session(sid)
        self.revoke_session(sid)
        browser = self.browsers.renew(browser_token) if self.browsers is not None else None
        if browser is not None:
            return browser, browser.id
        # An invited person's session never becomes the owner's.
        if session is None or session.person_id:
            return None
        # Renewing a session must not outlive the sign-in it belongs to.
        ended = (
            self.browsers is not None
            and session.browser_id != ""
            and not self.browsers.is_active(session.browser_id)
        )
        return None if ended else (None, session.browser_id)

    def sign_out(self, sid: str | None) -> None:
        """End a session, its remembered browser and that browser's other sessions."""
        rec = self._sessions.get(sid) if sid else None
        self.revoke_session(sid)
        if rec is not None and rec.browser_id:
            self.forget_browser(rec.browser_id)

    def forget_browser(self, browser_id: str) -> None:
        """Forget a remembered browser and end every session it holds."""
        if self.browsers is not None:
            self.browsers.forget(browser_id)
        for sid, rec in list(self._sessions.items()):
            if rec.browser_id == browser_id:
                self._sessions.pop(sid, None)

    def _prune_expired(self) -> None:
        now = time.monotonic()
        expired = [sid for sid, rec in self._sessions.items() if now >= rec.expires_at]
        for sid in expired:
            self._sessions.pop(sid, None)

    def authenticate_http(
        self,
        request: Request,
        *,
        require_csrf: bool = False,
    ) -> str:
        """Authenticate an HTTP request via Bearer token or session cookie (+ CSRF on POST).

        Returns ``"bearer"`` or ``"cookie"``. Raises HTTPException(401/403) on failure.
        """
        if self.has_forbidden_query_token(request.query_params.keys()):
            raise HTTPException(status_code=401, detail="Credentials in URL query are forbidden")
        if self.verify_bearer(request.headers.get("authorization")):
            return "bearer"
        sid = request.cookies.get(self._cookie_name)
        rec = self.get_session(sid)
        if rec is None:
            raise HTTPException(status_code=401, detail="Authentication required")
        if require_csrf:
            csrf_hdr = request.headers.get("x-csrf-token", "")
            if not csrf_hdr or not hmac.compare_digest(csrf_hdr, rec.csrf_token):
                raise HTTPException(status_code=403, detail="Invalid or missing CSRF token")
        return "cookie"

    def authenticate_websocket(self, ws: WebSocket) -> int | None:
        """Validate Origin and credentials for a WebSocket upgrade.

        Returns ``None`` on success or a close code (``4401`` / ``4403``) on failure.
        """
        if self.has_forbidden_query_token(ws.query_params.keys()):
            return 4401
        if not self.is_origin_allowed(ws.headers.get("origin")):
            return 4403
        if self.verify_bearer(ws.headers.get("authorization")):
            return None
        sid = ws.cookies.get(self._cookie_name)
        if self.get_session(sid) is not None:
            return None
        return 4401


class _WebSocketLineReader:
    """Async newline reader backed by a FastAPI WebSocket text channel."""

    def __init__(self, ws: WebSocket) -> None:
        self._ws = ws
        self._buffered: deque[bytes] = deque()

    async def readline(self) -> bytes:
        if self._buffered:
            return self._buffered.popleft()
        try:
            text = await self._ws.receive_text()
        except WebSocketDisconnect:
            return b""
        lines = text.splitlines()
        if not lines:
            return b"\n"
        for line in lines:
            self._buffered.append((line + "\n").encode("utf-8"))
        return self._buffered.popleft()


class _WebSocketLineWriter:
    """Async line writer buffering bytes written by ACPServer and sending over WebSocket."""

    def __init__(self, ws: WebSocket) -> None:
        self._ws = ws
        self._buffer = bytearray()

    def write(self, data: bytes) -> None:
        self._buffer.extend(data)

    async def drain(self) -> None:
        while b"\n" in self._buffer:
            line, _, rest = self._buffer.partition(b"\n")
            self._buffer = bytearray(rest)
            text = line.decode("utf-8", errors="replace").strip()
            if text:
                await self._ws.send_text(text)

    def close(self) -> None:
        self._buffer.clear()


RATE_LIMIT_DETAIL = (
    "Too many requests to Studio's local server. This is agent-forge's own request "
    "limit, not your model provider's. Wait a few seconds and try again."
)
# Signed-in clients get this many times the anonymous quota.
SIGNED_IN_RATE_MULTIPLIER = 20


def _attach_security_middleware(
    app: FastAPI,
    auth: ACPTransportAuth,
    limiter: SlidingWindowRateLimiter,
    *,
    has_studio_ui: bool = False,
    session_limiter: SlidingWindowRateLimiter | None = None,
) -> None:
    signed_in_limiter = session_limiter or limiter

    @app.middleware("http")
    async def _security_and_rate_limit(request: Request, call_next: Any) -> Any:
        origin = request.headers.get("origin")
        if origin and not auth.is_origin_allowed(origin):
            return JSONResponse({"detail": "Origin not allowed"}, status_code=403)
        client_key = request.client.host if request.client else "local"
        # A signed-in Studio polls several endpoints at once; it gets a far higher
        # quota than an unauthenticated caller, which the limiter exists to slow.
        signed_in = auth.get_session(
            request.cookies.get(auth.cookie_name)
        ) is not None or auth.verify_bearer(request.headers.get("authorization"))
        allowed = signed_in_limiter.allow(client_key) if signed_in else limiter.allow(client_key)
        if not allowed:
            return JSONResponse({"detail": RATE_LIMIT_DETAIL}, status_code=429)
        response = await call_next(request)
        is_ui_route = has_studio_ui and (
            request.url.path == "/" or request.url.path.startswith("/assets/")
        )
        if is_ui_route:
            csp = _STUDIO_CSP_POLICY
        elif request.url.path == "/workspace/image":
            csp = _IMAGE_CSP_POLICY
        else:
            csp = _CSP_POLICY
        response.headers["Content-Security-Policy"] = csp
        response.headers["X-Content-Type-Options"] = "nosniff"
        response.headers["X-Frame-Options"] = "DENY"
        response.headers["Permissions-Policy"] = "camera=(), microphone=(), geolocation=()"
        response.headers["Cache-Control"] = "no-store"
        if origin and auth.is_origin_allowed(origin):
            response.headers["Access-Control-Allow-Origin"] = origin
            response.headers["Access-Control-Allow-Credentials"] = "true"
            response.headers["Access-Control-Allow-Methods"] = "GET, POST"
            response.headers["Access-Control-Allow-Headers"] = (
                "Authorization, Content-Type, X-CSRF-Token, X-Agent-Forge-Project"
            )
            response.headers["Vary"] = "Origin"
        return response


def _attach_project_scope_middleware(app: FastAPI, workspace: WorkspaceHolder) -> None:
    """Bind each HTTP request to the project it names in a header or the query."""

    @app.middleware("http")
    async def _project_scope(request: Request, call_next: Any) -> Any:
        header = request.headers.get(PROJECT_HEADER)
        named = unquote(header) if header else request.query_params.get(PROJECT_QUERY_KEY)
        try:
            with workspace.scope(named):
                return await call_next(request)
        except LookupError as exc:
            return JSONResponse({"detail": str(exc)}, status_code=409)


def _projects_payload(
    workspace: WorkspaceHolder, layouts: LayoutStore, opened: OpenProjects
) -> dict[str, Any]:
    """Open projects plus recently used folders that still exist, newest first."""
    open_roots = workspace.projects
    open_set = {str(root) for root in open_roots}
    scratch = scratch_root()
    recent = [
        path
        for path in layouts.recent_workspaces()
        if path not in open_set
        and path != str(scratch)
        and not is_conversation_folder(path)
        and Path(path).is_dir()
    ]
    default = workspace.default_root
    return {
        "projects": [
            {
                "root": str(root),
                **(
                    {"name": SCRATCH_NAME, "scratch": True}
                    if root == scratch
                    else {"name": root.name or str(root)}
                ),
                **({"session": session} if (session := opened.session(root)) else {}),
            }
            for root in open_roots
        ],
        "defaultProject": str(default) if default is not None else None,
        "recent": [{"root": path, "name": Path(path).name or path} for path in recent],
    }


# The remembered-browser cookie goes only to the sign-in routes under this path.
_BROWSER_COOKIE_PATH = "/auth/session"


def _session_response(
    auth: ACPTransportAuth,
    workspace: WorkspaceHolder,
    *,
    browser: BrowserSignIn | None = None,
    browser_id: str = "",
    person: Person | None = None,
) -> JSONResponse:
    """Issue a new browser session: an HttpOnly cookie plus the CSRF token in the body.

    With *person* the session is that invited person's, and never the owner's.
    """
    if person is not None:
        sid, csrf = auth.create_session(person_id=person.id)
    else:
        sid, csrf = auth.create_session(browser.id if browser is not None else browser_id)
    resp = JSONResponse(
        {
            "csrfToken": csrf,
            "person": person_payload(person),
            "expiresIn": auth.session_ttl_seconds,
            "workspaceRoot": str(workspace.root) if workspace.root is not None else None,
            "suggestedWorkspace": str(workspace.suggested_path),
        },
        status_code=200,
    )
    resp.set_cookie(
        key=auth.cookie_name,
        value=sid,
        max_age=auth.session_ttl_seconds,
        httponly=True,
        secure=auth.tls_enabled,
        samesite="strict",
        path="/",
    )
    if browser is not None and browser.token:
        resp.set_cookie(
            key=auth.browser_cookie_name,
            value=browser.token,
            max_age=COOKIE_MAX_AGE,
            httponly=True,
            secure=auth.tls_enabled,
            samesite="strict",
            path=_BROWSER_COOKIE_PATH,
        )
    return resp


def _resume_as_person(
    request: Request, auth: ACPTransportAuth, workspace: WorkspaceHolder, gate: PeopleGate
) -> JSONResponse | None:
    """Renew an invited person's session as theirs; ``None`` for any other browser."""
    try:
        person = gate.resuming(request.cookies)
    except Revoked:
        raise HTTPException(status_code=401, detail="No active session") from None
    if person is None:
        return None
    auth.revoke_session(request.cookies.get(auth.cookie_name))
    return _session_response(auth, workspace, person=person)


def _register_auth_and_health_routes(
    app: FastAPI,
    auth: ACPTransportAuth,
    workspace: WorkspaceHolder,
    gate: PeopleGate,
) -> None:
    register_invite_route(
        app, gate, lambda person: _session_response(auth, workspace, person=person)
    )

    @app.get("/healthz")
    async def healthz() -> dict[str, str]:
        return {"status": "ok", "version": __version__}

    @app.post("/auth/session")
    async def create_auth_session(request: Request) -> JSONResponse:
        if auth.has_forbidden_query_token(request.query_params.keys()):
            raise HTTPException(status_code=401, detail="Credentials in URL query are forbidden")
        header = request.headers.get("authorization")
        if not (auth.verify_bearer(header) or auth.consume_launch_token(header)):
            raise HTTPException(status_code=401, detail="Bearer token required")
        browser = auth.remember_browser(request.cookies.get(auth.browser_cookie_name))
        return _session_response(auth, workspace, browser=browser)

    @app.post("/auth/session/resume")
    async def resume_auth_session(request: Request) -> JSONResponse:
        """Renew the session of a signed-in or remembered browser, without the token.

        Both cookies are ``HttpOnly`` and ``SameSite=Strict``, and the origin middleware
        rejects foreign origins, so only Studio's own page can call this.
        """
        if auth.has_forbidden_query_token(request.query_params.keys()):
            raise HTTPException(status_code=401, detail="Credentials in URL query are forbidden")
        if (as_person := _resume_as_person(request, auth, workspace, gate)) is not None:
            return as_person
        resumed = auth.resume(
            request.cookies.get(auth.cookie_name), request.cookies.get(auth.browser_cookie_name)
        )
        if resumed is None:
            raise HTTPException(status_code=401, detail="No active session")
        browser, browser_id = resumed
        return _session_response(auth, workspace, browser=browser, browser_id=browser_id)

    @app.post("/auth/logout")
    async def logout_auth_session(request: Request) -> JSONResponse:
        auth.authenticate_http(request, require_csrf=True)
        auth.sign_out(request.cookies.get(auth.cookie_name))
        resp = JSONResponse({"status": "logged_out"}, status_code=200)
        resp.delete_cookie(key=auth.cookie_name, path="/")
        resp.delete_cookie(key=auth.browser_cookie_name, path=_BROWSER_COOKIE_PATH)
        resp.delete_cookie(key=gate.cookie_name, path=PERSON_COOKIE_PATH)
        return resp


def _register_rerun_route(
    app: FastAPI,
    auth: ACPTransportAuth,
    forwarder: PortForwarder,
) -> None:
    @app.post("/preview/rerun")
    async def preview_rerun(request: Request, body: RerunCommandBody) -> dict[str, Any]:
        auth.authenticate_http(request, require_csrf=True)
        try:
            return await forwarder.run_command(body.session_id, body.command)
        except PreviewError as exc:
            raise HTTPException(status_code=409, detail=str(exc)) from exc


def _register_preview_routes(
    app: FastAPI,
    auth: ACPTransportAuth,
    forwarder: PortForwarder,
) -> None:
    @app.get("/preview/ports")
    async def preview_ports(request: Request) -> dict[str, Any]:
        auth.authenticate_http(request)
        return {
            "ports": await forwarder.list_ports(),
            "processes": await forwarder.list_processes(),
        }

    @app.get("/preview/processes/{session_id}/{process_id}/log")
    async def preview_process_log(
        request: Request, session_id: str, process_id: str
    ) -> dict[str, Any]:
        auth.authenticate_http(request)
        try:
            return await forwarder.read_log(session_id, process_id)
        except PreviewError as exc:
            raise HTTPException(status_code=404, detail=str(exc)) from exc

    @app.post("/preview/processes/{session_id}/{process_id}/stop")
    async def preview_process_stop(
        request: Request, session_id: str, process_id: str
    ) -> dict[str, Any]:
        auth.authenticate_http(request, require_csrf=True)
        try:
            await forwarder.stop_process(session_id, process_id)
        except PreviewError as exc:
            raise HTTPException(status_code=404, detail=str(exc)) from exc
        return {"stopped": True}

    @app.post("/preview/stop-port")
    async def preview_stop_port(request: Request, body: ForwardPortBody) -> dict[str, Any]:
        auth.authenticate_http(request, require_csrf=True)
        try:
            await forwarder.stop_port(body.port, body.session_id)
        except PreviewError as exc:
            raise HTTPException(status_code=404, detail=str(exc)) from exc
        return {"stopped": True}

    @app.post("/preview/forward")
    async def preview_forward(request: Request, body: ForwardPortBody) -> dict[str, Any]:
        auth.authenticate_http(request, require_csrf=True)
        try:
            url = await forwarder.forward(body.port, body.session_id)
        except PreviewError as exc:
            raise HTTPException(status_code=404, detail=str(exc)) from exc
        return {"port": body.port, "url": url}


class CloseProjectBody(BaseModel):
    """Body of ``POST /workspace/projects/close``."""

    model_config = ConfigDict(extra="forbid")

    path: str = Field(min_length=1, max_length=4096)


def _register_workspace_select_routes(
    app: FastAPI,
    auth: ACPTransportAuth,
    workspace: WorkspaceHolder,
    sandbox_pool: WarmSandboxPool,
    layouts: LayoutStore,
    opened: OpenProjects,
) -> None:
    @app.get("/workspace/current")
    async def workspace_current(request: Request) -> dict[str, Any]:
        auth.authenticate_http(request)
        return {
            "workspaceRoot": str(workspace.root) if workspace.root is not None else None,
            "suggestedWorkspace": str(workspace.suggested_path),
        }

    @app.get("/workspace/browse")
    async def workspace_browse(request: Request, path: str = "") -> dict[str, Any]:
        auth.authenticate_http(request)
        target = path or str(workspace.suggested_path)
        try:
            return await asyncio.to_thread(_list_host_directories, target)
        except ValueError as exc:
            raise HTTPException(status_code=400, detail=str(exc)) from exc

    @app.post("/workspace/open")
    async def workspace_open(request: Request, body: OpenWorkspaceBody) -> dict[str, Any]:
        auth.authenticate_http(request, require_csrf=True)
        try:
            bridge = await asyncio.to_thread(workspace.open, body.path, create=body.create)
        except (OSError, ValueError) as exc:
            raise HTTPException(status_code=400, detail=str(exc)) from exc
        _logger.info("Studio project opened: %s", bridge.root)
        await asyncio.to_thread(layouts.touch, str(bridge.root))
        await asyncio.to_thread(opened.save)
        # Other open projects keep their sessions and sandboxes.
        return {"workspaceRoot": str(bridge.root)}

    @app.get("/workspace/projects")
    async def workspace_projects(request: Request) -> dict[str, Any]:
        auth.authenticate_http(request)
        return await asyncio.to_thread(_projects_payload, workspace, layouts, opened)

    @app.post("/workspace/projects/close")
    async def workspace_project_close(request: Request, body: CloseProjectBody) -> dict[str, Any]:
        auth.authenticate_http(request, require_csrf=True)
        try:
            root = workspace.close(body.path)
        except LookupError as exc:
            raise HTTPException(status_code=404, detail=str(exc)) from exc
        _logger.info("Studio project closed: %s", root)
        await asyncio.to_thread(opened.save)
        # Busy sandboxes finish their turn; idle ones of this project stop now.
        await sandbox_pool.close_workspace(str(root), nested=root == scratch_root())
        return await asyncio.to_thread(_projects_payload, workspace, layouts, opened)


def _register_workspace_scratch_route(
    app: FastAPI,
    auth: ACPTransportAuth,
    workspace: WorkspaceHolder,
    layouts: LayoutStore,
    opened: OpenProjects,
) -> None:
    @app.post("/workspace/scratch")
    async def workspace_scratch(request: Request) -> dict[str, Any]:
        """Open the view for conversations without a project."""
        auth.authenticate_http(request, require_csrf=True)
        try:
            root = await asyncio.to_thread(ensure_scratch_root)
            bridge = await asyncio.to_thread(workspace.open, str(root))
        except (OSError, ValueError) as exc:
            raise HTTPException(status_code=400, detail=str(exc)) from exc
        # The file list starts closed: there is no project to browse.
        first = StudioLayout(explorerCollapsed=True)
        await asyncio.to_thread(layouts.touch, str(bridge.root), first)
        await asyncio.to_thread(opened.save)
        return {"workspaceRoot": str(bridge.root)}


def _register_workspace_symbol_route(
    app: FastAPI,
    auth: ACPTransportAuth,
    workspace: WorkspaceHolder,
) -> None:
    @app.get("/workspace/symbols")
    async def workspace_symbols(request: Request) -> dict[str, Any]:
        """Definitions in the folder's source files, for Studio's @ picker."""
        auth.authenticate_http(request)
        from agent_forge.agent.repo_map import list_symbols

        symbols, truncated = await asyncio.to_thread(list_symbols, workspace.require().root)
        return {"symbols": symbols, "truncated": truncated}


def _register_workspace_file_routes(
    app: FastAPI,
    auth: ACPTransportAuth,
    workspace: WorkspaceHolder,
) -> None:
    @app.get("/workspace/tree")
    async def workspace_tree(
        request: Request,
        path: str = "",
        max_depth: int = 6,
    ) -> dict[str, Any]:
        auth.authenticate_http(request)
        try:
            entries = await asyncio.to_thread(
                workspace.require().list_tree, path, max_depth=max_depth
            )
        except ValueError as exc:
            raise HTTPException(status_code=400, detail=str(exc)) from exc
        return {"entries": entries}

    @app.get("/workspace/file")
    async def workspace_read_file(request: Request, path: str) -> dict[str, Any]:
        auth.authenticate_http(request)
        try:
            return await asyncio.to_thread(workspace.require().read_file, path)
        except PayloadTooLargeError as exc:
            raise HTTPException(status_code=413, detail=str(exc)) from exc
        except FileNotFoundError as exc:
            raise HTTPException(status_code=404, detail=str(exc)) from exc
        except ValueError as exc:
            raise HTTPException(status_code=400, detail=str(exc)) from exc

    @app.post("/workspace/file")
    async def workspace_write_file(request: Request, body: WriteFileBody) -> dict[str, Any]:
        auth.authenticate_http(request, require_csrf=True)
        try:
            return await asyncio.to_thread(workspace.require().write_file, body.path, body.content)
        except PayloadTooLargeError as exc:
            raise HTTPException(status_code=413, detail=str(exc)) from exc
        except ValueError as exc:
            raise HTTPException(status_code=400, detail=str(exc)) from exc


def _register_workspace_image_route(
    app: FastAPI,
    auth: ACPTransportAuth,
    workspace: WorkspaceHolder,
) -> None:
    @app.get("/workspace/image")
    async def workspace_read_image(request: Request, path: str) -> Response:
        """Serve a workspace image to Studio's Markdown preview."""
        auth.authenticate_http(request)
        try:
            data, media_type = await asyncio.to_thread(workspace.require().read_image, path)
        except PayloadTooLargeError as exc:
            raise HTTPException(status_code=413, detail=str(exc)) from exc
        except FileNotFoundError as exc:
            raise HTTPException(status_code=404, detail=str(exc)) from exc
        except ValueError as exc:
            raise HTTPException(status_code=400, detail=str(exc)) from exc
        # The security middleware adds the sandboxing image CSP and nosniff.
        return Response(content=data, media_type=media_type, headers={"Cache-Control": "no-cache"})


def _register_workspace_git_routes(
    app: FastAPI,
    auth: ACPTransportAuth,
    workspace: WorkspaceHolder,
) -> None:
    @app.get("/workspace/git/status")
    async def workspace_git_status(request: Request) -> dict[str, Any]:
        auth.authenticate_http(request)
        return await workspace.require().git_status()

    @app.post("/workspace/git/check")
    async def workspace_git_check(request: Request) -> dict[str, Any]:
        """Ask the remote for newer commits; the answer has the shape of the status."""
        auth.authenticate_http(request, require_csrf=True)
        return await workspace.require().check_remote()

    @app.get("/workspace/git/diff")
    async def workspace_git_diff(
        request: Request,
        path: str | None = None,
        staged: bool = False,
    ) -> dict[str, Any]:
        auth.authenticate_http(request)
        try:
            return await workspace.require().git_diff(path, staged=staged)
        except ValueError as exc:
            raise HTTPException(status_code=400, detail=str(exc)) from exc


def _serialize_memory_snapshot(store: RepoMemoryStore) -> dict[str, Any]:
    entries = [
        {
            "id": item.id,
            "category": item.category,
            "text": item.text,
            "created_at": item.created_at,
        }
        for item in store.load_entries()
    ]
    raw = store.raw_text()
    return {"path": store.relative_path, "entries": entries, "raw": raw}


def _register_workspace_memory_routes(
    app: FastAPI,
    auth: ACPTransportAuth,
    workspace: WorkspaceHolder,
) -> None:
    def _store() -> RepoMemoryStore:
        return RepoMemoryStore(workspace.require().root)

    @app.get("/workspace/memory")
    async def workspace_memory_list(request: Request) -> dict[str, Any]:
        auth.authenticate_http(request)
        return await asyncio.to_thread(_serialize_memory_snapshot, _store())

    @app.post("/workspace/memory/add")
    async def workspace_memory_add(request: Request, body: MemoryAddBody) -> dict[str, Any]:
        auth.authenticate_http(request, require_csrf=True)
        store = _store()
        try:
            entry, added = await asyncio.to_thread(store.add, body.text, category=body.category)
        except ValueError as exc:
            raise HTTPException(status_code=400, detail=str(exc)) from exc
        snapshot = await asyncio.to_thread(_serialize_memory_snapshot, store)
        return {
            "added": added,
            "entry": {
                "id": entry.id,
                "category": entry.category,
                "text": entry.text,
                "created_at": entry.created_at,
            },
            **snapshot,
        }

    @app.post("/workspace/memory/remove")
    async def workspace_memory_remove(request: Request, body: MemoryRemoveBody) -> dict[str, Any]:
        auth.authenticate_http(request, require_csrf=True)
        store = _store()
        removed = await asyncio.to_thread(store.remove, body.entry_id)
        if not removed:
            raise HTTPException(status_code=404, detail=f"Memory entry not found: {body.entry_id}")
        snapshot = await asyncio.to_thread(_serialize_memory_snapshot, store)
        return {"removed": True, **snapshot}

    @app.post("/workspace/memory/clear")
    async def workspace_memory_clear(request: Request) -> dict[str, Any]:
        auth.authenticate_http(request, require_csrf=True)
        store = _store()
        cleared = await asyncio.to_thread(store.clear)
        snapshot = await asyncio.to_thread(_serialize_memory_snapshot, store)
        return {"cleared": cleared, **snapshot}


def _resolve_studio_asset(assets_root: Path, asset_path: str) -> Path:
    if "\x00" in asset_path or "\\" in asset_path or asset_path.startswith("/"):
        raise HTTPException(status_code=404, detail="Asset not found")
    parts = [p for p in asset_path.split("/") if p and p != "."]
    if not parts or any(p == ".." for p in parts):
        raise HTTPException(status_code=404, detail="Asset not found")
    assets_prefix = str(assets_root) + os.sep
    candidate = (assets_root / Path(*parts)).resolve()
    if not str(candidate).startswith(assets_prefix) or not candidate.is_file():
        raise HTTPException(status_code=404, detail="Asset not found")
    return candidate


def _register_studio_static_routes(app: FastAPI, dist_root: Path) -> None:
    index_file = (dist_root / "index.html").resolve()
    assets_root = (dist_root / "assets").resolve()

    @app.get("/")
    async def studio_index() -> FileResponse:
        return FileResponse(index_file, media_type="text/html")

    @app.get("/assets/{asset_path:path}")
    async def studio_asset(asset_path: str) -> FileResponse:
        if not assets_root.is_dir():
            raise HTTPException(status_code=404, detail="Assets directory unavailable")
        target = _resolve_studio_asset(assets_root, asset_path)
        return FileResponse(target)


async def _reject_ws_if_needed(
    ws: WebSocket,
    auth: ACPTransportAuth,
    limiter: SlidingWindowRateLimiter,
) -> bool:
    code = auth.authenticate_websocket(ws)
    if code is not None:
        await ws.close(code=code)
        return True
    client_key = ws.client.host if ws.client else "local"
    if not limiter.allow(client_key):
        await ws.close(code=4429)
        return True
    return False


async def _ws_refused(
    ws: WebSocket,
    auth: ACPTransportAuth,
    limiter: SlidingWindowRateLimiter,
    gate: PeopleGate,
    action: str,
) -> tuple[bool, Person | None]:
    """Close a socket its caller may not open; else say who the caller is."""
    if await _reject_ws_if_needed(ws, auth, limiter):
        return True, None
    person, code = gate.ws_person(ws, action)
    if code is not None:
        await ws.close(code=code)
        return True, None
    return False, person


async def _pump_terminal_output(ws: WebSocket, term: WorkspaceTerminalSession) -> None:
    while True:
        chunk = await term.read_chunk(timeout=0.05)
        if chunk is None:
            exit_code = term.poll_exit_code()
            await ws.send_json({"type": "exit", "code": 0 if exit_code is None else exit_code})
            return
        if chunk:
            await ws.send_json({"type": "output", "data": chunk.decode("utf-8", errors="replace")})


async def _pump_terminal_input(ws: WebSocket, term: WorkspaceTerminalSession) -> None:
    while True:
        payload = await ws.receive_json()
        if not isinstance(payload, dict):
            continue
        kind = payload.get("type")
        if kind == "input":
            data = str(payload.get("data", ""))
            if data:
                term.write(data.encode("utf-8"))
        elif kind == "resize":
            cols = int(payload.get("cols", 80))
            rows = int(payload.get("rows", 24))
            term.resize(cols=cols, rows=rows)


async def _run_terminal_bridge(ws: WebSocket, root: Path) -> None:
    term = WorkspaceTerminalSession(root)
    term.start()
    out_task = asyncio.create_task(_pump_terminal_output(ws, term))
    in_task = asyncio.create_task(_pump_terminal_input(ws, term))
    try:
        done, pending = await asyncio.wait(
            {out_task, in_task},
            return_when=asyncio.FIRST_COMPLETED,
        )
        for task in pending:
            task.cancel()
        with contextlib.suppress(asyncio.CancelledError, WebSocketDisconnect):
            await asyncio.gather(*pending, return_exceptions=True)
        for task in done:
            with contextlib.suppress(asyncio.CancelledError, WebSocketDisconnect):
                task.result()
    finally:
        term.close()


async def _run_watch_loop(
    ws: WebSocket,
    workspace: WorkspaceBridge,
    interval_seconds: float,
    initial_snapshot: dict[str, tuple[int, int]],
    still_let_in: Callable[[], bool] = lambda: True,
) -> None:
    prev = initial_snapshot

    async def _recv_until_close() -> None:
        with contextlib.suppress(WebSocketDisconnect):
            while True:
                await ws.receive_text()

    recv_task = asyncio.create_task(_recv_until_close())
    try:
        while not recv_task.done():
            await asyncio.sleep(interval_seconds)
            if recv_task.done():
                break
            if not still_let_in():
                await ws.close(code=4401)
                break
            curr = await asyncio.to_thread(workspace.snapshot_files)
            diff = workspace.diff_snapshots(prev, curr)
            prev = curr
            if diff["added"] or diff["modified"] or diff["deleted"]:
                await ws.send_json({"type": "workspace.changed", **diff})
    finally:
        recv_task.cancel()
        with contextlib.suppress(asyncio.CancelledError):
            await recv_task


def _ws_project_bridge(ws: WebSocket, workspace: WorkspaceHolder) -> WorkspaceBridge | None:
    """The bridge of the project a WebSocket names in its query, else the default one."""
    try:
        with workspace.scope(ws.query_params.get(PROJECT_QUERY_KEY)):
            return workspace.bridge
    except LookupError:
        return None


def _register_websocket_routes(
    app: FastAPI,
    auth: ACPTransportAuth,
    limiter: SlidingWindowRateLimiter,
    workspace: WorkspaceHolder,
    server_factory: Callable[[], ACPServer],
    watch_interval_seconds: float,
    sandbox_pool: WarmSandboxPool,
    thread_service: ThreadService,
    swarm_service: SwarmService,
    acp_servers: set[ACPServer],
    session_hub: SessionHub,
    gate: PeopleGate,
) -> None:
    async def _refused(ws: WebSocket, action: str) -> tuple[bool, Person | None]:
        return await _ws_refused(ws, auth, limiter, gate, action)

    @app.websocket("/ws/acp")
    async def acp_websocket(ws: WebSocket) -> None:
        refused, person = await _refused(ws, "view")
        if refused:
            return
        await ws.accept()
        reader = _WebSocketLineReader(ws)
        writer = _WebSocketLineWriter(ws)
        acp_server = server_factory()
        acp_server.share_sandbox_pool(sandbox_pool)
        acp_server.share_session_hub(session_hub)
        acp_server.act_as(
            gate.lookup_for(person),
            viewer_can_stop=gate.viewer_can_stop,
            roots=lambda: workspace.projects,
            on_removed=lambda: ws.close(code=4401),
        )
        acp_server.require_two_people(gate.two_person)
        acp_server.share_thread_service(thread_service)
        acp_server.share_swarm_service(swarm_service)
        acp_servers.add(acp_server)
        try:
            await acp_server.serve(reader, writer)
        finally:
            acp_servers.discard(acp_server)
            writer.close()

    @app.websocket("/ws/workspace/watch")
    async def workspace_watch_ws(ws: WebSocket) -> None:
        refused, person = await _refused(ws, "view")
        if refused:
            return
        bridge = _ws_project_bridge(ws, workspace)
        if bridge is None:
            await ws.close(code=4409)
            return
        initial_snapshot = await asyncio.to_thread(bridge.snapshot_files)
        await ws.accept()
        await _run_watch_loop(
            ws, bridge, watch_interval_seconds, initial_snapshot, gate.still_let_in(person, "view")
        )

    @app.websocket("/ws/terminal")
    async def workspace_terminal_ws(ws: WebSocket) -> None:
        if (await _refused(ws, "terminal"))[0]:
            return
        bridge = _ws_project_bridge(ws, workspace)
        if bridge is None:
            await ws.close(code=4409)
            return
        await ws.accept()
        await _run_terminal_bridge(ws, bridge.root)


def create_acp_ws_app(
    *,
    workspace_root: str | Path | None,
    server_factory: Callable[[], ACPServer],
    bearer_token: str | None = None,
    token_env_var: str = DEFAULT_TOKEN_ENV_VAR,
    allowed_origins: tuple[str, ...] | list[str] | None = None,
    rate_limit_requests: int = 120,
    rate_limit_window_seconds: float = 60.0,
    session_ttl_seconds: int = 3600,
    tls_enabled: bool = False,
    watch_interval_seconds: float = 0.25,
    studio_dist_dir: str | Path | None = None,
    browse_start: str | Path | None = None,
    super_dispatch_fn: DispatchFn | None = None,
    sandbox_idle_timeout_seconds: float | None = DEFAULT_SESSION_IDLE_TIMEOUT_SECONDS,
    config_loader: Callable[[], ForgeConfig] | None = None,
    credential_store: CredentialStore | None = None,
    image_builder: SandboxImageBuilder | None = None,
    launch_token: str | None = None,
    browsers: BrowserSignInStore | None = None,
    cookie_suffix: str = "",
    restore_projects: bool = False,
    people: PeopleStore | None = None,
    sharing_config: Callable[[], Any] | None = None,
) -> FastAPI:
    """Create the authenticated FastAPI app hosting ACP WebSocket and workspace routes.

    ``workspace_root`` may be ``None``: Studio then starts with no folder open and
    the client opens one through ``POST /workspace/open``. ``browse_start`` is the
    folder the picker suggests first (defaults to the user's home folder).
    ``config_loader`` returns the provider list for the API key routes, and
    ``credential_store`` is where Studio saves keys (default: the user key file).
    ``image_builder`` builds the bundled sandbox images Studio offers to build.
    ``launch_token`` signs in one browser once, as the link Studio opens does.
    ``browsers`` remembers signed-in browsers across restarts, and ``cookie_suffix``
    keeps the cookies of two bridges on one host apart. ``restore_projects`` opens
    the projects that were open when Studio last stopped, and saves them from then on.
    ``people`` holds the invites and people of a shared Studio (RFC-018).
    """
    origins = tuple(allowed_origins) if allowed_origins is not None else DEFAULT_ALLOWED_ORIGINS
    auth = ACPTransportAuth(
        bearer_token=bearer_token,
        token_env_var=token_env_var,
        session_ttl_seconds=session_ttl_seconds,
        tls_enabled=tls_enabled,
        allowed_origins=origins,
        browsers=browsers,
        cookie_suffix=cookie_suffix,
    )
    if launch_token:
        auth.add_launch_token(launch_token)
    limiter = SlidingWindowRateLimiter(
        max_requests=rate_limit_requests,
        window_seconds=rate_limit_window_seconds,
    )
    workspace = WorkspaceHolder(workspace_root, browse_start=browse_start)
    opened = OpenProjects(workspace, persist=restore_projects)
    opened.restore()
    dist_root: Path | None = None
    if studio_dist_dir is not None:
        candidate_dist = Path(studio_dist_dir).resolve()
        if (candidate_dist / "index.html").is_file():
            dist_root = candidate_dist

    # Studio previews this pool's servers through the PortForwarder below.
    sandbox_pool = WarmSandboxPool(
        idle_timeout_seconds=sandbox_idle_timeout_seconds, previewable=True
    )
    forwarder = PortForwarder(sandbox_pool)
    thread_service = ThreadService(dispatch_fn=super_dispatch_fn, session_store=SessionStore())
    swarm_service = SwarmService(thread_service, config_loader=config_loader or load_config)

    @contextlib.asynccontextmanager
    async def _lifespan(_app: FastAPI) -> AsyncIterator[None]:
        try:
            yield
        finally:
            await forwarder.close_all()
            await swarm_service.aclose()
            await thread_service.aclose()
            await sandbox_pool.close_all()

    app = FastAPI(
        title="Agent Forge ACP Bridge",
        version=__version__,
        docs_url=None,
        redoc_url=None,
        openapi_url=None,  # the list of routes is not for callers who are not signed in
        lifespan=_lifespan,
    )
    app.state.acp_auth = auth
    app.state.sandbox_pool = sandbox_pool
    app.state.port_forwarder = forwarder
    app.state.workspace = workspace

    # Added first so it runs inside the security middleware, after the origin
    # and rate checks.
    _attach_project_scope_middleware(app, workspace)
    gate = PeopleGate(
        auth,
        people or PeopleStore(),
        cached_settings(sharing_config or config_loader or load_config),
    )
    app.state.people_gate = gate
    attach_people_middleware(app, gate)
    _attach_security_middleware(
        app,
        auth,
        limiter,
        has_studio_ui=dist_root is not None,
        session_limiter=SlidingWindowRateLimiter(
            max_requests=rate_limit_requests * SIGNED_IN_RATE_MULTIPLIER,
            window_seconds=rate_limit_window_seconds,
        ),
    )
    layouts = LayoutStore()
    _register_auth_and_health_routes(app, auth, workspace, gate)
    _register_workspace_select_routes(app, auth, workspace, sandbox_pool, layouts, opened)
    register_shown_route(app, auth, opened)
    _register_workspace_scratch_route(app, auth, workspace, layouts, opened)
    _register_workspace_file_routes(app, auth, workspace)
    _register_workspace_symbol_route(app, auth, workspace)
    _register_workspace_image_route(app, auth, workspace)
    _register_preview_routes(app, auth, forwarder)
    _register_rerun_route(app, auth, forwarder)
    _register_workspace_git_routes(app, auth, workspace)
    _register_workspace_memory_routes(app, auth, workspace)
    runner = SuperDispatchRunner(super_dispatch_fn)
    app.state.super_dispatch = runner
    _register_workspace_super_routes(app, auth, workspace, runner)
    app.state.thread_service = thread_service
    app.state.swarm_service = swarm_service
    _register_thread_routes(app, auth, workspace, thread_service)
    _register_thread_action_routes(app, auth, workspace, thread_service)
    _register_kept_work_routes(app, auth, workspace, thread_service)
    _register_thread_message_routes(app, auth, workspace, thread_service)
    _register_thread_inbox_routes(app, auth, workspace, thread_service)
    _register_thread_batch_routes(app, auth, workspace, thread_service)
    _register_thread_landing_routes(app, auth, workspace, thread_service)
    _register_folder_routes(app, auth, workspace, thread_service)
    _register_swarm_routes(app, auth, workspace, swarm_service)
    _register_swarm_action_routes(app, auth, workspace, swarm_service)
    provider_keys = ProviderKeyService(
        config_loader=config_loader or load_config,
        store=credential_store or CredentialStore(),
    )
    app.state.provider_keys = provider_keys
    register_provider_key_routes(app, auth, provider_keys)
    app.state.sandbox_images = image_builder or SandboxImageBuilder(
        registry=_image_registry(config_loader or load_config),
        signature_policy=_image_signature_policy(config_loader or load_config),
    )
    register_sandbox_image_routes(app, auth, app.state.sandbox_images)
    register_layout_routes(app, auth, layouts, lambda: workspace.project_root)
    register_extension_routes(app, auth, lambda: workspace.root, config_loader or load_config)
    register_connection_routes(app, auth, lambda: workspace.root)
    register_merged_changes_route(app, auth, lambda: workspace.root)
    register_factory_report_route(app, auth, lambda: workspace.root)
    if dist_root is not None:
        _register_studio_static_routes(app, dist_root)
    acp_servers: set[ACPServer] = set()
    # One hub for the bridge: every connection sees the same live sessions (RFC-018).
    session_hub = SessionHub()
    app.state.session_hub = session_hub
    register_activity_route(
        app,
        auth,
        [
            lambda: running_turns(session_hub),
            lambda: thread_service.live_count,
            lambda: int(runner.running),
        ],
    )
    _register_websocket_routes(
        app,
        auth,
        limiter,
        workspace,
        server_factory,
        watch_interval_seconds,
        sandbox_pool,
        thread_service,
        swarm_service,
        acp_servers,
        session_hub,
        gate,
    )
    return app


def _image_signature_policy(config_loader: Callable[..., Any]) -> Literal["auto", "require", "off"]:
    """How pulled images' signatures are checked; ``require`` when config fails."""
    try:
        policy = config_loader().sandbox.image_signature
    except Exception:  # noqa: BLE001 - a broken config must not stop Studio
        return "require"
    return policy if policy in ("auto", "require", "off") else "require"


def _image_registry(config_loader: Callable[..., Any]) -> str:
    """The registry bundled sandbox images are pulled from; ``""`` when config fails."""
    try:
        return str(config_loader().sandbox.image_registry)
    except Exception:  # noqa: BLE001 - a broken config must not stop Studio
        return ""
