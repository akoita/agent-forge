"""Checkpoints and rewind for ACP sessions (ADR-034, #339).

The server calls :class:`SessionCheckpoints` before each prompt and after each
tool call. Studio lists checkpoints when it needs them and rewinds through two
extension methods, so editors that do not know them see no extra traffic.
"""

from __future__ import annotations

import asyncio
from collections.abc import Awaitable, Callable
from typing import TYPE_CHECKING, Any

from agent_forge.acp.checkpoints import (
    READ_ONLY_TOOLS,
    Checkpoint,
    CheckpointError,
    CheckpointStore,
    git_available,
)
from agent_forge.acp.protocol import (
    JSONRPC_INVALID_PARAMS,
    JSONRPC_INVALID_REQUEST,
    make_error,
    make_response,
)
from agent_forge.observability import get_logger

if TYPE_CHECKING:
    from agent_forge.acp.server import ACPSession

logger = get_logger("acp.checkpoints")

LIST_METHOD = "_agentforge/checkpoints/list"
REWIND_METHOD = "_agentforge/rewind"

REWIND_SCOPES = ("code", "conversation", "both")

SendJson = Callable[[dict[str, Any]], Awaitable[None]]


class SessionCheckpoints:
    """Takes checkpoints for sessions and answers the checkpoint methods."""

    def __init__(self, send_json: SendJson, *, enabled: bool | None = None) -> None:
        self._send = send_json
        self._enabled = git_available() if enabled is None else enabled
        self._stores: dict[str, CheckpointStore] = {}

    def store_for(self, cwd: str) -> CheckpointStore | None:
        """The store for a session folder, or ``None`` when git is missing."""
        if not self._enabled or not cwd:
            return None
        store = self._stores.get(cwd)
        if store is None:
            store = CheckpointStore(cwd)
            self._stores[cwd] = store
        return store

    async def _take(
        self,
        session: ACPSession,
        *,
        turn: int,
        kind: str,
        tool_call_id: str = "",
        label: str = "",
        only_if_changed: bool = False,
    ) -> Checkpoint | None:
        store = self.store_for(session.cwd)
        if store is None:
            return None
        try:
            checkpoint = await asyncio.to_thread(
                store.snapshot,
                session.session_id,
                turn=turn,
                kind=kind,
                tool_call_id=tool_call_id,
                label=label,
                only_if_changed=only_if_changed,
            )
        except CheckpointError as exc:
            logger.warning("checkpoint_failed", session_id=session.session_id, error=str(exc))
            return None
        return checkpoint

    async def before_turn(self, session: ACPSession, turn: int, prompt: str) -> None:
        """Checkpoint the folder before turn *turn* starts."""
        await self._take(session, turn=turn, kind="turn", label=prompt)

    async def after_tool(
        self, session: ACPSession, turn: int, tool_name: str, call_id: str
    ) -> None:
        """Checkpoint after a tool call, when it may have changed files."""
        if tool_name in READ_ONLY_TOOLS:
            return
        await self._take(
            session,
            turn=turn,
            kind="edit",
            tool_call_id=call_id,
            label=tool_name,
            only_if_changed=True,
        )

    async def handle_list(self, req_id: int | str | None, session: ACPSession | None) -> None:
        """Answer ``_agentforge/checkpoints/list``."""
        if session is None:
            await self._send(make_error(req_id, JSONRPC_INVALID_PARAMS, "Unknown sessionId"))
            return
        store = self.store_for(session.cwd)
        items = await asyncio.to_thread(store.list_checkpoints, session.session_id) if store else []
        await self._send(
            make_response(
                req_id,
                {"enabled": store is not None, "checkpoints": [cp.to_json() for cp in items]},
            )
        )

    async def handle_rewind(
        self,
        req_id: int | str | None,
        params: dict[str, Any],
        session: ACPSession | None,
        persist: Callable[[ACPSession], None],
    ) -> None:
        """Answer ``_agentforge/rewind``: restore code, cut the conversation, or both."""
        if session is None:
            await self._send(make_error(req_id, JSONRPC_INVALID_PARAMS, "Unknown sessionId"))
            return
        if session.active_run_task is not None and not session.active_run_task.done():
            await self._send(
                make_error(req_id, JSONRPC_INVALID_REQUEST, "Stop the turn before rewinding")
            )
            return
        scope = str(params.get("scope", "both"))
        checkpoint_id = str(params.get("checkpointId", "")).strip()
        store = self.store_for(session.cwd)
        if scope not in REWIND_SCOPES or not checkpoint_id or store is None:
            await self._send(
                make_error(req_id, JSONRPC_INVALID_PARAMS, "Need a checkpointId and a scope")
            )
            return
        checkpoint = await asyncio.to_thread(store.get, checkpoint_id)
        if checkpoint is None or checkpoint.session_id != session.session_id:
            await self._send(make_error(req_id, JSONRPC_INVALID_PARAMS, "Unknown checkpoint"))
            return

        result: dict[str, Any] = {"scope": scope, "checkpointId": checkpoint_id}
        if scope in ("code", "both"):
            try:
                restore = await asyncio.to_thread(store.restore, checkpoint_id)
            except CheckpointError as exc:
                await self._send(make_error(req_id, JSONRPC_INVALID_REQUEST, str(exc)))
                return
            result.update(
                restored=restore.restored,
                deleted=restore.deleted,
                undoCheckpointId=restore.undo.id if restore.undo else None,
            )
        if scope in ("conversation", "both"):
            dev = session.dev_session
            assert dev is not None  # noqa: S101
            # A turn checkpoint is taken before its turn: keep the turns before it.
            cut = dev.rewind_to(checkpoint.turn - 1)
            persist(session)
            result.update(
                turnsKept=len(dev.turns),
                prompt=cut[0].prompt if cut else "",
            )
        await self._send(make_response(req_id, result))
