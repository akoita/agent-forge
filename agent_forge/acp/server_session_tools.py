"""ACP server handlers for session plans, admin, sandbox network and checkpoints."""

from __future__ import annotations

import asyncio
import inspect
from typing import TYPE_CHECKING, Any

from agent_forge.acp.protocol import (
    JSONRPC_INVALID_PARAMS,
    JSONRPC_INVALID_REQUEST,
    make_error,
    make_response,
)
from agent_forge.acp.scratch import ConversationFolderError, is_conversation_folder
from agent_forge.acp.server_state import (
    ACPSession,
    _ServerState,
)
from agent_forge.acp.session_admin import (
    SessionAdminError,
    clean_title,
    fork_session,
    session_receipts,
)
from agent_forge.acp.session_worktrees import (
    WORKTREE_KEY,
    SessionWorktree,
    merge_session_worktree,
)
from agent_forge.agent.session import validate_session_id
from agent_forge.agent.session_plan import (
    PlanError,
    add_comment,
    apply_user_edit,
    load_plan,
    remove_comment,
    save_plan,
)
from agent_forge.agent.session_title import rename
from agent_forge.held_files import describe, find_held
from agent_forge.observability import get_logger
from agent_forge.protected_files import answer

if TYPE_CHECKING:
    from collections.abc import Callable


logger = get_logger("acp")


class SessionToolsMixin(_ServerState):
    """ACP server handlers for session plans, admin, sandbox network and checkpoints."""

    def _stored_session(self, raw_id: Any) -> Any:
        """The loaded or stored ``DevSession`` for *raw_id*, or ``None``."""
        try:
            session_id = validate_session_id(str(raw_id or ""))
        except ValueError:
            return None
        live = self._sessions.get(session_id)
        if live is not None:
            return live.dev_session
        if self._session_store.exists(session_id):
            return self._session_store.load(session_id)
        return None

    async def _handle_plan_get(self, req_id: int | str | None, params: dict[str, Any]) -> None:
        """Answer ``_agentforge/plan/get`` with the session's plan document."""
        session = self._session_from(params)
        if session is None or session.dev_session is None:
            await self._send_json(make_error(req_id, JSONRPC_INVALID_PARAMS, "Unknown sessionId"))
            return
        plan = load_plan(session.dev_session)
        await self._send_json(
            make_response(req_id, {"sessionId": session.session_id, "plan": plan})
        )

    async def _change_plan(
        self,
        req_id: int | str | None,
        params: dict[str, Any],
        change: Callable[[dict[str, Any]], Any],
    ) -> None:
        """Apply a user change to the plan, save it, and send it back (#346)."""
        session = self._session_from(params)
        if session is None or session.dev_session is None:
            await self._send_json(make_error(req_id, JSONRPC_INVALID_PARAMS, "Unknown sessionId"))
            return
        plan = load_plan(session.dev_session)
        try:
            change(plan)
        except PlanError as exc:
            await self._send_json(make_error(req_id, JSONRPC_INVALID_PARAMS, str(exc)))
            return
        save_plan(session.dev_session, plan)
        self.persist_session(session)
        await self.send_plan(session, plan)
        await self._send_json(
            make_response(req_id, {"sessionId": session.session_id, "plan": plan})
        )

    async def _handle_plan_edit(self, req_id: int | str | None, params: dict[str, Any]) -> None:
        """Answer ``_agentforge/plan/edit``: the user's steps, in order."""
        await self._change_plan(
            req_id, params, lambda plan: apply_user_edit(plan, params.get("steps"))
        )

    async def _handle_plan_comment(self, req_id: int | str | None, params: dict[str, Any]) -> None:
        """Answer ``_agentforge/plan/comment``: add a comment, or remove an unread one."""
        step_id = str(params.get("stepId") or "")
        remove_id = params.get("removeCommentId")

        def _change(plan: dict[str, Any]) -> None:
            if remove_id:
                remove_comment(plan, step_id, str(remove_id))
            else:
                add_comment(plan, step_id, str(params.get("text") or ""))

        await self._change_plan(req_id, params, _change)

    async def _handle_session_rename(
        self,
        req_id: int | str | None,
        params: dict[str, Any],
    ) -> None:
        """Answer ``_agentforge/session/rename``."""
        dev = self._stored_session(params.get("sessionId"))
        if dev is None:
            await self._send_json(make_error(req_id, JSONRPC_INVALID_PARAMS, "Unknown sessionId"))
            return
        try:
            rename(dev, clean_title(params.get("title")))
        except SessionAdminError as exc:
            await self._send_json(make_error(req_id, JSONRPC_INVALID_PARAMS, str(exc)))
            return
        live = self._sessions.get(dev.id)
        if live is not None:
            self._persist_acp_session(live)
        else:
            self._session_store.save(dev)
        await self._send_json(make_response(req_id, {"sessionId": dev.id, "title": dev.title}))

    async def _handle_held_files(
        self,
        req_id: int | str | None,
        params: dict[str, Any],
    ) -> None:
        """Answer ``_agentforge/held_files``: show, keep or remove new files held for a session.

        Only the owner may ask: the files can run programs on the owner's machine.
        """
        session = self._session_from(params)
        action = params.get("action")
        if session is None or action not in ("show", "keep", "remove"):
            message = "Unknown sessionId or action"
            await self._send_json(make_error(req_id, JSONRPC_INVALID_PARAMS, message))
            return
        try:
            held = find_held(str(params.get("id") or ""), session.work_dir)
            if action == "show":
                shown = await asyncio.to_thread(describe, held)
                await self._send_json(make_response(req_id, {"id": held.id, **shown}))
                return
            kept = await asyncio.to_thread(answer, held, keep=action == "keep")
        except OSError as exc:
            await self._send_json(make_error(req_id, JSONRPC_INVALID_PARAMS, str(exc)))
            return
        await self._send_json(make_response(req_id, {"id": held.id, "paths": kept}))

    async def _handle_session_fork(
        self,
        req_id: int | str | None,
        params: dict[str, Any],
    ) -> None:
        """Answer ``_agentforge/session/fork``: a new session from one turn of another."""
        session = self._session_from(params)
        if session is None or session.dev_session is None:
            await self._send_json(make_error(req_id, JSONRPC_INVALID_PARAMS, "Unknown sessionId"))
            return
        if session.active_run_task is not None and not session.active_run_task.done():
            await self._send_json(
                make_error(req_id, JSONRPC_INVALID_REQUEST, "Stop the turn before forking")
            )
            return
        try:
            turn = int(params.get("turn", 0))
        except (TypeError, ValueError):
            turn = 0
        own_folder = session.cwd if is_conversation_folder(session.cwd) else None
        try:
            result = await fork_session(
                session.dev_session,
                turn=turn,
                with_code=params.get("code", True) is not False,
                work_dir=session.work_dir,
                staged=session.staged,
                checkpoints=self._checkpoints,
                in_worktree=session.worktree is not None,
                own_folder=own_folder,
            )
        except (SessionAdminError, ConversationFolderError) as exc:
            await self._send_json(make_error(req_id, JSONRPC_INVALID_PARAMS, str(exc)))
            return
        self._session_store.save(result.session)
        await self._send_json(make_response(req_id, result.to_json()))

    def _session_folders(self, cwd: str) -> set[str]:
        """Folders that loaded sessions of *cwd* work in, so their sandboxes stay warm."""
        scratch = is_conversation_folder(cwd)
        return {
            s.work_dir
            for s in self._sessions.values()
            if s.cwd == cwd or (scratch and is_conversation_folder(s.cwd))
        }

    async def _handle_session_merge(
        self,
        req_id: int | str | None,
        params: dict[str, Any],
    ) -> None:
        """Answer ``_agentforge/session/merge``: bring a worktree session's work home."""
        session = self._session_from(params)
        if session is None or session.dev_session is None:
            await self._send_json(make_error(req_id, JSONRPC_INVALID_PARAMS, "Unknown sessionId"))
            return
        if session.active_run_task is not None and not session.active_run_task.done():
            await self._send_json(
                make_error(req_id, JSONRPC_INVALID_REQUEST, "Stop the turn before merging")
            )
            return
        tree = SessionWorktree.from_meta(session.dev_session.metadata.get(WORKTREE_KEY))
        if tree is None:
            await self._send_json(
                make_error(req_id, JSONRPC_INVALID_REQUEST, "This session has no worktree")
            )
            return
        if session.staged:
            await self._send_json(
                make_error(
                    req_id,
                    JSONRPC_INVALID_REQUEST,
                    "Accept or discard the staged changes before merging",
                )
            )
            return
        result = await merge_session_worktree(session.cwd, tree, session.dev_session.title)
        if result["status"] in ("merged", "no_changes"):
            # The worktree is gone: the session carries on in the user's folder.
            session.dev_session.metadata.pop(WORKTREE_KEY, None)
            session.dev_session.metadata["merged_into"] = result["targetBranch"]
            self._persist_acp_session(session)
            await self._sandbox_pool.close_session(session.session_id, reason="worktree merged")
            session.context_engine = None
        await self._send_json(make_response(req_id, {**result, "branch": tree.branch}))

    async def _handle_session_receipts(
        self,
        req_id: int | str | None,
        params: dict[str, Any],
    ) -> None:
        """Answer ``_agentforge/session/receipts``: each kept turn's prompt and receipt."""
        dev = self._stored_session(params.get("sessionId"))
        if dev is None:
            await self._send_json(make_error(req_id, JSONRPC_INVALID_PARAMS, "Unknown sessionId"))
            return
        result = {"sessionId": dev.id, "turns": session_receipts(dev)}
        await self._send_json(make_response(req_id, result))

    def _session_from(self, params: dict[str, Any]) -> ACPSession | None:
        return self._sessions.get(str(params.get("sessionId", "")).strip())

    def _session_sandbox(self, session: ACPSession) -> Any:
        warm = self._sandbox_pool.get(session.session_id)
        return warm.sandbox if warm is not None else None

    def _network_status(self, session: ACPSession) -> dict[str, Any] | None:
        sandbox = self._session_sandbox(session)
        status_fn = getattr(sandbox, "network_status", None)
        if not callable(status_fn):
            return None
        status = status_fn()
        if inspect.iscoroutine(status):  # a test double; real sandboxes answer synchronously
            status.close()
            return None
        return dict(status) if isinstance(status, dict) else None

    async def _handle_network(self, req_id: int | str | None, params: dict[str, Any]) -> None:
        """Answer ``_agentforge/network``: report the session's network, or turn it off.

        Clients may only close the network here. Opening it goes through the
        agent's request and the user's approval, so the decision is recorded.
        """
        session = self._session_from(params)
        if session is None:
            await self._send_json(make_error(req_id, JSONRPC_INVALID_PARAMS, "Unknown sessionId"))
            return
        mode = str(params.get("mode", "")).strip().lower()
        if mode and mode != "off":
            await self._send_json(
                make_error(req_id, JSONRPC_INVALID_PARAMS, "Clients can only set mode 'off'")
            )
            return
        sandbox = self._session_sandbox(session)
        if mode == "off" and getattr(sandbox, "network_mode", "off") != "off":
            try:
                await sandbox.set_network_mode("off")
            except (ValueError, NotImplementedError, RuntimeError) as exc:
                await self._send_json(make_error(req_id, JSONRPC_INVALID_PARAMS, str(exc)))
                return
        status = self._network_status(session) or {
            "mode": "off",
            "hosts": [],
            "requests": 0,
            "blocked": [],
        }
        await self._send_json(make_response(req_id, status))

    async def _handle_list_checkpoints(
        self, req_id: int | str | None, params: dict[str, Any]
    ) -> None:
        await self._checkpoints.handle_list(req_id, self._session_from(params))

    async def _handle_rewind(self, req_id: int | str | None, params: dict[str, Any]) -> None:
        await self._checkpoints.handle_rewind(
            req_id, params, self._session_from(params), self._persist_acp_session
        )

    async def _handle_diff(self, req_id: int | str | None, params: dict[str, Any]) -> None:
        await self._checkpoints.handle_diff(req_id, self._session_from(params))

    async def _handle_accept_hunks(self, req_id: int | str | None, params: dict[str, Any]) -> None:
        await self._checkpoints.handle_review(
            req_id, params, self._session_from(params), accept=True
        )

    async def _handle_reject_hunks(self, req_id: int | str | None, params: dict[str, Any]) -> None:
        await self._checkpoints.handle_review(
            req_id, params, self._session_from(params), accept=False
        )

    async def _handle_staged(self, req_id: int | str | None, params: dict[str, Any]) -> None:
        await self._checkpoints.handle_staged(
            req_id, params, self._session_from(params), self._persist_acp_session
        )

    async def _handle_attribution(self, req_id: int | str | None, params: dict[str, Any]) -> None:
        await self._checkpoints.handle_attribution(req_id, params, self._session_from(params))

    async def _handle_clear_attribution(
        self, req_id: int | str | None, params: dict[str, Any]
    ) -> None:
        await self._checkpoints.handle_clear_attribution(req_id, self._session_from(params))
