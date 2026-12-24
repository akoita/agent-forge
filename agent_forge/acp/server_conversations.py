"""ACP server handlers that archive, delete and move saved conversations (ADR-061)."""

from __future__ import annotations

import asyncio
from datetime import UTC, datetime
from pathlib import Path
from typing import TYPE_CHECKING, Any

from agent_forge.acp.conversation_storage import (
    delete_conversation,
    remove_folder,
    thread_roots,
)
from agent_forge.acp.protocol import (
    JSONRPC_INTERNAL_ERROR,
    JSONRPC_INVALID_PARAMS,
    JSONRPC_INVALID_REQUEST,
    make_error,
    make_response,
)
from agent_forge.acp.scratch import (
    ConversationFolderError,
    copy_into_project,
    is_conversation_folder,
    is_scratch_root,
    owns_folder,
)
from agent_forge.acp.server_state import _ServerState
from agent_forge.acp.session_worktrees import WORKTREE_KEY
from agent_forge.acp.staging import STAGED_DIR_KEY
from agent_forge.observability import get_logger

if TYPE_CHECKING:
    from agent_forge.agent.session import DevSession

logger = get_logger("acp")

ARCHIVE_METHOD = "_agentforge/session/archive"
DELETE_METHOD = "_agentforge/session/delete"
MOVE_METHOD = "_agentforge/session/move"

_WORKING_THREADS = ("queued", "running", "checking")


class ConversationsMixin(_ServerState):
    """ACP server handlers that archive, delete and move saved conversations."""

    async def _handle_session_archive(
        self, req_id: int | str | None, params: dict[str, Any]
    ) -> None:
        """Answer ``_agentforge/session/archive``: put a session away, or bring it back."""
        dev = self._stored_session(params.get("sessionId"))
        if dev is None:
            await self._send_json(make_error(req_id, JSONRPC_INVALID_PARAMS, "Unknown sessionId"))
            return
        archived = params.get("archived", True) is not False
        if archived:
            dev.metadata["archived"] = True
        else:
            dev.metadata.pop("archived", None)
        self._session_store.save(dev)
        await self._send_json(make_response(req_id, {"sessionId": dev.id, "archived": archived}))

    async def _handle_session_delete(
        self, req_id: int | str | None, params: dict[str, Any]
    ) -> None:
        """Answer ``_agentforge/session/delete``: remove a session for good."""
        dev = self._stored_session(params.get("sessionId"))
        if dev is None:
            await self._send_json(make_error(req_id, JSONRPC_INVALID_PARAMS, "Unknown sessionId"))
            return
        busy = await self._why_busy(dev)
        if not busy and dev.metadata.get(WORKTREE_KEY):
            busy = "This session has its own worktree. Merge it before deleting the session."
        if busy:
            await self._send_json(make_error(req_id, JSONRPC_INVALID_REQUEST, busy))
            return
        await self._let_go(dev)
        try:
            await asyncio.to_thread(delete_conversation, self._session_store, dev)
        except OSError as exc:
            await self._send_json(make_error(req_id, JSONRPC_INTERNAL_ERROR, str(exc)))
            return
        await self._send_json(make_response(req_id, {"sessionId": dev.id}))

    async def _handle_session_move(self, req_id: int | str | None, params: dict[str, Any]) -> None:
        """Answer ``_agentforge/session/move``: carry on a conversation in a project."""
        dev = self._stored_session(params.get("sessionId"))
        if dev is None:
            await self._send_json(make_error(req_id, JSONRPC_INVALID_PARAMS, "Unknown sessionId"))
            return
        if not is_conversation_folder(dev.repo_path):
            await self._send_json(
                make_error(req_id, JSONRPC_INVALID_REQUEST, "This session is already in a project")
            )
            return
        raw = str(params.get("path") or "").strip()
        target = Path(raw).expanduser()
        if not raw or not target.is_absolute() or not target.is_dir():
            await self._send_json(
                make_error(req_id, JSONRPC_INVALID_PARAMS, f"Not an existing folder: {raw!r}")
            )
            return
        target = target.resolve()
        refusal = await self._why_not_move(dev, target)
        if refusal:
            await self._send_json(make_error(req_id, JSONRPC_INVALID_REQUEST, refusal))
            return
        await self._let_go(dev)
        source = dev.repo_path
        try:
            # The folder every conversation shared before stays: its files are not this one's.
            own = owns_folder(source) and Path(source).is_dir()
            files = await asyncio.to_thread(copy_into_project, source, target) if own else []
        except ConversationFolderError as exc:
            await self._send_json(make_error(req_id, JSONRPC_INVALID_REQUEST, str(exc)))
            return
        dev.repo_path = str(target)
        # The summary of the old folder does not describe the project.
        dev.context_state = {}
        dev.updated_at = datetime.now(UTC)
        self._session_store.save(dev)
        try:
            await asyncio.to_thread(remove_folder, self._session_store, source)
        except OSError as exc:
            # The conversation has moved; only the old copy of its files is left.
            logger.warning("conversation_folder_left_behind", path=source, error=str(exc))
        await self._send_json(
            make_response(req_id, {"sessionId": dev.id, "cwd": str(target), "files": files})
        )

    async def _why_not_move(self, dev: DevSession, target: Path) -> str:
        if is_scratch_root(target) or is_conversation_folder(target) or target == target.parent:
            return "Pick a project folder"
        if dev.metadata.get(STAGED_DIR_KEY):
            return "Accept or discard the staged changes before moving"
        return await self._why_busy(dev, moving=True)

    async def _why_busy(self, dev: DevSession, *, moving: bool = False) -> str:
        """Why *dev* cannot be moved or deleted now, or ``""``."""
        live = self._sessions.get(dev.id)
        running = live is not None and live.active_run_task is not None
        if live is not None and live.active_run_task is not None and live.active_run_task.done():
            running = False
        lease = self._sandbox_pool.get(dev.id)
        if running or (lease is not None and lease.in_use):
            return "Stop the turn first"
        if not owns_folder(dev.repo_path):
            return ""
        for root in await asyncio.to_thread(thread_roots, dev.repo_path):
            threads = await asyncio.to_thread(self.thread_service.list_threads, root)
            if any(item["live"] or item["status"] in _WORKING_THREADS for item in threads):
                return "Super-Agent threads are working here. Stop them first"
            if moving and any(item["status"] in ("ready", "conflict") for item in threads):
                return "Super-Agent threads have finished work here. Apply or dismiss it first"
        return ""

    async def _let_go(self, dev: DevSession) -> None:
        """Forget the live side of *dev*: its sandbox, its state and its undo store."""
        await self._sandbox_pool.close_session(dev.id, reason="conversation closed")
        live = self._sessions.pop(dev.id, None)
        self._checkpoints.forget(live.work_dir if live is not None else dev.repo_path)


__all__ = ["ARCHIVE_METHOD", "DELETE_METHOD", "MOVE_METHOD", "ConversationsMixin"]
