"""ACP session state and the helpers the ACP server shares with its handler mixins."""

from __future__ import annotations

import asyncio
import contextlib
import os
import posixpath
from collections.abc import Awaitable, Callable
from dataclasses import dataclass, field
from pathlib import Path
from typing import TYPE_CHECKING, Any, BinaryIO, Protocol

from agent_forge.acp.protocol import (
    ACP_PROTOCOL_VERSION,
    EFFORT_LEVELS,
    LEGACY_MODE_IDS,
)
from agent_forge.acp.session_plan import PLAN_MODE_ID
from agent_forge.acp.session_worktrees import (
    WORKTREE_KEY,
    SessionWorktree,
)
from agent_forge.acp.staging import STAGED_DIR_KEY
from agent_forge.agent.access import shell_command
from agent_forge.agent.approvals import (
    ApprovalGate,
    ApprovalRequest,
)
from agent_forge.agent.budget import CancellationToken
from agent_forge.agent.models import AgentConfig, AgentRun
from agent_forge.agent.permission_levels import (
    DEFAULT_PERMISSION_LEVEL,
    LEVEL_APPROVAL_MODE,
    level_for_approval_mode,
    normalize_level,
)
from agent_forge.agent.session import DevSession, SessionStore, SessionSummary
from agent_forge.config import ForgeConfig, MCPServerSettings
from agent_forge.observability import get_logger
from agent_forge.orchestration.events import EventBus
from agent_forge.super_agent.supervisor import (
    AGENT_ROLE,
    SUPERVISOR_ROLE,
)
from agent_forge.super_agent.turn import super_agent_approval_mode
from agent_forge.tools.base import WORKSPACE_ROOT, Tool, ToolResult, validate_path
from agent_forge.tools.sandbox_permission import (
    is_session_grantable,
)
from agent_forge.workspace_root import sandbox_root

if TYPE_CHECKING:
    from agent_forge.acp.model_check import ModelCheckCache
    from agent_forge.acp.session_checkpoints import (
        SessionCheckpoints,
    )
    from agent_forge.agent.context import ContextEngine
    from agent_forge.llm.base import ImageContent
    from agent_forge.orchestration.session_hub import Position, SessionHub
    from agent_forge.people import Person
    from agent_forge.sandbox.base import Sandbox
    from agent_forge.sandbox.warm import WarmSandboxPool
    from agent_forge.shared_approvals import Answerer
    from agent_forge.super_agent.super_swarms import SwarmService
    from agent_forge.super_agent.super_threads import ThreadService

logger = get_logger("acp")


#: Shown in the transcript when the user presses Stop.
STOPPED_BY_USER = "Stopped at your request."

_LIST_PAGE_SIZE = 50
_VALID_APPROVAL_MODES = frozenset({"prompt", "auto", "deny"})
_VALID_EXECUTION_MODES = frozenset({"tool_calling", "code_mode"})


class AsyncLineReader(Protocol):
    """Minimal async line reader interface satisfied by ``asyncio.StreamReader``."""

    async def readline(self) -> bytes:
        """Read one newline-terminated line or ``b''`` on EOF."""


class AsyncLineWriter(Protocol):
    """Minimal async writer interface satisfied by ``asyncio.StreamWriter``."""

    def write(self, data: bytes) -> Any:
        """Buffer outbound encoded JSON-RPC bytes."""

    async def drain(self) -> None:
        """Flush buffered outbound bytes."""

    def close(self) -> None:
        """Close the outbound writer."""


class _StdioWriterAdapter:
    """Thread-safe writer targeting the captured binary stdout stream."""

    def __init__(self, stream: BinaryIO) -> None:
        self._stream = stream

    def write(self, data: bytes) -> None:
        self._stream.write(data)
        self._stream.flush()

    async def drain(self) -> None:
        await asyncio.to_thread(self._stream.flush)

    def close(self) -> None:
        with contextlib.suppress(OSError):
            self._stream.flush()


class _StdioReaderAdapter:
    """Async line reader wrapping a binary input stream without epoll assumptions."""

    def __init__(self, stream: BinaryIO) -> None:
        self._stream = stream

    async def readline(self) -> bytes:
        return await asyncio.to_thread(self._stream.readline)


@dataclass
class ACPSession:
    """Active ACP session state shared across turns."""

    session_id: str
    cwd: str
    mcp_servers: dict[str, MCPServerSettings] = field(default_factory=dict)
    allowed_categories: set[str] = field(default_factory=set)
    #: Shell command globs the user approved with "Allow commands like this".
    allowed_command_patterns: list[str] = field(default_factory=list)
    provider: str = ""
    model: str = ""
    approval_mode: str = "prompt"
    execution_mode: str = "tool_calling"
    mode_id: str = "code"
    #: Access level from the composer picker (RFC-008); set only by the client.
    permission_level: str = DEFAULT_PERMISSION_LEVEL
    #: Effort from the composer picker; empty uses ``agent.reasoning_effort``.
    reasoning_effort: str = ""
    #: Id of the person whose prompt started the turn in progress (RFC-018).
    turn_person: str = ""
    #: Who answered each approval of the turn, for the turn receipt.
    approval_log: list[dict[str, Any]] = field(default_factory=list)
    #: Requests the access level allowed without asking, for the turn receipt.
    auto_grants: list[dict[str, str]] = field(default_factory=list)
    #: Protected workspace files at turn start, to report what the turn changed there.
    protected_snapshot: dict[str, tuple[int, int]] = field(default_factory=dict)
    dev_session: DevSession | None = None
    context_engine: ContextEngine | None = None
    active_run_task: asyncio.Task[None] | None = None
    cancellation_token: CancellationToken | None = None
    pending_permission_ids: set[int] = field(default_factory=set)
    pending_answers: set[asyncio.Future[dict[str, Any]]] = field(default_factory=set)
    """Questions put to a client and not answered yet, whichever connection asked."""
    turn_images: list[ImageContent] = field(default_factory=list)
    """Images attached to the prompt of the turn in flight; cleared when it ends."""
    turn_dry_run: bool = False
    """The turn in flight runs on the scripted tour model, with no key; cleared when it ends."""
    turn_number: int = 0
    """1-based number of the turn in flight, for its checkpoints."""
    role: str = AGENT_ROLE
    """``agent`` for a coding chat, ``supervisor`` for the Super-Agent chat that runs threads."""
    turn_role: str = ""
    """Who takes the turn in flight (RFC-011); empty between turns."""
    supervisor_categories: set[str] = field(default_factory=set)
    """Categories the user always allows for the Super-Agent, apart from the Agent's."""

    @property
    def acting_role(self) -> str:
        """The role whose tools and limits apply now: the turn's, else the session's."""
        return self.turn_role or self.role

    @property
    def read_only(self) -> bool:
        """Whether the mode promises that nothing changes (Ask and Plan)."""
        return self.mode_id in _READ_ONLY_MODES

    @property
    def acting_approval_mode(self) -> str:
        """The approval mode of the acting role; "" leaves it to the server's default."""
        if self.approval_mode == "deny" or self.read_only:
            return "deny"
        if self.acting_role == SUPERVISOR_ROLE:
            return super_agent_approval_mode(self.approval_mode)
        if self.role == SUPERVISOR_ROLE:
            # The session keeps the supervisor's "prompt"; an Agent turn follows its level.
            return LEVEL_APPROVAL_MODE[self.permission_level]
        return self.approval_mode

    @property
    def acting_categories(self) -> set[str]:
        """The "always allow" answers of the acting role; one role's never cover the other."""
        if self.acting_role == SUPERVISOR_ROLE:
            return self.supervisor_categories
        return self.allowed_categories

    def __post_init__(self) -> None:
        if self.dev_session is None:
            self.dev_session = DevSession(repo_path=self.cwd, id=self.session_id)

    @property
    def worktree(self) -> SessionWorktree | None:
        """The session's own git worktree (#345), while it exists."""
        raw = self.dev_session.metadata.get(WORKTREE_KEY) if self.dev_session else None
        tree = SessionWorktree.from_meta(raw)
        return tree if tree is not None and Path(tree.path).is_dir() else None

    @property
    def home_dir(self) -> str:
        """The session's own folder: its worktree, else the user's folder."""
        tree = self.worktree
        return tree.path if tree is not None else self.cwd

    @property
    def staged(self) -> bool:
        """Whether the agent works in a scratch copy (staged mode, ADR-034)."""
        return self.work_dir != self.home_dir

    @property
    def work_dir(self) -> str:
        """The folder the agent edits and runs in: the scratch copy when staged."""
        staged = self.dev_session.metadata.get(STAGED_DIR_KEY) if self.dev_session else None
        if isinstance(staged, str) and staged and Path(staged).is_dir():
            return staged
        return self.home_dir


def _saved_effort(acp_meta: Any) -> str:
    """The effort a restored session had picked, or empty for the configured default."""
    raw = acp_meta.get("reasoning_effort") if isinstance(acp_meta, dict) else None
    return raw if isinstance(raw, str) and raw in EFFORT_LEVELS and raw != "default" else ""


RunExecutor = Callable[
    [ACPSession, str, ForgeConfig, AgentConfig, EventBus, ApprovalGate, CancellationToken],
    Awaitable[AgentRun],
]


class _ClientBufferReadFileTool(Tool):
    """Wrap sandbox ``read_file`` to consult the ACP client's unsaved editor buffers first."""

    def __init__(
        self,
        inner: Tool,
        read_client_fn: Callable[[str], Awaitable[str | None]],
    ) -> None:
        self._inner = inner
        self._read_client_fn = read_client_fn

    @property
    def name(self) -> str:
        return self._inner.name

    @property
    def side_effecting(self) -> bool:
        return self._inner.side_effecting

    @property
    def description(self) -> str:
        return self._inner.description

    @property
    def parameters(self) -> dict[str, Any]:
        return self._inner.parameters

    async def execute(self, arguments: dict[str, Any], sandbox: Sandbox) -> ToolResult:
        raw_path = str(arguments.get("path", "") or "").strip()
        if raw_path:
            try:
                resolved_ws = validate_path(raw_path, sandbox_root(sandbox))
            except ValueError:
                resolved_ws = ""
            if resolved_ws:
                client_text = await self._read_client_fn(raw_path)
                if client_text is not None:
                    return ToolResult(
                        output=client_text,
                        exit_code=0,
                        metadata={
                            "locations": [{"path": resolved_ws, "line": 1}],
                            "source": "client_fs",
                        },
                    )
        return await self._inner.execute(arguments, sandbox)


#: Permission option that approves this command and later ones matching a glob.
ALLOW_PATTERN_OPTION = "allow_pattern"


def _parse_permission_option(
    response_payload: dict[str, Any],
) -> tuple[bool, bool]:
    """Return ``(approved, remember_always)`` from ``session/request_permission``."""
    outcome = response_payload.get("outcome")
    if not isinstance(outcome, dict) or outcome.get("outcome") != "selected":
        return False, False
    option_id = str(outcome.get("optionId", "")).strip()
    if option_id == "allow_always":
        return True, True
    if option_id in ("allow_once", ALLOW_PATTERN_OPTION):
        return True, False
    return False, False


def _approved_pattern(response_payload: dict[str, Any]) -> str:
    """Return the command glob of an "Allow commands like this" answer, else ``""``."""
    outcome = response_payload.get("outcome")
    if not isinstance(outcome, dict) or outcome.get("optionId") != ALLOW_PATTERN_OPTION:
        return ""
    meta = outcome.get("_meta")
    agent_forge_meta = meta.get("agentForge") if isinstance(meta, dict) else None
    pattern = agent_forge_meta.get("pattern") if isinstance(agent_forge_meta, dict) else None
    return pattern.strip()[:500] if isinstance(pattern, str) else ""


def _permission_options(request: ApprovalRequest) -> list[dict[str, str]]:
    options = [{"optionId": "allow_once", "name": "Allow once", "kind": "allow_once"}]
    if is_session_grantable(request.category):
        options.append(
            {"optionId": "allow_always", "name": "Always allow category", "kind": "allow_always"}
        )
    if shell_command(request):
        options.append(
            {
                "optionId": ALLOW_PATTERN_OPTION,
                "name": "Allow commands like this",
                "kind": "allow_always",
            }
        )
    options.append({"optionId": "reject_once", "name": "Reject", "kind": "reject_once"})
    return options


def _clamp_protocol_version(raw_version: Any) -> int:
    if isinstance(raw_version, int) and not isinstance(raw_version, bool) and raw_version >= 1:
        return min(raw_version, ACP_PROTOCOL_VERSION)
    return ACP_PROTOCOL_VERSION


#: Modes that deny every mutating tool call; plan mode only writes the plan (#346).
_READ_ONLY_MODES = frozenset({"ask", PLAN_MODE_ID})


def _derive_mode_id(approval_mode: str, execution_mode: str) -> str:
    if execution_mode == "code_mode":
        return "code_mode"
    if approval_mode == "deny":
        return "ask"
    return "code"


def _saved_level(acp_meta: Any, approval_mode: str) -> str:
    raw = acp_meta.get("permission_level") if isinstance(acp_meta, dict) else None
    try:
        return normalize_level(raw)
    except ValueError:
        return level_for_approval_mode(approval_mode)


def _apply_access_level(session: ACPSession, level: str) -> None:
    """Set the session's access level and the approval mode behind it."""
    session.permission_level = level
    if session.mode_id in _READ_ONLY_MODES:
        return  # read-only denies every gated call, whatever the level
    if session.role == SUPERVISOR_ROLE:
        session.approval_mode = "prompt"  # merging a thread always asks
        return
    session.approval_mode = LEVEL_APPROVAL_MODE[level]


def _apply_mode_selection(session: ACPSession, mode_id: str) -> None:
    if mode_id in LEGACY_MODE_IDS:
        # Old clients' "Autonomous" mode is the Full access level now.
        session.mode_id = "code"
        session.execution_mode = "tool_calling"
        _apply_access_level(session, "full")
        return
    session.mode_id = mode_id
    if mode_id in _READ_ONLY_MODES:
        session.execution_mode = "tool_calling"
        session.approval_mode = "deny"
        return
    session.execution_mode = "code_mode" if mode_id == "code_mode" else "tool_calling"
    _apply_access_level(session, session.permission_level)


def _requested_worktree(params: dict[str, Any]) -> bool:
    """Whether the client asks for a session in its own worktree (#345)."""
    meta = params.get("_meta")
    forge = meta.get("agentForge") if isinstance(meta, dict) else None
    return isinstance(forge, dict) and forge.get("worktree") is True


def _requested_role(params: dict[str, Any]) -> str:
    """Read the session role a client asks for in ``_meta.agentForge.role``."""
    meta = params.get("_meta")
    forge = meta.get("agentForge") if isinstance(meta, dict) else None
    role = forge.get("role") if isinstance(forge, dict) else None
    return SUPERVISOR_ROLE if role == SUPERVISOR_ROLE else AGENT_ROLE


def _worktree_meta(session: ACPSession) -> dict[str, str] | None:
    """The session's worktree branch and path for Studio, or ``None``."""
    tree = session.worktree
    return {"branch": tree.branch, "path": tree.path} if tree is not None else None


def _map_session_summary(summary: SessionSummary) -> dict[str, Any]:
    return {
        "sessionId": summary.id,
        "cwd": summary.repo_path,
        "title": summary.title or "Untitled session",
        "updatedAt": summary.updated_at.isoformat(),
        "_meta": {
            "provider": summary.provider,
            "model": summary.model,
            "turnCount": summary.turn_count,
            "role": summary.role or AGENT_ROLE,
            "outcome": summary.last_outcome,
            "forkedFrom": summary.forked_from or None,
            "worktreeBranch": summary.worktree_branch or None,
            "archived": summary.archived,
        },
    }


def _normalize_client_path(cwd: str, raw_path: str) -> str | None:
    cleaned = raw_path.strip()
    if not cleaned:
        return None
    if cleaned == WORKSPACE_ROOT or cleaned.startswith(WORKSPACE_ROOT + "/"):
        rel = posixpath.relpath(cleaned, WORKSPACE_ROOT)
        candidate = Path(cwd, rel)
    elif os.path.isabs(cleaned):
        candidate = Path(cleaned)
    else:
        candidate = Path(cwd, cleaned)
    root = Path(cwd).resolve()
    try:
        resolved = candidate.resolve()
    except OSError:
        return None
    if not resolved.is_relative_to(root):
        return None
    return str(resolved)


class _ServerState:
    """State the ACP server's handler mixins share (see ``ACPServer.__init__``)."""

    _config: ForgeConfig
    _approval_mode: str
    _provider_override: str | None
    _model_override: str | None
    _sandbox_backend_override: str | None
    _max_iterations_override: int | None
    _permission_timeout_seconds: float
    _session_store: SessionStore
    _sandbox_factory: Any
    _provider_factory: Any
    _tools_factory: Any
    _auth_methods: list[dict[str, Any]]
    _enable_client_fs_read: bool
    _run_executor: RunExecutor
    _sessions: dict[str, ACPSession]
    _hub: SessionHub
    _model_checks: ModelCheckCache
    _checkpoints: SessionCheckpoints
    _background_tasks: set[asyncio.Task[None]]
    _plan_dirty: set[str]
    _pending_client_requests: dict[int, asyncio.Future[dict[str, Any]]]
    _next_outbound_id: int
    _write_lock: asyncio.Lock
    _writer: AsyncLineWriter | None
    _initialized: bool
    _client_capabilities: dict[str, Any]
    _client_info: dict[str, Any]
    _authenticated_method: str | None
    _owns_sandbox_pool: bool
    _thread_service: ThreadService | None
    _swarm_service: SwarmService | None
    _sandbox_pool: WarmSandboxPool

    if TYPE_CHECKING:

        async def _send_json(
            self, message: dict[str, Any], *, exclude_self: bool = False
        ) -> None: ...

        async def _send_direct(self, message: dict[str, Any]) -> None: ...

        def _allows(self, action: str) -> bool: ...

        def _identity(self) -> dict[str, str]: ...

        def _is_guest(self) -> bool: ...

        async def _send_followed(self, message: dict[str, Any]) -> None: ...

        def _guest_may_open(self, folder: str) -> bool: ...

        async def _handle_session_cancel(self, params: dict[str, Any]) -> None: ...

        def _options_for_me(self, params: dict[str, Any]) -> dict[str, Any]: ...

        def _person(self) -> Person | None: ...

        def _answerer(self) -> Answerer | None: ...

        async def _request_client(
            self, method: str, params: dict[str, Any], *, session: ACPSession, timeout: float
        ) -> dict[str, Any]: ...

        async def _follow(
            self, session_id: str, *, after: int | None = None, from_turn_start: bool = False
        ) -> Position: ...

        def _stream_meta(self, position: Position, *, resumed: bool = False) -> dict[str, Any]: ...

        async def send_plan(self, session: ACPSession, plan: dict[str, Any]) -> None: ...

        def persist_session(self, session: ACPSession) -> None: ...

        def _persist_acp_session(self, session: ACPSession) -> None: ...

        def _default_session_provider(self) -> str: ...

        def _default_session_model(self) -> str: ...

        def _remember_model(self, session: ACPSession) -> None: ...

        def _session_modes_and_config(self, session: ACPSession) -> dict[str, Any]: ...

        def _session_folders(self, cwd: str) -> set[str]: ...

        def _stored_session(self, raw_id: Any) -> Any: ...

        @property
        def thread_service(self) -> ThreadService: ...
