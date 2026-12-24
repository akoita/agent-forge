"""How the ACP server shares live sessions between connections (RFC-018, #873).

The ordering and the log are in :mod:`agent_forge.orchestration.session_hub`.
This module only says which ACP messages are session events, where the
sequence number goes on the wire, and what a connection does when it closes.
"""

from __future__ import annotations

import asyncio
import contextlib
import json
from typing import TYPE_CHECKING, Any

from agent_forge.acp.protocol import USAGE_NOTIFICATION, make_notification
from agent_forge.acp.server_state import ACPSession, _ServerState

if TYPE_CHECKING:
    from agent_forge.orchestration.session_hub import Position, SessionHub

TURN_NOTIFICATION = "_agentforge/session/turn"
"""Tells the other connections of a session that a turn started or ended."""

BUSY_ERROR = "busy"
"""Error code of a prompt refused because the session already runs a turn."""

#: Notifications every connection of a session gets, numbered by the hub.
_SESSION_EVENTS = frozenset({"session/update", USAGE_NOTIFICATION, TURN_NOTIFICATION})


def stamp_seq(message: dict[str, Any], seq: int) -> dict[str, Any]:
    """Return *message* with *seq* under ``params._meta.agentForge.seq``."""
    params = dict(message.get("params") or {})
    meta = dict(params.get("_meta") or {})
    meta["agentForge"] = {**(meta.get("agentForge") or {}), "seq": seq}
    params["_meta"] = meta
    return {**message, "params": params}


def requested_resume(params: dict[str, Any]) -> tuple[str, int] | None:
    """Read ``_meta.agentForge.resume`` of ``session/load``: an epoch and a number."""
    meta = params.get("_meta")
    forge = meta.get("agentForge") if isinstance(meta, dict) else None
    resume = forge.get("resume") if isinstance(forge, dict) else None
    if not isinstance(resume, dict):
        return None
    epoch, after = resume.get("epoch"), resume.get("afterSeq")
    if not isinstance(epoch, str) or isinstance(after, bool) or not isinstance(after, int):
        return None
    return epoch, after


def running_turns(hub: SessionHub) -> int:
    """Count the hub's sessions with a turn in progress, each once."""
    tasks = [getattr(state, "active_run_task", None) for state in hub.states.values()]
    return sum(task is not None and not task.done() for task in tasks)


def with_stream(result: dict[str, Any], stream: dict[str, Any]) -> dict[str, Any]:
    """Return a session result with *stream* under ``_meta.agentForge.stream``."""
    meta = dict(result.get("_meta") or {})
    meta["agentForge"] = {**(meta.get("agentForge") or {}), "stream": stream}
    return {**result, "_meta": meta}


class SharedSessionsMixin(_ServerState):
    """Send session events through the hub and follow sessions per connection."""

    _hub: SessionHub
    _connection_id: str
    #: False once the bridge's hub is shared: other connections have sessions in it too.
    _owns_hub: bool

    def share_session_hub(self, hub: SessionHub) -> None:
        """Use the bridge's hub, so every connection sees the same live sessions."""
        self._hub = hub
        self._sessions = hub.states
        self._owns_hub = False

    async def _send_direct(self, message: dict[str, Any]) -> None:
        """Send *message* to this connection only."""
        writer = self._writer
        if writer is None:
            return
        encoded = (json.dumps(message, ensure_ascii=False) + "\n").encode("utf-8")
        async with self._write_lock:
            writer.write(encoded)
            await writer.drain()

    async def _send_json(self, message: dict[str, Any], *, exclude_self: bool = False) -> None:
        """Send *message*: a session event to all its followers, anything else here."""
        session_id = self._event_session(message)
        if session_id is None:
            if not exclude_self:
                await self._send_direct(message)
            return
        await self._hub.publish(
            session_id,
            lambda seq: stamp_seq(message, seq),
            exclude=self._connection_id if exclude_self else "",
        )

    def _event_session(self, message: dict[str, Any]) -> str | None:
        """Return the followed session *message* is an event of, if any."""
        if "id" in message or message.get("method") not in _SESSION_EVENTS:
            return None
        params = message.get("params")
        session_id = params.get("sessionId") if isinstance(params, dict) else None
        if not isinstance(session_id, str) or self._hub.followers(session_id) == 0:
            return None
        return session_id

    async def _follow(
        self, session_id: str, *, after: int | None = None, from_turn_start: bool = False
    ) -> Position:
        """Follow *session_id* on this connection, after catching up as asked."""
        self._hub.detach(session_id, self._connection_id)
        return await self._hub.attach(
            session_id,
            self._connection_id,
            self._send_direct,
            after=after,
            from_turn_start=from_turn_start,
        )

    def _stream_meta(self, position: Position, *, resumed: bool = False) -> dict[str, Any]:
        """What ``session/new`` and ``session/load`` say about the event stream."""
        return {"epoch": position.epoch, "seq": position.seq, "resumed": resumed}

    async def _announce_turn_start(self, session: ACPSession, prompt_text: str) -> None:
        """Show the other connections the prompt and that a turn runs."""
        self._hub.mark_turn_start(session.session_id)
        prompt: dict[str, Any] = {
            "sessionUpdate": "user_message_chunk",
            "content": {"type": "text", "text": prompt_text},
        }
        if session.acting_role != session.role:
            prompt["_meta"] = {"agentForge": {"role": session.acting_role}}
        await self._send_json(
            make_notification(
                "session/update", {"sessionId": session.session_id, "update": prompt}
            ),
            exclude_self=True,
        )
        await self._announce_turn(session.session_id, {"state": "started"})

    async def _announce_turn(self, session_id: str, fields: dict[str, Any]) -> None:
        """Tell the other connections that a turn started or how it ended."""
        with contextlib.suppress(Exception):
            await self._send_json(
                make_notification(TURN_NOTIFICATION, {"sessionId": session_id, **fields}),
                exclude_self=True,
            )

    async def _leave_sessions(self) -> None:
        """Stop following every session; end the turns nobody follows any more."""
        orphaned = [session for session in list(self._sessions.values()) if self._leave(session)]
        active: list[asyncio.Task[None]] = []
        for session in orphaned:
            if session.cancellation_token is not None:
                session.cancellation_token.cancel("ACP server shutting down")
            if session.active_run_task is not None and not session.active_run_task.done():
                active.append(session.active_run_task)
        if active:
            await asyncio.gather(*active, return_exceptions=True)
        if not self._owns_hub:
            # A shared hub outlives this connection, so nobody's sessions are let go.
            for session in orphaned:
                self._hub.forget(session.session_id)

    def _leave(self, session: ACPSession) -> bool:
        """Stop following *session*; return True when that leaves it to nobody."""
        # Answers this connection owed are refused: nobody is left here to give them.
        mine = set(self._pending_client_requests.values())
        for fut in list(session.pending_answers):
            if fut in mine and not fut.done():
                fut.set_result({"outcome": {"outcome": "cancelled"}})
        followed = self._hub.is_following(session.session_id, self._connection_id)
        left_alone = self._hub.detach(session.session_id, self._connection_id) == 0
        return left_alone and (followed or self._owns_hub)
