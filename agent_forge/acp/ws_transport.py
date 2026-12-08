"""Authenticated FastAPI WebSocket/HTTP transport for ACP and workspace companion API."""

from __future__ import annotations

import asyncio
import contextlib
import contextvars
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
from agent_forge.acp.preview import PREVIEW_HOST, PortForwarder, PreviewError
from agent_forge.acp.provider_keys import ProviderKeyService, register_provider_key_routes
from agent_forge.acp.sandbox_images import register_sandbox_image_routes
from agent_forge.acp.shadow_repo import FolderCopyError, make_git_repository, thread_root
from agent_forge.acp.studio_layout import LayoutStore, register_layout_routes
from agent_forge.acp.super_dispatch import DispatchFn, SuperDispatchRunner
from agent_forge.acp.super_swarms import SwarmService
from agent_forge.acp.super_threads import ThreadError, ThreadService
from agent_forge.acp.terminal import WorkspaceTerminalSession
from agent_forge.acp.workspace import PayloadTooLargeError, WorkspaceBridge
from agent_forge.agent.memory import RepoMemoryStore
from agent_forge.agent.session import SessionStore
from agent_forge.config import load_config
from agent_forge.llm.credentials import CredentialStore
from agent_forge.orchestration.super_agent import (
    AttentionBudget,
    InvalidTicketTransitionError,
    TicketState,
    looks_like_question,
)
from agent_forge.orchestration.super_agent_dispatcher import (
    SuperAgentDispatcher,
    TicketExecutionContext,
    WorkerExecutionResult,
)
from agent_forge.orchestration.super_agent_store import (
    build_super_router,
    close_settled_inbox_items,
    load_super_ledger,
    load_ticket_diff_files,
    serialize_super_state,
    validate_ticket_id,
)
from agent_forge.sandbox.image_build import SandboxImageBuilder
from agent_forge.sandbox.warm import DEFAULT_SESSION_IDLE_TIMEOUT_SECONDS, WarmSandboxPool

if TYPE_CHECKING:
    from collections.abc import AsyncIterator, Awaitable, Callable, Iterator

    from agent_forge.acp.server import ACPServer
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


class SuperRouteBody(BaseModel):
    """Request body for routing a project prompt into Super-Agent tickets."""

    model_config = ConfigDict(extra="forbid")

    raw_text: str = Field(min_length=1, max_length=16_000)
    admission_mode: Literal["guarded", "strict", "auto"] | None = None
    allow_question: bool = False


class SwarmSelectBody(BaseModel):
    """Request body naming the swarm member the user chose."""

    model_config = ConfigDict(extra="forbid")

    thread_id: str = Field(min_length=1, max_length=64)


class ThreadMessageBody(BaseModel):
    """Request body for a follow-up instruction to a Super-Agent thread."""

    model_config = ConfigDict(extra="forbid")

    text: str = Field(min_length=1, max_length=16_000)


class ThreadApplyBody(BaseModel):
    """Files to apply; none applies the thread's whole change."""

    model_config = ConfigDict(extra="forbid")

    paths: list[str] | None = Field(default=None, max_length=500)
    markers: bool = False
    """Write clashing lines with conflict markers instead of refusing."""


class ThreadRetryBody(BaseModel):
    """Options for retrying a failed thread."""

    model_config = ConfigDict(extra="forbid")

    model: str | None = Field(default=None, max_length=200)
    fresh: bool = False


class ThreadSettingsBody(BaseModel):
    """Request body for the defaults new Super-Agent threads use."""

    model_config = ConfigDict(extra="forbid")

    verify_command: str | None = Field(default=None, max_length=1000)
    provider: str | None = Field(default=None, max_length=64)
    model: str | None = Field(default=None, max_length=128)
    #: What happens to a thread's committed branch; None keeps the current choice.
    on_ready: Literal["ask", "merge", "pull_request"] | None = None


class SuperDispatchBody(BaseModel):
    """Request body for running admitted Super-Agent tickets with workers."""

    model_config = ConfigDict(extra="forbid")

    provider: str | None = Field(default=None, max_length=64)
    model: str | None = Field(default=None, max_length=128)
    verify_command: str | None = Field(default=None, max_length=1000)


class SuperInboxResolveBody(BaseModel):
    """Request body for approving or rejecting a Super-Agent Inbox item."""

    model_config = ConfigDict(extra="forbid")

    item_id: str = Field(min_length=1, max_length=64)
    decision: Literal["approve", "reject"]
    note: str = Field(default="", max_length=1000)


class SuperIntegrateBody(BaseModel):
    """Request body for integrating verified Super-Agent tickets."""

    model_config = ConfigDict(extra="forbid")

    target_branch: str | None = Field(default=None, max_length=256)
    strategy: Literal["merge", "rebase"] = "merge"
    ticket_ids: list[str] | None = Field(default=None, max_length=64)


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


_NO_WORKSPACE_DETAIL = "No workspace is open. Open a folder first."
_MAX_BROWSE_ENTRIES = 500


# The project a request works in, set from its ``project`` query parameter.
_request_project: contextvars.ContextVar[Path | None] = contextvars.ContextVar(
    "agent_forge_studio_project", default=None
)
PROJECT_QUERY_KEY = "project"
#: Header naming the project; its value is URL-encoded so any path fits.
PROJECT_HEADER = "x-agent-forge-project"
_PROJECT_NOT_OPEN_DETAIL = "That project is not open in Studio. Open its folder again."
# Cap on projects kept open at once; each one keeps a file watcher and sessions.
MAX_OPEN_PROJECTS = 12


class WorkspaceHolder:
    """Holds the project folders Studio has open, and which one a request uses.

    Studio keeps several projects open at once. Each request names its project
    with the ``project`` query parameter; :meth:`scope` binds it for the
    request, so routes resolve the bridge per request. A request that names no
    project uses the most recently opened one, which keeps single-project
    clients working.
    """

    def __init__(self, root: str | Path | None, *, browse_start: str | Path | None = None) -> None:
        self._bridges: dict[Path, WorkspaceBridge] = {}
        self._default: Path | None = None
        if root is not None:
            bridge = WorkspaceBridge(root)
            self._bridges[bridge.root] = bridge
            self._default = bridge.root
        start = Path(browse_start).expanduser() if browse_start is not None else Path.home()
        self._browse_start = start.resolve()

    @property
    def projects(self) -> list[Path]:
        """Roots of the open projects, oldest first."""
        return list(self._bridges)

    @property
    def default_root(self) -> Path | None:
        """The project used by requests that name none: the one opened last."""
        return self._default

    @property
    def bridge(self) -> WorkspaceBridge | None:
        """The bridge of this request's project, or ``None`` when no folder is open."""
        scoped = _request_project.get()
        key = scoped if scoped is not None else self._default
        return self._bridges.get(key) if key is not None else None

    @property
    def root(self) -> Path | None:
        """Root of this request's project, or ``None`` when no folder is open."""
        bridge = self.bridge
        return bridge.root if bridge is not None else None

    @property
    def suggested_path(self) -> Path:
        """Folder the Studio picker starts from: the open workspace, else the launch folder."""
        return self.root if self.root is not None else self._browse_start

    def require(self) -> WorkspaceBridge:
        """Return this request's project bridge or raise HTTP 409 when none is open."""
        bridge = self.bridge
        if bridge is None:
            raise HTTPException(status_code=409, detail=_NO_WORKSPACE_DETAIL)
        return bridge

    def find(self, raw_path: str) -> Path | None:
        """Return the open project root matching ``raw_path``, or ``None``."""
        try:
            target = _absolute_host_path(raw_path)
        except ValueError:
            return None
        return target if target in self._bridges else None

    @contextlib.contextmanager
    def scope(self, raw_path: str | None) -> Iterator[None]:
        """Bind the project named by ``raw_path`` for the code run inside.

        Raises:
            LookupError: If ``raw_path`` names a folder that is not open.
        """
        if not raw_path:
            yield
            return
        root = self.find(raw_path)
        if root is None:
            raise LookupError(_PROJECT_NOT_OPEN_DETAIL)
        token = _request_project.set(root)
        try:
            yield
        finally:
            _request_project.reset(token)

    def open(self, raw_path: str, *, create: bool = False) -> WorkspaceBridge:
        """Open ``raw_path`` as a project, creating it first when ``create`` is set.

        Projects already open stay open. Opening one that is open makes it the
        default again.

        Raises:
            ValueError: If the path is relative, the filesystem root, missing
                (without ``create``), or not a directory, or if too many
                projects are open.
        """
        target = _absolute_host_path(raw_path)
        if target == Path(target.anchor):
            msg = "Refusing to open the filesystem root as a workspace."
            raise ValueError(msg)
        if not target.exists():
            if not create:
                msg = f"Folder does not exist: {target}"
                raise ValueError(msg)
            target.mkdir(parents=True, exist_ok=True)
        if not target.is_dir():
            msg = f"Not a folder: {target}"
            raise ValueError(msg)
        bridge = self._bridges.get(target)
        if bridge is None:
            if len(self._bridges) >= MAX_OPEN_PROJECTS:
                msg = (
                    f"Studio already has {MAX_OPEN_PROJECTS} projects open. "
                    "Close one before opening another."
                )
                raise ValueError(msg)
            bridge = WorkspaceBridge(target)
            self._bridges[bridge.root] = bridge
        self._default = bridge.root
        return bridge

    def close(self, raw_path: str) -> Path:
        """Close the open project at ``raw_path`` and return its root.

        Raises:
            LookupError: If no open project matches ``raw_path``.
        """
        root = self.find(raw_path)
        if root is None:
            raise LookupError(_PROJECT_NOT_OPEN_DETAIL)
        del self._bridges[root]
        if self._default == root:
            self._default = next(reversed(self._bridges), None)
        return root


def _absolute_host_path(raw_path: str) -> Path:
    cleaned = raw_path.strip()
    if not cleaned or "\x00" in cleaned:
        msg = "Folder path must not be empty."
        raise ValueError(msg)
    candidate = Path(cleaned).expanduser()
    if not candidate.is_absolute():
        msg = f"Use an absolute folder path (for example ~/projects/app): {raw_path!r}"
        raise ValueError(msg)
    return candidate.resolve()


def _list_host_directories(raw_path: str) -> dict[str, Any]:
    """List the visible subfolders of a host folder for the Studio folder picker."""
    target = _absolute_host_path(raw_path)
    if not target.is_dir():
        msg = f"Not a folder: {target}"
        raise ValueError(msg)
    entries: list[dict[str, str]] = []
    truncated = False
    try:
        children = sorted(target.iterdir(), key=lambda item: item.name.lower())
    except PermissionError as exc:
        msg = f"Permission denied: {target}"
        raise ValueError(msg) from exc
    for child in children:
        if child.name.startswith("."):
            continue
        try:
            if not child.is_dir():
                continue
        except OSError:
            continue
        if len(entries) >= _MAX_BROWSE_ENTRIES:
            truncated = True
            break
        entries.append({"name": child.name, "path": str(child)})
    parent = target.parent if target.parent != target else None
    return {
        "path": str(target),
        "parent": str(parent) if parent is not None else None,
        "entries": entries,
        "truncated": truncated,
    }


@dataclass
class _SessionRecord:
    expires_at: float
    csrf_token: str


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
    ) -> None:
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
        self._cookie_name = "__Host-af_acp_session" if tls_enabled else "af_acp_session"
        self._allowed_origins = frozenset(
            origin.rstrip("/") for origin in allowed_origins if origin.strip() and origin != "*"
        )
        self._sessions: dict[str, _SessionRecord] = {}

    @property
    def bearer_token(self) -> str:
        """Active bridge bearer token (never logged or returned over HTTP)."""
        return self._bearer_token

    @property
    def cookie_name(self) -> str:
        """Configured session cookie name."""
        return self._cookie_name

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

    def create_session(self) -> tuple[str, str]:
        """Issue a CSPRNG session token and bound CSRF token."""
        self._prune_expired()
        sid = secrets.token_urlsafe(32)
        csrf = secrets.token_urlsafe(24)
        self._sessions[sid] = _SessionRecord(
            expires_at=time.monotonic() + self._session_ttl,
            csrf_token=csrf,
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


def _projects_payload(workspace: WorkspaceHolder, layouts: LayoutStore) -> dict[str, Any]:
    """Open projects plus recently used folders that still exist, newest first."""
    open_roots = workspace.projects
    open_set = {str(root) for root in open_roots}
    recent = [
        path for path in layouts.recent_workspaces() if path not in open_set and Path(path).is_dir()
    ]
    default = workspace.default_root
    return {
        "projects": [{"root": str(root), "name": root.name or str(root)} for root in open_roots],
        "defaultProject": str(default) if default is not None else None,
        "recent": [{"root": path, "name": Path(path).name or path} for path in recent],
    }


def _session_response(auth: ACPTransportAuth, workspace: WorkspaceHolder) -> JSONResponse:
    """Issue a new browser session: an HttpOnly cookie plus the CSRF token in the body."""
    sid, csrf = auth.create_session()
    resp = JSONResponse(
        {
            "csrfToken": csrf,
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
    return resp


def _register_auth_and_health_routes(
    app: FastAPI,
    auth: ACPTransportAuth,
    workspace: WorkspaceHolder,
) -> None:
    @app.get("/healthz")
    async def healthz() -> dict[str, str]:
        return {"status": "ok", "version": __version__}

    @app.post("/auth/session")
    async def create_auth_session(request: Request) -> JSONResponse:
        if auth.has_forbidden_query_token(request.query_params.keys()):
            raise HTTPException(status_code=401, detail="Credentials in URL query are forbidden")
        if not auth.verify_bearer(request.headers.get("authorization")):
            raise HTTPException(status_code=401, detail="Bearer token required")
        return _session_response(auth, workspace)

    @app.post("/auth/session/resume")
    async def resume_auth_session(request: Request) -> JSONResponse:
        """Rotate a still-valid session cookie so a reloaded tab reconnects without the token.

        The cookie is ``HttpOnly`` and ``SameSite=Strict``, and the origin middleware
        rejects foreign origins, so only Studio's own page can call this.
        """
        if auth.has_forbidden_query_token(request.query_params.keys()):
            raise HTTPException(status_code=401, detail="Credentials in URL query are forbidden")
        old_sid = request.cookies.get(auth.cookie_name)
        if auth.get_session(old_sid) is None:
            raise HTTPException(status_code=401, detail="No active session")
        auth.revoke_session(old_sid)
        return _session_response(auth, workspace)

    @app.post("/auth/logout")
    async def logout_auth_session(request: Request) -> JSONResponse:
        auth.authenticate_http(request, require_csrf=True)
        auth.revoke_session(request.cookies.get(auth.cookie_name))
        resp = JSONResponse({"status": "logged_out"}, status_code=200)
        resp.delete_cookie(key=auth.cookie_name, path="/")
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
        # Other open projects keep their sessions and sandboxes.
        return {"workspaceRoot": str(bridge.root)}

    @app.get("/workspace/projects")
    async def workspace_projects(request: Request) -> dict[str, Any]:
        auth.authenticate_http(request)
        return await asyncio.to_thread(_projects_payload, workspace, layouts)

    @app.post("/workspace/projects/close")
    async def workspace_project_close(request: Request, body: CloseProjectBody) -> dict[str, Any]:
        auth.authenticate_http(request, require_csrf=True)
        try:
            root = workspace.close(body.path)
        except LookupError as exc:
            raise HTTPException(status_code=404, detail=str(exc)) from exc
        _logger.info("Studio project closed: %s", root)
        # Busy sandboxes finish their turn; idle ones of this project stop now.
        await sandbox_pool.close_workspace(str(root))
        return await asyncio.to_thread(_projects_payload, workspace, layouts)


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
    raw = store.path.read_text(encoding="utf-8") if store.path.is_file() else ""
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


def _super_state_payload(workspace: WorkspaceHolder, runner: SuperDispatchRunner) -> dict[str, Any]:
    root = workspace.require().root
    ledger, ledger_dir = load_super_ledger(root)
    return {
        **serialize_super_state(ledger, ledger_dir),
        "dispatch": runner.snapshot(root),
        "configured_verify_command": _configured_verify_command(),
    }


def _configured_verify_command() -> str:
    """Return ``super_agent.verify_command``, which a run uses when Studio sends none."""
    try:
        return load_config().super_agent.verify_command.strip()
    except Exception:  # noqa: BLE001 — a bad config must not break the board
        return ""


def _register_super_read_routes(
    app: FastAPI,
    auth: ACPTransportAuth,
    workspace: WorkspaceHolder,
    runner: SuperDispatchRunner,
) -> None:
    @app.get("/workspace/super/state")
    async def workspace_super_state(request: Request) -> dict[str, Any]:
        auth.authenticate_http(request)
        return await asyncio.to_thread(_super_state_payload, workspace, runner)

    @app.get("/workspace/super/ticket/{ticket_id}/diff")
    async def workspace_super_ticket_diff(request: Request, ticket_id: str) -> dict[str, Any]:
        auth.authenticate_http(request)
        try:
            clean_id = validate_ticket_id(ticket_id)
        except ValueError as exc:
            raise HTTPException(status_code=400, detail=str(exc)) from exc
        root = await asyncio.to_thread(thread_root, workspace.require().root)
        ledger, _dir = await asyncio.to_thread(load_super_ledger, root)
        try:
            ticket = ledger.get_ticket(clean_id)
        except KeyError as exc:
            raise HTTPException(status_code=404, detail=f"Ticket not found: {clean_id}") from exc
        return await asyncio.to_thread(load_ticket_diff_files, root, ticket)


_DISPATCH_BUSY_DETAIL = "Workers are running tickets. Wait for them to finish, then try again."
_QUESTION_HINT = (
    "This reads like a question, not a goal to split into tickets. "
    "Ask the Agent panel instead, or create a ticket anyway."
)


def _clean_ticket_ids(raw: list[str] | None) -> list[str] | None:
    """Validate optional ticket ids from a request body, as HTTP 400 on a bad id."""
    if raw is None:
        return None
    try:
        return [validate_ticket_id(tid) for tid in raw]
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc


def _register_super_write_routes(
    app: FastAPI,
    auth: ACPTransportAuth,
    workspace: WorkspaceHolder,
    runner: SuperDispatchRunner,
) -> None:
    def _require_idle() -> Path:
        root = workspace.require().root
        if runner.running_for(root):
            raise HTTPException(status_code=409, detail=_DISPATCH_BUSY_DETAIL)
        return root

    @app.post("/workspace/super/route")
    async def workspace_super_route(request: Request, body: SuperRouteBody) -> dict[str, Any]:
        auth.authenticate_http(request, require_csrf=True)
        root = _require_idle()
        if not body.allow_question and looks_like_question(body.raw_text):
            state = await asyncio.to_thread(_super_state_payload, workspace, runner)
            return {"routed": False, "suggestion": "agent", "message": _QUESTION_HINT, **state}
        ledger, ledger_dir = await asyncio.to_thread(load_super_ledger, root)
        router = build_super_router(root, ledger, admission_mode=body.admission_mode)
        try:
            route = await router.route_input(body.raw_text, source="studio")
        except ValueError as exc:
            raise HTTPException(status_code=400, detail=str(exc)) from exc
        state = {
            **serialize_super_state(ledger, ledger_dir),
            "configured_verify_command": _configured_verify_command(),
        }
        return {
            "routed": True,
            "dispatch": runner.snapshot(root),
            "input_id": route.project_input.input_id,
            "admitted_ids": list(route.admitted_ids),
            "blocked_ids": list(route.blocked_ids),
            **state,
        }

    @app.post("/workspace/super/inbox/resolve")
    async def workspace_super_inbox_resolve(
        request: Request, body: SuperInboxResolveBody
    ) -> dict[str, Any]:
        auth.authenticate_http(request, require_csrf=True)
        root = _require_idle()
        ledger, ledger_dir = await asyncio.to_thread(load_super_ledger, root)
        try:
            changed = AttentionBudget().resolve_item(
                ledger, body.item_id, body.decision, resolution_note=body.note
            )
        except KeyError as exc:
            raise HTTPException(
                status_code=404, detail=f"Inbox item not found: {body.item_id}"
            ) from exc
        state = {
            **serialize_super_state(ledger, ledger_dir),
            "configured_verify_command": _configured_verify_command(),
        }
        return {
            "resolved": True,
            "transitioned_ids": [t.ticket_id for t in changed],
            **state,
        }

    @app.post("/workspace/super/integrate")
    async def workspace_super_integrate(
        request: Request, body: SuperIntegrateBody
    ) -> dict[str, Any]:
        auth.authenticate_http(request, require_csrf=True)
        root = _require_idle()
        ledger, ledger_dir = await asyncio.to_thread(load_super_ledger, root)

        async def _noop(_ctx: TicketExecutionContext) -> WorkerExecutionResult:
            return WorkerExecutionResult(success=False, error="No worker execution configured")

        dispatcher = SuperAgentDispatcher(
            repo_path=root,
            ledger=ledger,
            worker_fn=_noop,
            merge_strategy=body.strategy,
            target_branch=body.target_branch,
        )
        outcomes = await dispatcher.integrate_ready_tickets(
            ticket_ids=_clean_ticket_ids(body.ticket_ids)
        )
        await asyncio.to_thread(close_settled_inbox_items, ledger)
        state = {
            **serialize_super_state(ledger, ledger_dir),
            "configured_verify_command": _configured_verify_command(),
        }
        return {
            "integrated_ids": [
                o.ticket.ticket_id for o in outcomes if o.ticket.state == TicketState.INTEGRATED
            ],
            "blocked_ids": [
                o.ticket.ticket_id for o in outcomes if o.ticket.state != TicketState.INTEGRATED
            ],
            **state,
        }


def _register_super_run_routes(
    app: FastAPI,
    auth: ACPTransportAuth,
    workspace: WorkspaceHolder,
    runner: SuperDispatchRunner,
) -> None:
    @app.post("/workspace/super/dispatch")
    async def workspace_super_dispatch(request: Request, body: SuperDispatchBody) -> dict[str, Any]:
        auth.authenticate_http(request, require_csrf=True)
        root = workspace.require().root
        ledger, _dir = await asyncio.to_thread(load_super_ledger, root)
        if not ledger.ready_to_dispatch():
            raise HTTPException(
                status_code=409,
                detail=(
                    "No tickets are ready to run. Admitted tickets wait until the tickets "
                    "they depend on are integrated."
                ),
            )
        try:
            runner.start(
                root,
                provider=body.provider,
                model=body.model,
                verify_command=body.verify_command,
            )
        except RuntimeError as exc:
            raise HTTPException(status_code=409, detail=str(exc)) from exc
        return await asyncio.to_thread(_super_state_payload, workspace, runner)

    @app.post("/workspace/super/ticket/{ticket_id}/cancel")
    async def workspace_super_ticket_cancel(request: Request, ticket_id: str) -> dict[str, Any]:
        auth.authenticate_http(request, require_csrf=True)
        root = workspace.require().root
        if runner.running_for(root):
            raise HTTPException(status_code=409, detail=_DISPATCH_BUSY_DETAIL)
        try:
            clean_id = validate_ticket_id(ticket_id)
        except ValueError as exc:
            raise HTTPException(status_code=400, detail=str(exc)) from exc
        ledger, _dir = await asyncio.to_thread(load_super_ledger, root)
        try:
            ledger.get_ticket(clean_id)
        except KeyError as exc:
            raise HTTPException(status_code=404, detail=f"Ticket not found: {clean_id}") from exc
        try:
            await asyncio.to_thread(
                ledger.transition_ticket,
                clean_id,
                TicketState.CANCELLED,
                blocked_reason="Cancelled from Studio",
            )
        except InvalidTicketTransitionError as exc:
            raise HTTPException(status_code=409, detail=str(exc)) from exc
        await asyncio.to_thread(close_settled_inbox_items, ledger)
        return await asyncio.to_thread(_super_state_payload, workspace, runner)


def _register_thread_routes(
    app: FastAPI,
    auth: ACPTransportAuth,
    workspace: WorkspaceHolder,
    threads: ThreadService,
) -> None:
    def _root() -> Path:
        # A folder that is not a git repository uses its private git copy for threads.
        return thread_root(workspace.require().root)

    @app.get("/workspace/super/threads")
    async def super_threads(request: Request) -> dict[str, Any]:
        auth.authenticate_http(request)
        return await asyncio.to_thread(threads.snapshot, _root())

    @app.post("/workspace/super/threads/settings")
    async def super_thread_settings(request: Request, body: ThreadSettingsBody) -> dict[str, Any]:
        auth.authenticate_http(request, require_csrf=True)
        threads.update_settings(
            _root(),
            verify_command=body.verify_command,
            provider=body.provider,
            model=body.model,
            on_ready=body.on_ready,
        )
        return await asyncio.to_thread(threads.snapshot, _root())

    @app.get("/workspace/super/threads/{thread_id}")
    async def super_thread_detail(request: Request, thread_id: str) -> dict[str, Any]:
        auth.authenticate_http(request)
        try:
            return await asyncio.to_thread(threads.detail, _root(), thread_id)
        except ThreadError as exc:
            raise HTTPException(status_code=exc.status_code, detail=str(exc)) from exc


async def _swarm_with_candidates(swarms: SwarmService, root: Path, swarm_id: str) -> dict[str, Any]:
    """One swarm, plus the members a user can pick from once a best-of-N swarm finished."""
    item = await asyncio.to_thread(swarms.detail, root, swarm_id)
    candidates: list[dict[str, Any]] = []
    if item["pattern"] == "best_of_n" and item["state"] in ("selecting", "ready"):
        candidates = await swarms.candidates(root, swarm_id)
    return {"swarm": item, "candidates": candidates}


def _register_swarm_routes(
    app: FastAPI,
    auth: ACPTransportAuth,
    workspace: WorkspaceHolder,
    swarms: SwarmService,
) -> None:
    def _root() -> Path:
        # A folder that is not a git repository uses its private git copy for threads.
        return thread_root(workspace.require().root)

    @app.get("/workspace/super/swarms")
    async def super_swarms(request: Request) -> dict[str, Any]:
        auth.authenticate_http(request)
        items = await asyncio.to_thread(swarms.list_swarms, _root())
        return {"enabled": bool(swarms.defaults()["enabled"]), "swarms": items}

    @app.get("/workspace/super/swarms/selection-log")
    async def super_swarm_selection_log(request: Request) -> dict[str, Any]:
        """The judge's pick next to the final pick, one row per judged swarm."""
        auth.authenticate_http(request)
        rows = await asyncio.to_thread(swarms.selection_log, _root())
        return {"rows": rows}

    @app.get("/workspace/super/swarms/{swarm_id}")
    async def super_swarm_detail(request: Request, swarm_id: str) -> dict[str, Any]:
        auth.authenticate_http(request)
        try:
            return await _swarm_with_candidates(swarms, _root(), swarm_id)
        except ThreadError as exc:
            raise HTTPException(status_code=exc.status_code, detail=str(exc)) from exc


def _register_swarm_action_routes(
    app: FastAPI,
    auth: ACPTransportAuth,
    workspace: WorkspaceHolder,
    swarms: SwarmService,
) -> None:
    def _root() -> Path:
        # A folder that is not a git repository uses its private git copy for threads.
        return thread_root(workspace.require().root)

    async def _act(call: Awaitable[dict[str, Any]], swarm_id: str) -> dict[str, Any]:
        try:
            await call
            return await _swarm_with_candidates(swarms, _root(), swarm_id)
        except ThreadError as exc:
            raise HTTPException(status_code=exc.status_code, detail=str(exc)) from exc

    @app.post("/workspace/super/swarms/{swarm_id}/select")
    async def super_swarm_select(
        request: Request, swarm_id: str, body: SwarmSelectBody
    ) -> dict[str, Any]:
        auth.authenticate_http(request, require_csrf=True)
        call = swarms.select(
            _root(), swarm_id, body.thread_id, by="user", reason="chosen in Studio"
        )
        return await _act(call, swarm_id)

    @app.post("/workspace/super/swarms/{swarm_id}/judge")
    async def super_swarm_judge(request: Request, swarm_id: str) -> dict[str, Any]:
        auth.authenticate_http(request, require_csrf=True)
        return await _act(swarms.judge(_root(), swarm_id), swarm_id)

    @app.post("/workspace/super/swarms/{swarm_id}/integrate")
    async def super_swarm_integrate(request: Request, swarm_id: str) -> dict[str, Any]:
        auth.authenticate_http(request, require_csrf=True)
        return await _act(swarms.integrate(_root(), swarm_id), swarm_id)

    @app.post("/workspace/super/swarms/{swarm_id}/cancel")
    async def super_swarm_cancel(request: Request, swarm_id: str) -> dict[str, Any]:
        auth.authenticate_http(request, require_csrf=True)
        return await _act(swarms.cancel(_root(), swarm_id), swarm_id)


def _register_thread_landing_routes(
    app: FastAPI,
    auth: ACPTransportAuth,
    workspace: WorkspaceHolder,
    threads: ThreadService,
) -> None:
    """Routes that bring a thread's work into the user's folder: apply, and pull after a PR."""

    def _root() -> Path:
        # A folder that is not a git repository uses its private git copy for threads.
        return thread_root(workspace.require().root)

    async def _act(call: Awaitable[dict[str, Any]]) -> dict[str, Any]:
        try:
            item = await call
        except ThreadError as exc:
            raise HTTPException(status_code=exc.status_code, detail=str(exc)) from exc
        return {"thread": item, **await asyncio.to_thread(threads.snapshot, _root())}

    @app.post("/workspace/super/threads/{thread_id}/apply")
    async def super_thread_apply(
        request: Request, thread_id: str, body: ThreadApplyBody | None = None
    ) -> dict[str, Any]:
        auth.authenticate_http(request, require_csrf=True)
        paths = body.paths if body else None
        markers = body.markers if body else False
        return await _act(threads.apply_thread(_root(), thread_id, paths=paths, markers=markers))

    @app.post("/workspace/super/threads/{thread_id}/resolve")
    async def super_thread_resolve(request: Request, thread_id: str) -> dict[str, Any]:
        auth.authenticate_http(request, require_csrf=True)
        return await _act(threads.resolve_thread(_root(), thread_id))

    @app.post("/workspace/super/threads/refresh-pull-requests")
    async def super_thread_refresh_prs(request: Request) -> dict[str, Any]:
        auth.authenticate_http(request, require_csrf=True)
        await threads.refresh_pull_requests(_root())
        return await asyncio.to_thread(threads.snapshot, _root())

    @app.post("/workspace/super/threads/pull")
    async def super_thread_pull(request: Request) -> dict[str, Any]:
        auth.authenticate_http(request, require_csrf=True)
        try:
            summary = await threads.pull(_root())
        except ThreadError as exc:
            raise HTTPException(status_code=exc.status_code, detail=str(exc)) from exc
        return {"summary": summary, **await asyncio.to_thread(threads.snapshot, _root())}


def _register_folder_routes(
    app: FastAPI,
    auth: ACPTransportAuth,
    workspace: WorkspaceHolder,
    threads: ThreadService,
) -> None:
    """Routes about the folder itself, such as making it a git repository."""

    def _root() -> Path:
        return thread_root(workspace.require().root)

    @app.post("/workspace/super/folder/make-git")
    async def super_folder_make_git(request: Request) -> dict[str, Any]:
        auth.authenticate_http(request, require_csrf=True)
        try:
            summary = await asyncio.to_thread(make_git_repository, workspace.require().root)
        except FolderCopyError as exc:
            raise HTTPException(status_code=409, detail=str(exc)) from exc
        root = _root()
        threads.folder(root, fresh=True)
        return {"summary": summary, **await asyncio.to_thread(threads.snapshot, root)}


def _register_thread_action_routes(
    app: FastAPI,
    auth: ACPTransportAuth,
    workspace: WorkspaceHolder,
    threads: ThreadService,
) -> None:
    def _root() -> Path:
        # A folder that is not a git repository uses its private git copy for threads.
        return thread_root(workspace.require().root)

    async def _act(call: Awaitable[dict[str, Any]]) -> dict[str, Any]:
        try:
            item = await call
        except ThreadError as exc:
            raise HTTPException(status_code=exc.status_code, detail=str(exc)) from exc
        return {"thread": item, **await asyncio.to_thread(threads.snapshot, _root())}

    @app.post("/workspace/super/threads/{thread_id}/message")
    async def super_thread_message(
        request: Request, thread_id: str, body: ThreadMessageBody
    ) -> dict[str, Any]:
        auth.authenticate_http(request, require_csrf=True)
        return await _act(threads.message_thread(_root(), thread_id, body.text, by_user=True))

    @app.post("/workspace/super/threads/{thread_id}/approve")
    async def super_thread_approve(request: Request, thread_id: str) -> dict[str, Any]:
        auth.authenticate_http(request, require_csrf=True)
        return await _act(threads.approve_thread(_root(), thread_id))

    @app.post("/workspace/super/threads/{thread_id}/retry")
    async def super_thread_retry(
        request: Request, thread_id: str, body: ThreadRetryBody | None = None
    ) -> dict[str, Any]:
        auth.authenticate_http(request, require_csrf=True)
        model = body.model if body else None
        fresh = body.fresh if body else False
        return await _act(threads.retry_thread(_root(), thread_id, model=model, fresh=fresh))

    @app.post("/workspace/super/threads/{thread_id}/cancel")
    async def super_thread_cancel(request: Request, thread_id: str) -> dict[str, Any]:
        auth.authenticate_http(request, require_csrf=True)
        return await _act(threads.cancel_thread(_root(), thread_id))

    @app.post("/workspace/super/threads/{thread_id}/integrate")
    async def super_thread_integrate(request: Request, thread_id: str) -> dict[str, Any]:
        auth.authenticate_http(request, require_csrf=True)
        return await _act(threads.integrate_thread(_root(), thread_id))

    @app.post("/workspace/super/threads/{thread_id}/pull-request")
    async def super_thread_pull_request(request: Request, thread_id: str) -> dict[str, Any]:
        auth.authenticate_http(request, require_csrf=True)
        return await _act(threads.open_thread_pr(_root(), thread_id))


def _register_workspace_super_routes(
    app: FastAPI,
    auth: ACPTransportAuth,
    workspace: WorkspaceHolder,
    runner: SuperDispatchRunner,
) -> None:
    _register_super_read_routes(app, auth, workspace, runner)
    _register_super_write_routes(app, auth, workspace, runner)
    _register_super_run_routes(app, auth, workspace, runner)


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
) -> None:
    @app.websocket("/ws/acp")
    async def acp_websocket(ws: WebSocket) -> None:
        if await _reject_ws_if_needed(ws, auth, limiter):
            return
        await ws.accept()
        reader = _WebSocketLineReader(ws)
        writer = _WebSocketLineWriter(ws)
        acp_server = server_factory()
        acp_server.share_sandbox_pool(sandbox_pool)
        acp_server.share_thread_service(thread_service)
        acp_server.share_swarm_service(swarm_service)
        try:
            await acp_server.serve(reader, writer)
        finally:
            writer.close()

    @app.websocket("/ws/workspace/watch")
    async def workspace_watch_ws(ws: WebSocket) -> None:
        if await _reject_ws_if_needed(ws, auth, limiter):
            return
        bridge = _ws_project_bridge(ws, workspace)
        if bridge is None:
            await ws.close(code=4409)
            return
        initial_snapshot = await asyncio.to_thread(bridge.snapshot_files)
        await ws.accept()
        await _run_watch_loop(ws, bridge, watch_interval_seconds, initial_snapshot)

    @app.websocket("/ws/terminal")
    async def workspace_terminal_ws(ws: WebSocket) -> None:
        if await _reject_ws_if_needed(ws, auth, limiter):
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
) -> FastAPI:
    """Create the authenticated FastAPI app hosting ACP WebSocket and workspace routes.

    ``workspace_root`` may be ``None``: Studio then starts with no folder open and
    the client opens one through ``POST /workspace/open``. ``browse_start`` is the
    folder the picker suggests first (defaults to the user's home folder).
    ``config_loader`` returns the provider list for the API key routes, and
    ``credential_store`` is where Studio saves keys (default: the user key file).
    ``image_builder`` builds the bundled sandbox images Studio offers to build.
    """
    origins = tuple(allowed_origins) if allowed_origins is not None else DEFAULT_ALLOWED_ORIGINS
    auth = ACPTransportAuth(
        bearer_token=bearer_token,
        token_env_var=token_env_var,
        session_ttl_seconds=session_ttl_seconds,
        tls_enabled=tls_enabled,
        allowed_origins=origins,
    )
    limiter = SlidingWindowRateLimiter(
        max_requests=rate_limit_requests,
        window_seconds=rate_limit_window_seconds,
    )
    workspace = WorkspaceHolder(workspace_root, browse_start=browse_start)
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
        lifespan=_lifespan,
    )
    app.state.acp_auth = auth
    app.state.sandbox_pool = sandbox_pool
    app.state.port_forwarder = forwarder
    app.state.workspace = workspace

    # Added first so it runs inside the security middleware, after the origin
    # and rate checks.
    _attach_project_scope_middleware(app, workspace)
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
    _register_auth_and_health_routes(app, auth, workspace)
    _register_workspace_select_routes(app, auth, workspace, sandbox_pool, layouts)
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
        registry=_image_registry(config_loader or load_config)
    )
    register_sandbox_image_routes(app, auth, app.state.sandbox_images)
    register_layout_routes(app, auth, layouts, lambda: workspace.root)
    if dist_root is not None:
        _register_studio_static_routes(app, dist_root)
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
    )
    return app


def _image_registry(config_loader: Callable[..., Any]) -> str:
    """The registry bundled sandbox images are pulled from; ``""`` when config fails."""
    try:
        return str(config_loader().sandbox.image_registry)
    except Exception:  # noqa: BLE001 - a broken config must not stop Studio
        return ""
