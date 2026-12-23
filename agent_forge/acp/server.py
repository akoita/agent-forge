"""Bidirectional JSON-RPC 2.0 ACP server exposing Agent Forge to editors."""

from __future__ import annotations

import asyncio
import contextlib
import json
import sys
import uuid
from contextlib import redirect_stdout
from datetime import UTC, datetime
from functools import partial
from pathlib import Path
from typing import TYPE_CHECKING, Any

from agent_forge.acp.error_catalog import describe_error
from agent_forge.acp.model_check import CHECK_MODEL_METHOD, ModelCheckCache, check_model
from agent_forge.acp.preferences import preferences_path, remembered_model
from agent_forge.acp.protocol import (
    AGENT_INFO,
    IMAGE_ONLY_PROMPT_TEXT,
    JSONRPC_INTERNAL_ERROR,
    JSONRPC_INVALID_PARAMS,
    JSONRPC_INVALID_REQUEST,
    JSONRPC_METHOD_NOT_FOUND,
    JSONRPC_PARSE_ERROR,
    PENDING_TURN_KEY,
    USAGE_NOTIFICATION,
    PromptImageError,
    build_agent_capabilities,
    build_session_config_options,
    build_session_modes,
    build_super_plan_update,
    build_usage_notification,
    cheaper_model_options,
    classify_tool_kind,
    extract_prompt_images,
    extract_prompt_text,
    make_error,
    make_notification,
    make_request,
    make_response,
    map_run_state_to_stop_reason,
    map_stream_event_to_acp_updates,
)
from agent_forge.acp.server_conversations import (
    ARCHIVE_METHOD,
    DELETE_METHOD,
    MOVE_METHOD,
    ConversationsMixin,
)
from agent_forge.acp.server_naming import SessionNamingMixin
from agent_forge.acp.server_session_tools import SessionToolsMixin
from agent_forge.acp.server_sessions import SessionLifecycleMixin
from agent_forge.acp.server_state import (
    ALLOW_PATTERN_OPTION,
    STOPPED_BY_USER,
    ACPSession,
    AsyncLineReader,
    AsyncLineWriter,
    RunExecutor,
    _approved_pattern,
    _clamp_protocol_version,
    _ClientBufferReadFileTool,
    _derive_mode_id,
    _normalize_client_path,
    _parse_permission_option,
    _permission_options,
    _SessionPlanBoard,
    _shell_command,
    _StdioReaderAdapter,
    _StdioWriterAdapter,
    _worktree_meta,
)
from agent_forge.acp.session_admin import (
    FORK_METHOD,
    RECEIPTS_METHOD,
    RENAME_METHOD,
    keep_receipt,
    keep_turn_error,
    turn_outcome,
)
from agent_forge.acp.session_checkpoints import (
    ACCEPT_METHOD,
    ATTRIBUTION_METHOD,
    CLEAR_ATTRIBUTION_METHOD,
    DIFF_METHOD,
    LIST_METHOD,
    REJECT_METHOD,
    REWIND_METHOD,
    STAGED_METHOD,
    SessionCheckpoints,
)
from agent_forge.acp.session_plan import (
    PLAN_COMMENT_METHOD,
    PLAN_EDIT_METHOD,
    PLAN_GET_METHOD,
    PLAN_MODE_ID,
    load_plan,
    plan_update,
    record_checks,
    save_plan,
    turn_task,
)
from agent_forge.acp.session_worktrees import (
    MERGE_METHOD,
)
from agent_forge.acp.shadow_repo import thread_root
from agent_forge.acp.super_swarms import SwarmService
from agent_forge.acp.super_threads import ThreadService
from agent_forge.acp.supervisor import (
    SUPERVISOR_ROLE,
    build_supervisor_prompt,
    create_supervisor_registry,
    null_sandbox_factory,
    supervisor_web_access,
    with_supervisor_web_tools,
)
from agent_forge.acp.turn_roles import (
    AGENT_SHARED_CHAT_NOTE,
    has_supervisor_prompt,
    keep_turn_role,
    landing_needs_answer,
    mark_outside_text,
    prompt_role,
    supervisor_shared_chat_note,
)
from agent_forge.agent.approvals import (
    ApprovalGate,
    ApprovalRequest,
    command_matches_pattern,
    suggest_command_pattern,
)
from agent_forge.agent.budget import CancellationToken
from agent_forge.agent.models import AgentConfig, AgentRun, RunState
from agent_forge.agent.permission_levels import (
    REVIEW_STEP_CATEGORY,
    decide_by_level,
)
from agent_forge.agent.session import SessionStore
from agent_forge.agent.session_title import (
    SessionTitler,
    TitleWriter,
    write_title,
)
from agent_forge.config import ForgeConfig, load_config
from agent_forge.connections import ConnectionOptions
from agent_forge.observability import get_logger
from agent_forge.orchestration.event_stream import (
    JournalEventSink,
    StreamEvent,
    sanitize_event_data,
)
from agent_forge.orchestration.events import Event, EventBus, EventType
from agent_forge.sandbox.base import changed_protected_paths, snapshot_protected_paths
from agent_forge.sandbox.warm import DEFAULT_SESSION_IDLE_TIMEOUT_SECONDS, WarmSandboxPool
from agent_forge.tools.sandbox_permission import (
    RequestSandboxPermissionTool,
    is_session_grantable,
)
from agent_forge.tools.update_plan import UpdatePlanTool

if TYPE_CHECKING:
    from collections.abc import Awaitable, Callable

    from agent_forge.tools.base import ToolRegistry

#: Report a session's sandbox network, or turn it off (RFC-008).
NETWORK_METHOD = "_agentforge/network"

logger = get_logger("acp")

__all__ = [
    "ALLOW_PATTERN_OPTION",
    "NETWORK_METHOD",
    "STOPPED_BY_USER",
    "ACPServer",
    "ACPSession",
    "AsyncLineReader",
    "AsyncLineWriter",
    "RunExecutor",
]


class ACPServer(SessionLifecycleMixin, SessionToolsMixin, ConversationsMixin, SessionNamingMixin):
    """JSON-RPC 2.0 ACP agent server bridged to Agent Forge runs and approvals."""

    def __init__(
        self,
        *,
        config: ForgeConfig | None = None,
        approval_mode: str = "prompt",
        provider_override: str | None = None,
        model_override: str | None = None,
        sandbox_backend_override: str | None = None,
        max_iterations_override: int | None = None,
        permission_timeout_seconds: float = 300.0,
        session_store: SessionStore | None = None,
        run_executor: RunExecutor | None = None,
        sandbox_factory: Any = None,
        provider_factory: Any = None,
        tools_factory: Any = None,
        auth_methods: list[dict[str, Any]] | None = None,
        enable_client_fs_read: bool = True,
        sandbox_pool: WarmSandboxPool | None = None,
        checkpoints_enabled: bool | None = None,
        title_writer: TitleWriter | None = None,
    ) -> None:
        self._config = config or load_config()
        self._approval_mode = approval_mode
        self._provider_override = provider_override
        self._model_override = model_override
        self._sandbox_backend_override = sandbox_backend_override
        self._max_iterations_override = max_iterations_override
        self._permission_timeout_seconds = permission_timeout_seconds
        self._session_store = session_store or SessionStore()
        self._sandbox_factory = sandbox_factory
        self._provider_factory = provider_factory
        self._tools_factory = tools_factory
        self._auth_methods = [dict(item) for item in (auth_methods or [])]
        self._enable_client_fs_read = enable_client_fs_read
        self._run_executor = run_executor or self._default_run_executor
        self._sessions: dict[str, ACPSession] = {}
        self._model_checks = ModelCheckCache()
        self._checkpoints = SessionCheckpoints(
            lambda payload: self._send_json(payload), enabled=checkpoints_enabled
        )
        # A scripted model or executor writes no titles unless the caller adds a writer.
        scripted = run_executor is not None or provider_factory is not None
        self._titler = SessionTitler(
            self._session_named, writer=title_writer or (None if scripted else write_title)
        )
        self._background_tasks: set[asyncio.Task[None]] = set()
        #: Sessions whose plan check results changed and must be re-sent.
        self._plan_dirty: set[str] = set()
        self._pending_client_requests: dict[int, asyncio.Future[dict[str, Any]]] = {}
        self._next_outbound_id = 0
        self._write_lock = asyncio.Lock()
        self._writer: AsyncLineWriter | None = None
        self._initialized = False
        self._client_capabilities: dict[str, Any] = {}
        self._client_info: dict[str, Any] = {}
        self._authenticated_method: str | None = None
        # A shared pool (the Studio bridge) outlives this connection, so sandboxes
        # survive a browser reload. Without one, the server owns a private pool.
        self._owns_sandbox_pool = sandbox_pool is None
        self._thread_service: ThreadService | None = None
        self._swarm_service: SwarmService | None = None
        self._sandbox_pool = sandbox_pool or WarmSandboxPool(
            idle_timeout_seconds=getattr(
                self._config.sandbox,
                "session_idle_timeout_seconds",
                DEFAULT_SESSION_IDLE_TIMEOUT_SECONDS,
            )
        )

    def client_supports_fs_read(self) -> bool:
        """Return True when both server and client enable ``fs/read_text_file``."""
        if not self._enable_client_fs_read:
            return False
        fs_caps = self._client_capabilities.get("fs")
        return isinstance(fs_caps, dict) and bool(fs_caps.get("readTextFile"))

    async def read_client_text_file(
        self,
        session: ACPSession,
        path: str,
        *,
        line: int | None = None,
        limit: int | None = None,
    ) -> str | None:
        """Request workspace-contained file content from the ACP client's editor buffers."""
        if not self.client_supports_fs_read() or self._writer is None:
            return None
        resolved = _normalize_client_path(session.cwd, path)
        if resolved is None:
            return None
        params: dict[str, Any] = {"sessionId": session.session_id, "path": resolved}
        if line is not None:
            params["line"] = line
        if limit is not None:
            params["limit"] = limit
        try:
            resp = await self._request_client(
                "fs/read_text_file",
                params,
                session=session,
                timeout=min(self._permission_timeout_seconds, 10.0),
            )
        except (TimeoutError, asyncio.CancelledError):
            return None
        if "_error" in resp:
            return None
        content = resp.get("content")
        return content if isinstance(content, str) else None

    def _wrapped_tools_factory(self, session: ACPSession) -> Callable[[], ToolRegistry]:
        base_factory = self._tools_factory

        def _factory() -> ToolRegistry:
            if base_factory is not None:
                registry: ToolRegistry = base_factory()
            else:
                from agent_forge.tools import create_default_registry

                registry = create_default_registry()
            if not registry.has("request_sandbox_permission"):
                registry.register(RequestSandboxPermissionTool())
            if self.client_supports_fs_read() and registry.has("read_file"):
                inner = registry.get("read_file")
                registry.register(
                    _ClientBufferReadFileTool(
                        inner,
                        lambda path: self.read_client_text_file(session, path),
                    ),
                    replace=True,
                )
            return registry

        return _factory

    async def _default_run_executor(
        self,
        session: ACPSession,
        prompt_text: str,
        cfg: ForgeConfig,
        agent_cfg: AgentConfig,
        event_bus: EventBus,
        approval_gate: ApprovalGate,
        cancellation_token: CancellationToken,
    ) -> AgentRun:
        from agent_forge.agent.runner import _resolve_context_engine_for_config, run_agent_task
        from agent_forge.llm.credentials import missing_key_message, resolve_api_key
        from agent_forge.llm.qualification import is_api_key_required

        assert session.dev_session is not None  # noqa: S101
        provider_name = agent_cfg.provider
        api_key = ""
        provider_factory = self._provider_factory
        if session.turn_dry_run:
            from agent_forge.llm.scripted import ScriptedTourProvider

            provider_factory = lambda _name, _key: ScriptedTourProvider()  # noqa: E731
        elif self._provider_factory is None:
            provider_cfg = cfg.providers.get(provider_name)
            env_name = provider_cfg.api_key_env if provider_cfg is not None else ""
            base_url = provider_cfg.base_url if provider_cfg is not None else ""
            api_key = resolve_api_key(env_name).value
            if is_api_key_required(cfg, provider_name, base_url=base_url) and not api_key:
                raise RuntimeError(missing_key_message(provider_name, env_name))

        if session.acting_role == SUPERVISOR_ROLE:
            return await self._run_supervisor_turn(
                session,
                prompt_text,
                cfg,
                agent_cfg,
                provider_name,
                api_key,
                provider_factory,
                event_bus,
                approval_gate,
                cancellation_token,
            )

        switched = has_supervisor_prompt(session.dev_session)
        if session.context_engine is None and cfg.context.enabled:
            session.context_engine = _resolve_context_engine_for_config(
                session.work_dir,
                prompt_text,
                cfg,
                agent_cfg,
                dev_session=session.dev_session,
            )

        # A staged or worktree agent reads its own folder, not the editor's buffers.
        tools_factory = self._with_plan_tool(
            session,
            self._wrapped_tools_factory(session)
            if self.client_supports_fs_read() and session.work_dir == session.cwd
            else self._tools_factory,
        )
        return await run_agent_task(
            prompt_text,
            session.work_dir,
            cfg,
            agent_cfg,
            provider_name,
            api_key,
            event_bus=event_bus,
            cancellation_token=cancellation_token,
            approval_gate=approval_gate,
            context_engine=session.context_engine,
            dev_session=session.dev_session,
            sandbox_factory=self._sandbox_factory,
            provider_factory=provider_factory,
            tools_factory=tools_factory,
            task_images=list(session.turn_images) or None,
            stream_tokens=True,
            warm_sandbox=self._sandbox_pool.lease(session.session_id),
            renew_prompt=switched,
            instructions=AGENT_SHARED_CHAT_NOTE if switched else None,
            connections=self._connection_options(session),
        )

    def _with_plan_tool(
        self, session: ACPSession, base_factory: Callable[[], ToolRegistry] | None
    ) -> Callable[[], ToolRegistry]:
        """Add ``update_plan``, bound to this session's plan document (#346)."""

        def _factory() -> ToolRegistry:
            if base_factory is not None:
                registry = base_factory()
            else:
                from agent_forge.tools import create_default_registry

                registry = create_default_registry()
            registry.register(UpdatePlanTool(_SessionPlanBoard(self, session)), replace=True)
            return registry

        return _factory

    async def send_plan(self, session: ACPSession, plan: dict[str, Any]) -> None:
        """Send the plan document to the client."""
        await self._send_json(
            make_notification("session/update", plan_update(session.session_id, plan))
        )

    async def _run_supervisor_turn(
        self,
        session: ACPSession,
        prompt_text: str,
        cfg: ForgeConfig,
        agent_cfg: AgentConfig,
        provider_name: str,
        api_key: str,
        provider_factory: Any,
        event_bus: EventBus,
        approval_gate: ApprovalGate,
        cancellation_token: CancellationToken,
    ) -> AgentRun:
        """Run one Super-Agent turn: thread tools only, no sandbox, no repo context."""
        from agent_forge.agent.runner import run_agent_task

        assert session.dev_session is not None  # noqa: S101

        sup_cfg = cfg.model_copy(deep=True)
        sup_cfg.context.enabled = False
        sup_cfg.subagents.enabled = False
        sup_cfg.mcp.servers = {}
        sup_cfg.plugins.enabled = False
        agent_cfg.context_enabled = False
        service = self.thread_service
        swarms = self.swarm_service
        try:
            swarms_on = swarms.enabled(thread_root(Path(session.cwd)))
        except Exception:  # noqa: BLE001 — a bad config must not break the supervisor
            swarms_on = False
        provider, model = agent_cfg.provider, agent_cfg.model
        # Full access lets the Super-Agent read the web; every other level keeps it off (#635).
        dev = session.dev_session
        web = supervisor_web_access(cfg, full_access=session.permission_level == "full")
        return await run_agent_task(
            prompt_text,
            session.cwd,
            sup_cfg,
            agent_cfg,
            provider_name,
            api_key,
            event_bus=event_bus,
            cancellation_token=cancellation_token,
            approval_gate=approval_gate,
            dev_session=session.dev_session,
            sandbox_factory=null_sandbox_factory,
            provider_factory=provider_factory,
            tools_factory=lambda: with_supervisor_web_tools(
                create_supervisor_registry(
                    service,
                    thread_root(Path(session.cwd)),
                    provider=provider,
                    model=model,
                    swarms=swarms if swarms_on else None,
                    chat_id=session.session_id,
                    # Text from outside could steer this turn, so landing work asks each time.
                    confirm_landing=lambda: landing_needs_answer(dev, session.role),
                ),
                cfg,
                web,
            ),
            discover_extensions=False,
            stream_tokens=True,
            task_images=list(session.turn_images) or None,
            system_prompt=build_supervisor_prompt(
                session.cwd,
                swarms=swarms_on,
                on_ready=service.on_ready(thread_root(Path(session.cwd))),
                web=web,
            )
            + supervisor_shared_chat_note(
                session.dev_session, separate_copy=session.work_dir != session.cwd
            ),
            connections=self._connection_options(session),
        )

    @staticmethod
    def _connection_options(session: ACPSession) -> ConnectionOptions | None:
        """The user's connected services for one turn, limited to the session's project."""
        if session.turn_dry_run or session.dev_session is None:
            return None
        return ConnectionOptions(
            project_dir=session.cwd, on_outside_text=partial(mark_outside_text, session.dev_session)
        )

    def _default_session_provider(self) -> str:
        if self._provider_override:
            return self._provider_override
        remembered = self._remembered_model()
        if remembered is not None and not self._model_override:
            return remembered[0]
        return self._config.agent.default_provider

    def _default_session_model(self) -> str:
        if self._model_override:
            return self._model_override
        remembered = self._remembered_model()
        if remembered is not None and not self._provider_override:
            return remembered[1]
        return self._config.agent.default_model

    @property
    def _preferences_path(self) -> Path:
        return preferences_path()

    def _remembered_model(self) -> tuple[str, str] | None:
        """Return the provider and model the user last picked, if still valid."""
        return remembered_model(self._config.providers)

    def _remember_model(self, session: ACPSession) -> None:
        """Save the session's provider and model as the default for new sessions."""
        provider = session.provider or self._default_session_provider()
        model = session.model or self._default_session_model()
        path = self._preferences_path
        try:
            path.parent.mkdir(parents=True, exist_ok=True)
            tmp = path.with_suffix(".tmp")
            tmp.write_text(json.dumps({"provider": provider, "model": model}), encoding="utf-8")
            tmp.replace(path)
        except OSError as exc:
            logger.warning("acp_preferences_write_failed", error=str(exc))

    def _build_session_config(
        self,
        session: ACPSession,
    ) -> tuple[ForgeConfig, AgentConfig]:
        cfg = self._config.model_copy(deep=True)
        if session.mcp_servers:
            cfg.mcp.servers.update(session.mcp_servers)
        if self._sandbox_backend_override:
            cfg.sandbox.backend = self._sandbox_backend_override
        provider = session.provider or self._default_session_provider()
        model = session.model or self._default_session_model()
        approval_mode = session.acting_approval_mode or self._approval_mode
        execution_mode = session.execution_mode or cfg.agent.execution_mode
        if session.acting_role == SUPERVISOR_ROLE:
            execution_mode = "tool_calling"  # it has no sandbox to run code in
        max_iter = self._max_iterations_override or cfg.agent.max_iterations
        agent_cfg = AgentConfig(
            max_iterations=max_iter,
            max_tokens_per_run=cfg.agent.max_tokens_per_run,
            model=model,
            provider=provider,
            temperature=cfg.agent.temperature,
            max_output_tokens=cfg.agent.max_output_tokens,
            resume_cut_off_replies=cfg.agent.resume_cut_off_replies,
            refusal_fallback=cfg.agent.refusal_fallback,
            usage_notes=False,  # a person is watching; no per-step countdown
            approval_mode=approval_mode,
            execution_mode=execution_mode,
            post_edit_diagnostics=cfg.agent.post_edit_diagnostics,
            max_cost_usd=cfg.agent.max_cost_usd,
            max_duration_seconds=cfg.agent.max_duration_seconds,
            budget_action=cfg.agent.budget_action,
            context_enabled=cfg.context.enabled,
            reasoning_effort=session.reasoning_effort or cfg.agent.reasoning_effort,
            thinking_mode=cfg.agent.thinking_mode,
            thinking_budget_tokens=cfg.agent.thinking_budget_tokens,
            thinking_level=cfg.agent.thinking_level,
        )
        if session.acting_role != SUPERVISOR_ROLE:
            from agent_forge.agent.runner import _hook_specs

            agent_cfg.hooks = _hook_specs(cfg, None, session.cwd or None)
        return cfg, agent_cfg

    def _session_modes_and_config(self, session: ACPSession) -> dict[str, Any]:
        provider = session.provider or self._default_session_provider()
        model = session.model or self._default_session_model()
        approval_mode = session.approval_mode or self._approval_mode
        execution_mode = session.execution_mode or self._config.agent.execution_mode
        mode_id = session.mode_id or _derive_mode_id(approval_mode, execution_mode)
        return {
            "modes": build_session_modes(mode_id),
            "configOptions": build_session_config_options(
                mode_id=mode_id,
                provider=provider,
                model=model,
                execution_mode=execution_mode,
                config=self._config,
                permission_level=session.permission_level,
                reasoning_effort=session.reasoning_effort,
            ),
            "_meta": {
                "cwd": session.cwd,
                "agentForge": {"worktree": _worktree_meta(session)},
            },
        }

    def _turn_end_meta(
        self, run: AgentRun, session: ACPSession, stream_state: dict[str, Any]
    ) -> dict[str, Any]:
        """Return the turn's receipt and, for a failed run, its error card data."""
        from agent_forge.agent.journal import RunJournal

        try:
            journal = RunJournal(run.id)
            entries = journal.load()
        except (OSError, ValueError) as exc:
            logger.warning("acp_journal_unavailable", run_id=run.id, error=str(exc))
            journal, entries = None, []
        meta: dict[str, Any] = {}
        receipt = self._turn_receipt(entries, session)
        if receipt is not None:
            checks = self._plan_checks(entries, session)
            if checks:
                receipt["plan"] = checks
            meta["receipt"] = receipt
        # A Super-Agent turn runs nothing in the chat's sandbox, so it has none to report.
        supervised = session.acting_role == SUPERVISOR_ROLE
        network = None if supervised else self._network_status(session)
        if network is not None and network.get("mode") not in (None, "off"):
            meta["network"] = network
        describe = getattr(self._session_sandbox(session), "describe", None)
        if callable(describe) and not supervised:
            where = describe()
            if isinstance(where, dict):
                # Where this turn's commands ran (ADR-039), for the turn receipt.
                meta["sandbox"] = where
        if session.auto_grants:
            # What the access level allowed without asking during this turn.
            meta["autoGrants"] = list(session.auto_grants)
            session.auto_grants.clear()
        protected = changed_protected_paths(
            session.protected_snapshot, snapshot_protected_paths(session.work_dir)
        )
        if protected:
            # Git hooks, git config or editor tasks changed: they can run on the host.
            meta["protectedChanges"] = protected
        if run.state == RunState.FAILED:
            failed_seq = next(
                (
                    e.seq
                    for e in reversed(entries)
                    if e.kind == "state_transition" and e.data.get("to_state") == "failed"
                ),
                None,
            )
            link = (
                {"path": str(journal.path), "seq": failed_seq}
                if journal is not None and failed_seq is not None
                else None
            )
            meta["error"] = describe_error(
                run.error or "The run failed.",
                error_type=str(stream_state.get("error_type") or ""),
                run_id=run.id,
                journal=link,
            ).to_meta()
        return {"agentForge": meta} if meta else {}

    def _plan_checks(self, entries: list[Any], session: ACPSession) -> list[dict[str, Any]]:
        """Mark each plan step's check met, failed or not run in this turn (#346)."""
        dev = session.dev_session
        if dev is None or session.acting_role == SUPERVISOR_ROLE:
            return []
        plan = load_plan(dev)
        if not plan["steps"]:
            return []
        rows = record_checks(plan, entries, session.turn_number)
        save_plan(dev, plan)
        self._plan_dirty.add(session.session_id)
        return rows

    def _turn_receipt(self, entries: list[Any], session: ACPSession) -> dict[str, Any] | None:
        """Return the receipt of a turn that called a tool, else ``None``."""
        from agent_forge.agent.receipt import build_turn_receipt
        from agent_forge.observability.cost import build_pricing_overrides

        receipt = build_turn_receipt(
            entries,
            pricing_overrides=build_pricing_overrides(self._config),
            workspace_root=session.work_dir,
        )
        return receipt if receipt["tool_calls"] else None

    async def _send_json(self, message: dict[str, Any]) -> None:
        writer = self._writer
        if writer is None:
            return
        encoded = (json.dumps(message, ensure_ascii=False) + "\n").encode("utf-8")
        async with self._write_lock:
            writer.write(encoded)
            await writer.drain()

    async def _request_client(
        self,
        method: str,
        params: dict[str, Any],
        *,
        session: ACPSession,
        timeout: float,
    ) -> dict[str, Any]:
        self._next_outbound_id += 1
        req_id = self._next_outbound_id
        loop = asyncio.get_running_loop()
        future: asyncio.Future[dict[str, Any]] = loop.create_future()
        self._pending_client_requests[req_id] = future
        session.pending_permission_ids.add(req_id)
        try:
            await self._send_json(make_request(req_id, method, params))
            return await asyncio.wait_for(future, timeout=timeout)
        finally:
            self._pending_client_requests.pop(req_id, None)
            session.pending_permission_ids.discard(req_id)

    def _resolve_client_response(self, msg: dict[str, Any]) -> None:
        raw_id = msg.get("id")
        if not isinstance(raw_id, int):
            return
        future = self._pending_client_requests.get(raw_id)
        if future is None or future.done():
            return
        if "error" in msg and msg["error"] is not None:
            future.set_result({"outcome": {"outcome": "cancelled"}, "_error": msg["error"]})
            return
        result = msg.get("result")
        future.set_result(result if isinstance(result, dict) else {})

    async def _handle_initialize(
        self,
        req_id: int | str | None,
        params: dict[str, Any],
    ) -> None:
        self._initialized = True
        caps = params.get("clientCapabilities")
        self._client_capabilities = dict(caps) if isinstance(caps, dict) else {}
        info = params.get("clientInfo")
        self._client_info = dict(info) if isinstance(info, dict) else {}
        version = _clamp_protocol_version(params.get("protocolVersion"))
        await self._send_json(
            make_response(
                req_id,
                {
                    "protocolVersion": version,
                    "agentCapabilities": build_agent_capabilities(),
                    "agentInfo": dict(AGENT_INFO),
                    "authMethods": [dict(item) for item in self._auth_methods],
                },
            )
        )

    async def _handle_authenticate(
        self,
        req_id: int | str | None,
        params: dict[str, Any],
    ) -> None:
        method_id = str(params.get("methodId", "")).strip()
        advertised = {str(item.get("id", "")) for item in self._auth_methods}
        if not method_id or method_id not in advertised:
            await self._send_json(
                make_error(
                    req_id,
                    JSONRPC_INVALID_PARAMS,
                    f"Unsupported authentication method: {method_id!r}",
                )
            )
            return
        self._authenticated_method = method_id
        await self._send_json(make_response(req_id, {}))

    def _make_permission_gate(self, session: ACPSession) -> ApprovalGate:
        mode = session.acting_approval_mode or self._approval_mode
        # Read now: an answer that comes late still counts for the role that asked.
        allowed = session.acting_categories
        patterns = (
            [] if session.acting_role == SUPERVISOR_ROLE else session.allowed_command_patterns
        )

        async def _confirm(request: ApprovalRequest) -> bool:
            grant = decide_by_level(
                session.permission_level,
                request.category,
                session.work_dir,
                reversible=self._checkpoints.store_for(session.work_dir) is not None,
            )
            if grant is not None:
                session.auto_grants.append({"tool": request.tool_name, **grant.as_dict()})
                return True
            if request.category in allowed:
                return True
            command = _shell_command(request)
            if command and any(command_matches_pattern(command, p) for p in patterns):
                return True
            call_id = f"perm_{uuid.uuid4().hex[:12]}"
            policy: dict[str, Any] = {
                "category": request.category,
                "reason": request.reason,
                "rule": request.rule,
                "mode": mode,
            }
            if command:
                policy["suggestedPattern"] = suggest_command_pattern(command)
            params = {
                "sessionId": session.session_id,
                "toolCall": {
                    "toolCallId": call_id,
                    "title": request.tool_name,
                    "kind": classify_tool_kind(request.tool_name),
                    "status": "pending",
                    "rawInput": request.arguments,
                },
                "options": _permission_options(request),
                # Why the gate asked: the rule it evaluated, for clients that show it.
                "_meta": {"agentForge": {"policy": policy}},
            }
            try:
                resp = await self._request_client(
                    "session/request_permission",
                    params,
                    session=session,
                    timeout=self._permission_timeout_seconds,
                )
            except (TimeoutError, asyncio.CancelledError):
                return False
            approved, remember = _parse_permission_option(resp)
            remember = (
                remember
                and is_session_grantable(request.category)
                and request.category != REVIEW_STEP_CATEGORY
            )
            if approved and remember:
                allowed.add(request.category)
            pattern = _approved_pattern(resp) if approved else ""
            if pattern and pattern not in patterns:
                patterns.append(pattern)
            if remember or pattern:
                self._persist_acp_session(session)
            return approved

        return ApprovalGate(
            mode=mode,
            callback=_confirm,
            review_every_step=session.permission_level == "review",
        )

    async def _attach_acp_event_forwarder(
        self,
        session: ACPSession,
        event_bus: EventBus,
    ) -> tuple[list[str], dict[str, Any]]:
        seq_counter = 0
        tool_call_ids = _ToolCallIds()
        sub_ids: list[str] = []
        stream_state: dict[str, Any] = {"saw_assistant_delta": False, "error_type": ""}

        async def _forward(event: Event) -> None:
            nonlocal seq_counter
            clean_data, truncated = sanitize_event_data(event.data)
            stream_ev = StreamEvent(
                seq=seq_counter,
                type=event.type.value,
                run_id=event.run_id,
                timestamp=event.timestamp.isoformat(),
                data=clean_data,
                truncated=truncated,
            )
            seq_counter += 1
            if event.type == EventType.ASSISTANT_DELTA and str(clean_data.get("delta", "") or ""):
                stream_state["saw_assistant_delta"] = True
            if event.type == EventType.RUN_FAILED:
                stream_state["error_type"] = str(clean_data.get("error_type") or "")
            usage = (
                build_usage_notification(
                    stream_ev,
                    session.session_id,
                    cheaper_models=cheaper_model_options(
                        session.model or self._default_session_model(),
                        session.provider or self._default_session_provider(),
                        self._config,
                    ),
                )
                if stream_ev.type == "token.usage"
                else None
            )
            if usage is not None:
                await self._send_json(make_notification(USAGE_NOTIFICATION, usage))
            call_id = self._resolve_tool_call_id(event, seq_counter, tool_call_ids)
            for payload in map_stream_event_to_acp_updates(
                stream_ev,
                session.session_id,
                tool_call_id=call_id,
            ):
                await self._send_json(make_notification("session/update", payload))
            if event.type == EventType.TOOL_COMPLETED and call_id:
                await self._checkpoints.after_tool(
                    session,
                    session.turn_number,
                    str(event.data.get("tool_name", "") or ""),
                    call_id,
                )

        for etype in EventType:
            sub_ids.append(await event_bus.subscribe(etype, _forward))
        return sub_ids, stream_state

    @staticmethod
    def _resolve_tool_call_id(
        event: Event,
        seq: int,
        calls: _ToolCallIds,
    ) -> str | None:
        return calls.resolve(event, seq)

    async def _send_agent_text(self, session_id: str, text: str) -> None:
        await self._send_json(
            make_notification(
                "session/update",
                {
                    "sessionId": session_id,
                    "update": {
                        "sessionUpdate": "agent_message_chunk",
                        "content": {"type": "text", "text": text},
                    },
                },
            )
        )

    async def _send_super_plan(self, session_id: str, ledger: Any) -> None:
        tickets = ledger.list_tickets()
        if tickets:
            await self._send_json(
                make_notification("session/update", build_super_plan_update(session_id, tickets))
            )

    async def _super_resolve_inbox(self, session_id: str, ledger: Any, verb: str, rest: str) -> str:
        from agent_forge.orchestration.super_agent import AttentionBudget

        parts = rest.split(None, 1)
        if not parts:
            return f"Usage: /super {verb} <item_id> [note]"
        item_id = parts[0]
        note = parts[1] if len(parts) > 1 else ""
        try:
            changed = AttentionBudget().resolve_item(
                ledger,
                item_id,
                "approve" if verb == "approve" else "reject",
                resolution_note=note,
            )
        except KeyError:
            return f"Inbox item not found: {item_id}"
        await self._send_super_plan(session_id, ledger)
        return f"Resolved {item_id} ({verb}); updated {len(changed)} ticket(s)."

    async def _super_integrate(self, session: ACPSession, ledger: Any, event_bus: EventBus) -> str:
        from agent_forge.orchestration.super_agent import TicketState
        from agent_forge.orchestration.super_agent_dispatcher import (
            SuperAgentDispatcher,
            TicketExecutionContext,
            WorkerExecutionResult,
        )

        async def _noop(_ctx: TicketExecutionContext) -> WorkerExecutionResult:
            return WorkerExecutionResult(success=False, error="No worker execution configured")

        dispatcher = SuperAgentDispatcher(
            repo_path=session.cwd,
            ledger=ledger,
            worker_fn=_noop,
            event_bus=event_bus,
            worktree_root=self._config.super_agent.worktree_root or None,
            worktree_branch_prefix=self._config.super_agent.worktree_branch_prefix,
        )
        outcomes = await dispatcher.integrate_ready_tickets()
        await self._send_super_plan(session.session_id, ledger)
        ok = sum(1 for o in outcomes if o.ticket.state == TicketState.INTEGRATED)
        return f"Integrated {ok} verified ticket(s) out of {len(outcomes)} candidate(s)."

    async def _dispatch_super_subcommand(
        self,
        session: ACPSession,
        verb: str,
        rest: str,
        event_bus: EventBus,
    ) -> str:
        from agent_forge.orchestration.super_agent_store import (
            build_super_router,
            load_super_ledger,
        )

        ledger, _dir = load_super_ledger(session.cwd, config=self._config)
        if verb == "status":
            await self._send_super_plan(session.session_id, ledger)
            return (
                f"Super-Agent: {len(ledger.list_tickets())} ticket(s), "
                f"{len(ledger.list_inbox(unresolved_only=True))} unresolved Inbox item(s)."
            )
        if verb == "inbox":
            items = ledger.list_inbox(unresolved_only=True)
            if not items:
                return "Super-Agent Attention Inbox is empty."
            return "Super-Agent Inbox:\n" + "\n".join(
                f"- [{it.item_id}] ({it.kind}) {it.summary}" for it in items
            )
        if verb == "run":
            if not rest:
                return "Usage: /super run <goal>"
            router = build_super_router(
                session.cwd, ledger, config=self._config, event_bus=event_bus
            )
            route = await router.route_input(rest, source="acp")
            await self._send_super_plan(session.session_id, ledger)
            return (
                f"Routed {route.project_input.input_id}: "
                f"{len(route.admitted_ids)} admitted, {len(route.blocked_ids)} blocked."
            )
        if verb in {"approve", "reject"}:
            return await self._super_resolve_inbox(session.session_id, ledger, verb, rest)
        if verb == "integrate":
            return await self._super_integrate(session, ledger, event_bus)
        return (
            "Usage: /super <run <goal> | status | inbox | approve <id> | reject <id> | integrate>"
        )

    async def _maybe_handle_super_command(
        self,
        req_id: int | str | None,
        session: ACPSession,
        prompt_text: str,
        event_bus: EventBus,
    ) -> bool:
        stripped = prompt_text.strip()
        if stripped != "/super" and not stripped.startswith("/super "):
            return False
        arg_text = stripped[len("/super") :].strip()
        parts = arg_text.split(None, 1)
        verb = parts[0].lower() if parts else "status"
        rest = parts[1].strip() if len(parts) > 1 else ""
        reply = await self._dispatch_super_subcommand(session, verb, rest, event_bus)
        await self._send_agent_text(session.session_id, reply)
        await self._send_json(make_response(req_id, {"stopReason": "end_turn"}))
        return True

    async def _plan_turn_task(self, session: ACPSession, prompt_text: str) -> str:
        """The turn's task: the prompt plus plan-mode rules and plan changes (#346)."""
        dev = session.dev_session
        if dev is None or session.acting_role == SUPERVISOR_ROLE:
            return prompt_text
        from agent_forge.acp.session_skills import expand_skill_command

        # "/<skill> request" loads that skill's instructions for this turn (#626).
        expanded = await expand_skill_command(self._config, session.cwd, prompt_text)
        prompt_text = expanded or prompt_text
        plan = load_plan(dev)
        before = (plan["revision"], plan["agentRevision"])
        task = turn_task(prompt_text, plan, plan_mode=session.mode_id == PLAN_MODE_ID)
        if (plan["revision"], plan["agentRevision"]) != before or task != prompt_text:
            save_plan(dev, plan)
            await self.send_plan(session, plan)
        return task

    async def _execute_prompt_turn(
        self,
        req_id: int | str | None,
        session: ACPSession,
        prompt_text: str,
    ) -> None:
        cfg, agent_cfg = self._build_session_config(session)
        if session.turn_dry_run:
            from agent_forge.llm.scripted import TOUR_MODEL

            agent_cfg.model = TOUR_MODEL
            agent_cfg.context_enabled = False
        event_bus = EventBus()
        sink = JournalEventSink()
        token = CancellationToken()
        session.cancellation_token = token
        session.auto_grants.clear()
        session.protected_snapshot = snapshot_protected_paths(session.work_dir)
        gate = self._make_permission_gate(session)
        await sink.attach(event_bus)
        sub_ids, stream_state = await self._attach_acp_event_forwarder(session, event_bus)
        assert session.dev_session is not None  # noqa: S101
        turns_before = len(session.dev_session.turns)
        session.turn_number = turns_before + 1
        # Saved before the run, so a turn cut by a crash or kill still shows its
        # prompt on reload instead of vanishing (#464).
        session.dev_session.metadata[PENDING_TURN_KEY] = {
            "prompt": prompt_text,
            "started_at": datetime.now(UTC).isoformat(),
            "role": session.acting_role,
        }
        await self._save_starting_turn(session, prompt_text)
        try:
            await self._checkpoints.before_turn(session, session.turn_number, prompt_text)
            if await self._maybe_handle_super_command(req_id, session, prompt_text, event_bus):
                return
            task = await self._plan_turn_task(session, prompt_text)
            self._name_session(session, cfg, agent_cfg, prompt_text)
            run = await self._run_executor(
                session,
                task,
                cfg,
                agent_cfg,
                event_bus,
                gate,
                token,
            )
            if len(session.dev_session.turns) == turns_before:
                session.dev_session.record_turn(
                    prompt=prompt_text,
                    run=run,
                    context_engine=session.context_engine,
                )
            # The transcript shows what the user typed, not the plan notes added to it.
            session.dev_session.turns[-1].prompt = prompt_text
            keep_turn_role(session.dev_session, session.acting_role)
            end_meta = self._turn_end_meta(run, session, stream_state)
            if session.session_id in self._plan_dirty:
                self._plan_dirty.discard(session.session_id)
                assert session.dev_session is not None  # noqa: S101
                await self.send_plan(session, load_plan(session.dev_session))
            receipt = end_meta.get("agentForge", {}).get("receipt")
            state = str(getattr(run.state, "value", run.state))
            session.dev_session.metadata["last_outcome"] = turn_outcome(state, receipt)
            keep_receipt(session.dev_session, receipt)
            keep_turn_error(session.dev_session, end_meta.get("agentForge", {}).get("error"))
            self._persist_acp_session(session)
            self._name_session(session, cfg, agent_cfg)
            final_text = session.dev_session.turns[-1].response
            if not stream_state["saw_assistant_delta"] and final_text and final_text.strip():
                await self._send_json(
                    make_notification(
                        "session/update",
                        {
                            "sessionId": session.session_id,
                            "update": {
                                "sessionUpdate": "agent_message_chunk",
                                "content": {"type": "text", "text": final_text},
                            },
                        },
                    )
                )
            await self._checkpoints.after_turn(
                session,
                session.turn_number,
                run.id,
                end_meta.get("agentForge", {}).get("receipt"),
            )
            await self._send_json(
                make_response(
                    req_id,
                    {
                        "stopReason": map_run_state_to_stop_reason(run.state),
                        "_meta": {
                            "runId": run.id,
                            "runState": run.state.value,
                            **end_meta,
                        },
                    },
                )
            )
        except Exception as exc:
            info = describe_error(str(exc), error_type=type(exc).__name__)
            if info.code == "unknown":
                logger.exception("acp_prompt_failed", session_id=session.session_id, exc_info=exc)
            else:
                # A known failure (no key, Docker down...) is explained to the user;
                # its traceback only adds noise to the console, so it goes to DEBUG.
                logger.error(
                    "acp_prompt_failed",
                    session_id=session.session_id,
                    code=info.code,
                    error=info.detail,
                    error_type=type(exc).__name__,
                )
                logger.debug("acp_prompt_failed_traceback", exc_info=exc)
            session.dev_session.metadata["last_outcome"] = "failed"
            keep_turn_error(session.dev_session, info.to_meta(), turns_before=turns_before)
            # The session list shows the failure; saving must not hide the error reply.
            with contextlib.suppress(Exception):
                self._persist_acp_session(session)
            await self._send_json(
                make_error(
                    req_id,
                    JSONRPC_INTERNAL_ERROR,
                    info.as_text(),
                    data={"agentForge": {"error": info.to_meta()}},
                )
            )
        finally:
            if session.dev_session.metadata.pop(PENDING_TURN_KEY, None) is not None:
                with contextlib.suppress(Exception):
                    self._persist_acp_session(session)
            for sid in sub_ids:
                await event_bus.unsubscribe(sid)
            await sink.detach(event_bus)
            session.active_run_task = None
            session.cancellation_token = None
            session.turn_images = []
            session.turn_dry_run = False
            session.turn_role = ""

    async def _handle_session_prompt(
        self,
        req_id: int | str | None,
        params: dict[str, Any],
    ) -> None:
        session_id = str(params.get("sessionId", "")).strip()
        session = self._sessions.get(session_id)
        if session is None:
            await self._send_json(
                make_error(req_id, JSONRPC_INVALID_PARAMS, f"Unknown sessionId: {session_id!r}")
            )
            return
        if session.active_run_task is not None and not session.active_run_task.done():
            await self._send_json(
                make_error(req_id, JSONRPC_INVALID_REQUEST, "Session already has an active turn")
            )
            return
        try:
            images = extract_prompt_images(params.get("prompt"))
        except PromptImageError as exc:
            await self._send_json(make_error(req_id, JSONRPC_INVALID_PARAMS, str(exc)))
            return
        prompt_text = extract_prompt_text(params.get("prompt"), session.cwd)
        if not prompt_text and images:
            prompt_text = IMAGE_ONLY_PROMPT_TEXT
        if not prompt_text:
            await self._send_json(
                make_error(req_id, JSONRPC_INVALID_PARAMS, "Prompt content must not be empty")
            )
            return
        try:
            role = prompt_role(params, session.role)
        except ValueError as exc:
            await self._send_json(make_error(req_id, JSONRPC_INVALID_PARAMS, str(exc)))
            return
        session.turn_images = images
        session.turn_role = role
        meta = params.get("_meta")
        agent_meta = meta.get("agentForge") if isinstance(meta, dict) else None
        session.turn_dry_run = isinstance(agent_meta, dict) and agent_meta.get("dryRun") is True
        session.active_run_task = asyncio.create_task(
            self._execute_prompt_turn(req_id, session, prompt_text)
        )

    async def _handle_check_model(
        self,
        req_id: int | str | None,
        params: dict[str, Any],
    ) -> None:
        """Answer ``_agentforge/check_model`` without holding up other requests."""
        session_id = str(params.get("sessionId", "")).strip()
        session = self._sessions.get(session_id)
        if session is None:
            await self._send_json(
                make_error(req_id, JSONRPC_INVALID_PARAMS, f"Unknown sessionId: {session_id!r}")
            )
            return
        cfg, agent_cfg = self._build_session_config(session)

        async def _run() -> None:
            result = await check_model(
                cfg,
                agent_cfg.provider,
                agent_cfg.model,
                cache=self._model_checks,
                provider_factory=self._provider_factory,
            )
            await self._send_json(make_response(req_id, result))

        task = asyncio.create_task(_run())
        self._background_tasks.add(task)
        task.add_done_callback(self._background_tasks.discard)

    async def _dispatch_message(self, msg: dict[str, Any]) -> None:
        if "method" not in msg:
            self._resolve_client_response(msg)
            return
        method = str(msg.get("method", ""))
        req_id = msg.get("id")
        raw_params = msg.get("params")
        params = raw_params if isinstance(raw_params, dict) else {}

        handlers: dict[str, Callable[[int | str | None, dict[str, Any]], Awaitable[None]]] = {
            "initialize": self._handle_initialize,
            "authenticate": self._handle_authenticate,
            "session/new": self._handle_session_new,
            "session/load": self._handle_session_load,
            "session/list": self._handle_session_list,
            "session/set_config_option": self._handle_session_set_config_option,
            "session/set_mode": self._handle_session_set_mode,
            "session/prompt": self._handle_session_prompt,
            CHECK_MODEL_METHOD: self._handle_check_model,
            LIST_METHOD: self._handle_list_checkpoints,
            REWIND_METHOD: self._handle_rewind,
            DIFF_METHOD: self._handle_diff,
            ACCEPT_METHOD: self._handle_accept_hunks,
            REJECT_METHOD: self._handle_reject_hunks,
            STAGED_METHOD: self._handle_staged,
            ATTRIBUTION_METHOD: self._handle_attribution,
            CLEAR_ATTRIBUTION_METHOD: self._handle_clear_attribution,
            NETWORK_METHOD: self._handle_network,
            RENAME_METHOD: self._handle_session_rename,
            FORK_METHOD: self._handle_session_fork,
            MERGE_METHOD: self._handle_session_merge,
            RECEIPTS_METHOD: self._handle_session_receipts,
            ARCHIVE_METHOD: self._handle_session_archive,
            DELETE_METHOD: self._handle_session_delete,
            MOVE_METHOD: self._handle_session_move,
            PLAN_GET_METHOD: self._handle_plan_get,
            PLAN_EDIT_METHOD: self._handle_plan_edit,
            PLAN_COMMENT_METHOD: self._handle_plan_comment,
        }
        if method == "session/cancel":
            await self._handle_session_cancel(params)
            return
        handler = handlers.get(method)
        if handler is None:
            if req_id is not None:
                await self._send_json(
                    make_error(req_id, JSONRPC_METHOD_NOT_FOUND, f"Unknown method: {method}")
                )
            return
        await handler(req_id, params)

    @property
    def running_turns(self) -> int:
        """Sessions with a turn in progress, also one that waits for an approval."""
        tasks = [session.active_run_task for session in self._sessions.values()]
        return sum(task is not None and not task.done() for task in tasks)

    async def _shutdown_sessions(self) -> None:
        active_tasks: list[asyncio.Task[None]] = []
        for session in self._sessions.values():
            if session.cancellation_token is not None:
                session.cancellation_token.cancel("ACP server shutting down")
            for req_id in list(session.pending_permission_ids):
                fut = self._pending_client_requests.get(req_id)
                if fut is not None and not fut.done():
                    fut.set_result({"outcome": {"outcome": "cancelled"}})
            if session.active_run_task is not None and not session.active_run_task.done():
                active_tasks.append(session.active_run_task)
        if active_tasks:
            await asyncio.gather(*active_tasks, return_exceptions=True)
        await self._titler.close()
        if self._owns_sandbox_pool:
            await self._sandbox_pool.close_all()

    def share_thread_service(self, service: ThreadService) -> None:
        """Use the bridge's thread service, so Studio and the supervisor see the same threads."""
        self._thread_service = service

    @property
    def thread_service(self) -> ThreadService:
        """Thread service the supervisor's tools act on."""
        if self._thread_service is None:
            self._thread_service = ThreadService(session_store=self._session_store)
        return self._thread_service

    def share_swarm_service(self, service: SwarmService) -> None:
        """Use the bridge's swarm service, so every connection follows the same swarms."""
        self._swarm_service = service

    @property
    def swarm_service(self) -> SwarmService:
        """Swarm service the supervisor's swarm tools act on."""
        if self._swarm_service is None:
            self._swarm_service = SwarmService(self.thread_service)
        return self._swarm_service

    def share_sandbox_pool(self, pool: WarmSandboxPool) -> None:
        """Use a pool that outlives this connection; its owner stops the sandboxes."""
        self._sandbox_pool = pool
        self._owns_sandbox_pool = False

    @property
    def sandbox_pool(self) -> WarmSandboxPool:
        """Warm sandboxes of this server's sessions, keyed by session id."""
        return self._sandbox_pool

    async def serve(self, reader: AsyncLineReader, writer: AsyncLineWriter) -> None:
        """Process newline-delimited JSON-RPC 2.0 ACP traffic until EOF."""
        self._writer = writer
        try:
            while True:
                raw_line = await reader.readline()
                if not raw_line:
                    break
                line = raw_line.decode("utf-8", errors="replace").strip()
                if not line:
                    continue
                try:
                    msg = json.loads(line)
                except json.JSONDecodeError as exc:
                    await self._send_json(make_error(None, JSONRPC_PARSE_ERROR, str(exc)))
                    continue
                if not isinstance(msg, dict):
                    await self._send_json(
                        make_error(None, JSONRPC_INVALID_REQUEST, "Message must be a JSON object")
                    )
                    continue
                await self._dispatch_message(msg)
        finally:
            await self._shutdown_sessions()
            self._writer = None

    async def serve_stdio(self) -> None:
        """Serve ACP over process ``sys.stdin`` / ``sys.stdout``, routing logs to stderr."""
        reader = _StdioReaderAdapter(sys.stdin.buffer)
        writer = _StdioWriterAdapter(sys.stdout.buffer)
        try:
            with redirect_stdout(sys.stderr):
                await self.serve(reader, writer)
        finally:
            writer.close()


class _ToolCallIds:
    """Pairs tool events of one run with the ACP ``toolCallId`` of their call.

    Events carry the agent's own call id when they can, which keeps parallel
    calls to the same tool apart. Without it, calls of one tool complete in
    the order they started.
    """

    def __init__(self) -> None:
        self._open_by_tool: dict[str, list[str]] = {}
        self._by_agent_id: dict[str, str] = {}

    def resolve(self, event: Event, seq: int) -> str | None:
        tool_name = str(event.data.get("tool_name", "") or "")
        if not tool_name:
            return None
        agent_id = str(event.data.get("tool_call_id", "") or "")
        open_calls = self._open_by_tool.setdefault(tool_name, [])
        if event.type == EventType.TOOL_CALLED:
            cid = f"call-{seq}"
            open_calls.append(cid)
            if agent_id:
                self._by_agent_id[agent_id] = cid
            return cid
        if event.type not in (EventType.TOOL_OUTPUT, EventType.TOOL_COMPLETED):
            return None
        known = self._by_agent_id.get(agent_id) if agent_id else None
        cid = known or (open_calls[0] if open_calls else f"call-{seq}")
        if event.type == EventType.TOOL_COMPLETED:
            if cid in open_calls:
                open_calls.remove(cid)
            self._by_agent_id.pop(agent_id, None)
        return cid
