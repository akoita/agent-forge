"""ACP server handlers that create, load, persist and configure sessions."""

from __future__ import annotations

import asyncio
import uuid
from pathlib import Path
from typing import TYPE_CHECKING, Any

from agent_forge.acp.protocol import (
    ACP_MODE_IDS,
    EFFORT_LEVELS,
    JSONRPC_INVALID_PARAMS,
    JSONRPC_INVALID_REQUEST,
    LEGACY_MODE_IDS,
    build_available_commands_update,
    build_config_option_update,
    build_current_mode_update,
    build_replay_updates,
    make_error,
    make_notification,
    make_response,
    translate_acp_mcp_servers,
)
from agent_forge.acp.scratch import (
    create_folder,
    is_conversation_folder,
    is_scratch_root,
    owns_folder,
)
from agent_forge.acp.server_shared import requested_resume, with_stream
from agent_forge.acp.server_state import (
    _LIST_PAGE_SIZE,
    _VALID_APPROVAL_MODES,
    _VALID_EXECUTION_MODES,
    STOPPED_BY_USER,
    ACPSession,
    _apply_access_level,
    _apply_mode_selection,
    _derive_mode_id,
    _map_session_summary,
    _requested_role,
    _requested_worktree,
    _saved_effort,
    _saved_level,
    _ServerState,
)
from agent_forge.acp.session_worktrees import (
    WORKTREE_KEY,
    SessionWorktree,
    SessionWorktreeError,
    create_session_worktree,
)
from agent_forge.agent.permission_levels import (
    DEFAULT_PERMISSION_LEVEL,
    level_for_approval_mode,
    normalize_level,
)
from agent_forge.agent.session import DevSession, validate_session_id
from agent_forge.config import MCPServerSettings
from agent_forge.llm.model_choice import model_providers
from agent_forge.observability import get_logger
from agent_forge.super_agent.supervisor import (
    AGENT_ROLE,
    SUPERVISOR_ROLE,
)

if TYPE_CHECKING:
    from collections.abc import Callable


logger = get_logger("acp")


class SessionLifecycleMixin(_ServerState):
    """ACP server handlers that create, load, persist and configure sessions."""

    def persist_session(self, session: ACPSession) -> None:
        """Save the session to the store; a failure is logged, not raised."""
        try:
            self._persist_acp_session(session)
        except Exception as exc:  # noqa: BLE001 — the turn goes on; the next save retries
            logger.warning(
                "acp_session_persist_failed", session_id=session.session_id, error=str(exc)
            )

    def _persist_acp_session(self, session: ACPSession) -> None:
        if session.dev_session is None:
            return
        session.dev_session.repo_path = session.cwd
        session.dev_session.provider = session.provider or self._default_session_provider()
        session.dev_session.model = session.model or self._default_session_model()
        session.dev_session.approval_mode = session.approval_mode or self._approval_mode
        session.dev_session.metadata["role"] = session.role
        session.dev_session.metadata["acp"] = {
            "allowed_categories": sorted(session.allowed_categories),
            "supervisor_categories": sorted(session.supervisor_categories),
            "allowed_command_patterns": list(session.allowed_command_patterns),
            "execution_mode": session.execution_mode,
            "mode_id": session.mode_id,
            "permission_level": session.permission_level,
            "reasoning_effort": session.reasoning_effort,
            "mcp_servers": {
                name: srv.model_dump(mode="json") for name, srv in session.mcp_servers.items()
            },
        }
        self._session_store.save(session.dev_session)

    def _create_acp_session(
        self,
        *,
        session_id: str,
        cwd: str,
        mcp_servers: dict[str, MCPServerSettings],
        role: str = AGENT_ROLE,
    ) -> ACPSession:
        provider = self._default_session_provider()
        model = self._default_session_model()
        execution_mode = self._config.agent.execution_mode
        mode_id = _derive_mode_id(self._approval_mode, execution_mode)
        dev_session = DevSession(
            repo_path=cwd,
            id=session_id,
            provider=provider,
            model=model,
            approval_mode=self._approval_mode,
            sandbox_backend=self._sandbox_backend_override or self._config.sandbox.backend,
            sandbox_image=self._config.sandbox.image,
        )
        session = ACPSession(
            session_id=session_id,
            cwd=cwd,
            mcp_servers=mcp_servers,
            provider=provider,
            model=model,
            approval_mode=self._approval_mode,
            execution_mode=execution_mode,
            mode_id=mode_id,
            permission_level=level_for_approval_mode(self._approval_mode),
            dev_session=dev_session,
            role=role,
        )
        if role == SUPERVISOR_ROLE:
            # Merging a thread always asks the user, whatever the chat's mode.
            session.approval_mode = "prompt"
        self._sessions[session_id] = session
        self._persist_acp_session(session)
        return session

    def _restore_acp_session(
        self,
        *,
        session_id: str,
        raw_cwd: str,
        incoming_mcp: dict[str, MCPServerSettings],
    ) -> ACPSession | None:
        dev_session = self._session_store.load(session_id)
        # A conversation without a project keeps its own folder.
        named = bool(raw_cwd) and not is_scratch_root(raw_cwd)
        target_cwd = str(Path(raw_cwd).resolve()) if named else dev_session.repo_path
        if owns_folder(target_cwd):
            create_folder(Path(target_cwd).name)
        if not target_cwd or not Path(target_cwd).is_dir():
            return None
        acp_meta = dev_session.metadata.get("acp")
        # A terminal chat with no access level picked nothing for Studio: its default
        # approval mode must not turn into Full access here. A refusal still holds.
        picked = isinstance(acp_meta, dict) or dev_session.approval_mode == "deny"
        approval_mode = (dev_session.approval_mode if picked else "") or self._approval_mode
        allowed_categories, mcp_servers, execution_mode, mode_id = self._unpack_acp_meta(
            acp_meta,
            approval_mode,
        )
        if incoming_mcp:
            mcp_servers.update(incoming_mcp)
        raw_patterns = (
            acp_meta.get("allowed_command_patterns") if isinstance(acp_meta, dict) else None
        )
        session = ACPSession(
            session_id=session_id,
            cwd=target_cwd,
            mcp_servers=mcp_servers,
            allowed_categories=allowed_categories,
            allowed_command_patterns=[
                str(p) for p in raw_patterns or [] if isinstance(p, str) and p.strip()
            ],
            provider=self._provider_override or dev_session.provider,
            model=self._model_override or dev_session.model,
            approval_mode=approval_mode,
            execution_mode=execution_mode,
            mode_id=mode_id,
            permission_level=_saved_level(acp_meta, approval_mode),
            reasoning_effort=_saved_effort(acp_meta),
            dev_session=dev_session,
            role=SUPERVISOR_ROLE
            if dev_session.metadata.get("role") == SUPERVISOR_ROLE
            else AGENT_ROLE,
        )
        saved = acp_meta.get("supervisor_categories") if isinstance(acp_meta, dict) else None
        if isinstance(saved, list):
            session.supervisor_categories = {str(cat) for cat in saved if str(cat)}
        elif session.role == SUPERVISOR_ROLE:
            # Saved before the two roles shared a chat: every answer was the supervisor's.
            session.supervisor_categories = session.allowed_categories
            session.allowed_categories = set()
        self._sessions[session_id] = session
        return session

    def _unpack_acp_meta(
        self,
        acp_meta: Any,
        approval_mode: str,
    ) -> tuple[set[str], dict[str, MCPServerSettings], str, str]:
        allowed_categories: set[str] = set()
        mcp_servers: dict[str, MCPServerSettings] = {}
        execution_mode: str = self._config.agent.execution_mode
        mode_id = _derive_mode_id(approval_mode, execution_mode)
        if not isinstance(acp_meta, dict):
            return allowed_categories, mcp_servers, execution_mode, mode_id
        allowed_categories = {
            str(cat) for cat in acp_meta.get("allowed_categories", []) if str(cat)
        }
        raw_saved = acp_meta.get("mcp_servers")
        if isinstance(raw_saved, dict):
            mcp_servers = {
                str(name): MCPServerSettings(**srv)
                for name, srv in raw_saved.items()
                if isinstance(srv, dict)
            }
        raw_exec = str(acp_meta.get("execution_mode", execution_mode))
        if raw_exec in _VALID_EXECUTION_MODES:
            execution_mode = raw_exec
        raw_mode = str(acp_meta.get("mode_id", ""))
        mode_id = (
            raw_mode if raw_mode in ACP_MODE_IDS else _derive_mode_id(approval_mode, execution_mode)
        )
        return allowed_categories, mcp_servers, execution_mode, mode_id

    async def _send_available_commands(self, session_id: str) -> None:
        if not self._initialized:
            return
        session = self._sessions.get(session_id)
        extra: list[dict[str, Any]] = []
        if session is not None and session.role != SUPERVISOR_ROLE:
            from agent_forge.acp.session_skills import skill_commands

            try:
                extra = await asyncio.to_thread(skill_commands, self._config, session.cwd)
            except Exception as exc:  # noqa: BLE001 - a broken skill must not block the session
                logger.warning("acp_skill_commands_failed", error=str(exc))
        # Each connection asks for its own list, so the others are not sent it again.
        await self._send_direct(
            make_notification("session/update", build_available_commands_update(session_id, extra))
        )

    async def _handle_session_new(
        self,
        req_id: int | str | None,
        params: dict[str, Any],
    ) -> None:
        raw_cwd = str(params.get("cwd", "")).strip()
        if not raw_cwd or not Path(raw_cwd).is_dir():
            await self._send_json(
                make_error(
                    req_id,
                    JSONRPC_INVALID_PARAMS,
                    f"Session 'cwd' must be an existing directory: {raw_cwd!r}",
                )
            )
            return
        resolved_cwd = str(Path(raw_cwd).resolve())
        session_id = f"sess_{uuid.uuid4().hex[:16]}"
        mcp_servers = translate_acp_mcp_servers(params.get("mcpServers"))
        worktree: SessionWorktree | None = None
        if _requested_worktree(params):
            try:
                worktree = await create_session_worktree(resolved_cwd, session_id)
            except SessionWorktreeError as exc:
                await self._send_json(make_error(req_id, JSONRPC_INVALID_REQUEST, str(exc)))
                return
        if is_scratch_root(resolved_cwd):
            resolved_cwd = str(create_folder(session_id))
        session = self._create_acp_session(
            session_id=session_id,
            cwd=resolved_cwd,
            mcp_servers=mcp_servers,
            role=_requested_role(params),
        )
        if worktree is not None and session.dev_session is not None:
            session.dev_session.metadata[WORKTREE_KEY] = worktree.to_meta()
            self._persist_acp_session(session)
        await self._sandbox_pool.close_other_workspaces(
            resolved_cwd, keep=self._session_folders(resolved_cwd)
        )
        position = await self._follow(session_id)
        await self._send_json(
            make_response(
                req_id,
                {
                    "sessionId": session_id,
                    **with_stream(
                        self._session_modes_and_config(session), self._stream_meta(position)
                    ),
                },
            )
        )
        await self._send_available_commands(session_id)

    async def _resolve_session_for_load(
        self,
        req_id: int | str | None,
        session_id: str,
        raw_cwd: str,
        incoming_mcp: dict[str, MCPServerSettings],
    ) -> ACPSession | None:
        session = self._sessions.get(session_id)
        if session is not None:
            if raw_cwd and not is_scratch_root(raw_cwd):
                session.cwd = str(Path(raw_cwd).resolve())
            if incoming_mcp:
                session.mcp_servers.update(incoming_mcp)
            return session
        if self._session_store.exists(session_id):
            restored = self._restore_acp_session(
                session_id=session_id,
                raw_cwd=raw_cwd,
                incoming_mcp=incoming_mcp,
            )
            if restored is None:
                await self._send_json(
                    make_error(
                        req_id,
                        JSONRPC_INVALID_PARAMS,
                        "Persisted session directory no longer exists",
                    )
                )
            return restored
        if not raw_cwd:
            await self._send_json(
                make_error(
                    req_id,
                    JSONRPC_INVALID_PARAMS,
                    "session/load requires existing 'cwd' when session is not stored on disk",
                )
            )
            return None
        scratch = is_scratch_root(raw_cwd)
        return self._create_acp_session(
            session_id=session_id,
            cwd=str(create_folder(session_id) if scratch else Path(raw_cwd).resolve()),
            mcp_servers=incoming_mcp,
        )

    async def _handle_session_load(
        self,
        req_id: int | str | None,
        params: dict[str, Any],
    ) -> None:
        raw_id = str(params.get("sessionId", "")).strip()
        try:
            session_id = validate_session_id(raw_id)
        except ValueError:
            await self._send_json(
                make_error(
                    req_id,
                    JSONRPC_INVALID_PARAMS,
                    f"Invalid 'sessionId' for session/load: {raw_id!r}",
                )
            )
            return

        raw_cwd = str(params.get("cwd", "")).strip()
        if raw_cwd and not Path(raw_cwd).is_dir():
            await self._send_json(
                make_error(
                    req_id,
                    JSONRPC_INVALID_PARAMS,
                    f"Session 'cwd' must be an existing directory: {raw_cwd!r}",
                )
            )
            return

        incoming_mcp = translate_acp_mcp_servers(params.get("mcpServers"))
        session = await self._resolve_session_for_load(req_id, session_id, raw_cwd, incoming_mcp)
        if session is None:
            return
        if not self._is_guest():  # opening a chat as a guest stops nobody's sandbox
            await self._sandbox_pool.close_other_workspaces(
                session.work_dir, keep=self._session_folders(session.cwd)
            )

        assert session.dev_session is not None  # noqa: S101
        live = session.active_run_task is not None and not session.active_run_task.done()
        resume = requested_resume(params)
        if resume is not None and self._hub.can_resume(session_id, *resume):
            # A connection that came back: only what it missed, in order.
            position = await self._follow(session_id, after=resume[1])
        else:
            resume = None
            for payload in build_replay_updates(session.dev_session, live_turn=live):
                await self._send_direct(make_notification("session/update", payload))
            # The stored turns end where the running one starts: its events follow.
            position = await self._follow(session_id, from_turn_start=live)
        stream = self._stream_meta(position, resumed=resume is not None)
        stream["turnRunning"] = live
        await self._send_json(
            make_response(req_id, with_stream(self._session_modes_and_config(session), stream))
        )
        await self._send_available_commands(session_id)

    async def _handle_session_list(
        self,
        req_id: int | str | None,
        params: dict[str, Any],
    ) -> None:
        raw_cursor = params.get("cursor")
        offset = 0
        if raw_cursor is not None:
            try:
                offset = int(str(raw_cursor))
                if offset < 0:
                    raise ValueError
            except ValueError:
                await self._send_json(
                    make_error(req_id, JSONRPC_INVALID_PARAMS, f"Invalid cursor: {raw_cursor!r}")
                )
                return

        raw_cwd = str(params.get("cwd", "") or "").strip()
        cwd_filter = Path(raw_cwd).resolve() if raw_cwd else None
        if cwd_filter is not None and is_scratch_root(cwd_filter):
            summaries = [
                item
                for item in self._session_store.list_sessions()
                if is_conversation_folder(item.repo_path)
            ]
        else:
            summaries = self._session_store.list_sessions(repo_path=cwd_filter)
        if self._is_guest():
            # An invited person sees the chats of the open projects only.
            summaries = [item for item in summaries if self._guest_may_open(str(item.repo_path))]
        page = summaries[offset : offset + _LIST_PAGE_SIZE]
        result: dict[str, Any] = {"sessions": [_map_session_summary(item) for item in page]}
        if offset + _LIST_PAGE_SIZE < len(summaries):
            result["nextCursor"] = str(offset + _LIST_PAGE_SIZE)
        await self._send_json(make_response(req_id, result))

    def _set_session_provider(self, session: ACPSession, value: str) -> str | None:
        if value not in self._config.providers:
            return f"Unknown provider: {value!r}"
        session.provider = value
        prov_default = self._config.providers[value].default_model
        if prov_default:
            session.model = prov_default
        return None

    def _set_session_access(self, session: ACPSession, value: str) -> str | None:
        try:
            level = normalize_level(value)
        except ValueError as exc:
            return str(exc)
        _apply_access_level(session, level)
        return None

    def _set_session_effort(self, session: ACPSession, value: str) -> str | None:
        if value not in EFFORT_LEVELS:
            return f"Unsupported effort: {value!r}"
        session.reasoning_effort = "" if value == "default" else value
        return None

    def _set_session_mode_value(self, session: ACPSession, value: str) -> str | None:
        if value not in ACP_MODE_IDS and value not in LEGACY_MODE_IDS:
            return f"Unsupported mode: {value!r}"
        _apply_mode_selection(session, value)
        return None

    def _set_session_approval(self, session: ACPSession, value: str) -> str | None:
        if value not in _VALID_APPROVAL_MODES:
            return f"Unsupported approval_mode: {value!r}"
        if value == "auto" and session.role == SUPERVISOR_ROLE:
            # Merging a thread always asks (see _apply_access_level).
            return "The Super-Agent always asks before it merges: approval_mode 'auto' is refused"
        if value == "auto":
            _apply_access_level(session, "full")
        elif value == "prompt" and session.permission_level == "full":
            _apply_access_level(session, DEFAULT_PERMISSION_LEVEL)
        session.approval_mode = value
        session.mode_id = _derive_mode_id(session.approval_mode, session.execution_mode)
        return None

    def _set_session_execution(self, session: ACPSession, value: str) -> str | None:
        if value not in _VALID_EXECUTION_MODES:
            return f"Unsupported execution_mode: {value!r}"
        session.execution_mode = value
        session.mode_id = _derive_mode_id(session.approval_mode, session.execution_mode)
        return None

    def _apply_config_change(self, session: ACPSession, config_id: str, value: str) -> str | None:
        if not value:
            return f"Configuration value for '{config_id}' must not be empty"
        if config_id == "model":
            session.model = value
            providers = model_providers(self._config).get(value, [])
            current = session.provider or self._default_session_provider()
            if providers and current not in providers:
                session.provider = providers[0]
            return None
        handlers: dict[str, Callable[[ACPSession, str], str | None]] = {
            "mode": self._set_session_mode_value,
            "access": self._set_session_access,
            "effort": self._set_session_effort,
            "provider": self._set_session_provider,
            "approval_mode": self._set_session_approval,
            "execution_mode": self._set_session_execution,
        }
        handler = handlers.get(config_id)
        if handler is None:
            return f"Unknown configId: {config_id!r}"
        return handler(session, value)

    async def _handle_session_set_config_option(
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
        config_id = str(params.get("configId", "")).strip()
        value = str(params.get("value", "")).strip()
        prev_mode = session.mode_id
        error_msg = self._apply_config_change(session, config_id, value)
        if error_msg is not None:
            await self._send_json(make_error(req_id, JSONRPC_INVALID_PARAMS, error_msg))
            return

        self._persist_acp_session(session)
        if config_id in ("model", "provider"):
            self._remember_model(session)
        state = self._session_modes_and_config(session)
        config_options = state["configOptions"]
        await self._send_json(make_response(req_id, {"configOptions": config_options}))
        await self._send_json(
            make_notification(
                "session/update", build_config_option_update(session_id, config_options)
            )
        )
        if session.mode_id != prev_mode:
            await self._send_json(
                make_notification(
                    "session/update", build_current_mode_update(session_id, session.mode_id)
                )
            )

    async def _handle_session_set_mode(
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
        mode_id = str(params.get("modeId", "")).strip()
        if mode_id not in ACP_MODE_IDS and mode_id not in LEGACY_MODE_IDS:
            await self._send_json(
                make_error(req_id, JSONRPC_INVALID_PARAMS, f"Unsupported modeId: {mode_id!r}")
            )
            return

        _apply_mode_selection(session, mode_id)
        self._persist_acp_session(session)
        config_options = self._session_modes_and_config(session)["configOptions"]
        await self._send_json(make_response(req_id, {}))
        await self._send_json(
            make_notification(
                "session/update", build_current_mode_update(session_id, session.mode_id)
            )
        )
        await self._send_json(
            make_notification(
                "session/update", build_config_option_update(session_id, config_options)
            )
        )

    async def _handle_session_cancel(self, params: dict[str, Any]) -> None:
        session_id = str(params.get("sessionId", "")).strip()
        session = self._sessions.get(session_id)
        if session is None:
            return
        if session.cancellation_token is not None:
            session.cancellation_token.cancel(STOPPED_BY_USER)
        # Any connection can stop the turn, so the question may be another one's.
        for fut in list(session.pending_answers):
            if not fut.done():
                fut.set_result({"outcome": {"outcome": "cancelled"}})
