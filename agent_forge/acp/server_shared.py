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

from agent_forge.acp.protocol import (
    JSONRPC_INVALID_PARAMS,
    USAGE_NOTIFICATION,
    make_error,
    make_notification,
    make_response,
)
from agent_forge.acp.server_state import ACPSession, _ServerState

if TYPE_CHECKING:
    from agent_forge.orchestration.session_hub import Position, SessionHub

TURN_NOTIFICATION = "_agentforge/session/turn"
"""Tells the other connections of a session that a turn started or ended."""

PRESENCE_NOTIFICATION = "_agentforge/session/presence"
"""Tells a session's connections who follows it and who drives."""

TAKE_OVER_METHOD = "_agentforge/session/take_over"
"""Request: the caller becomes the session's driver."""

NOT_DRIVER_ERROR = "not_driver"
"""Error code of a prompt from a connection that does not drive the session."""

BUSY_ERROR = "busy"
"""Error code of a prompt refused because the session already runs a turn."""

#: Notifications every connection of a session gets, numbered by the hub.
_SESSION_EVENTS = frozenset(
    {"session/update", USAGE_NOTIFICATION, TURN_NOTIFICATION, PRESENCE_NOTIFICATION}
)

#: Answer that sends a waiting question to the new driver after a take-over.
_REROUTED = "_rerouted"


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
        was_driving = self._hub.driver(session_id) == self._connection_id
        self._hub.detach(session_id, self._connection_id)
        position = await self._hub.attach(
            session_id,
            self._connection_id,
            self._send_direct,
            after=after,
            from_turn_start=from_turn_start,
            name=self._identity()["name"],
            peer=self,
            can_drive=self._allows("drive"),
        )
        if was_driving:
            # Loading a session again on the same connection keeps its seat.
            self._hub.take_over(session_id, self._connection_id)
        if self._hub.followers(session_id) > 1:
            # Alone, there is nobody to tell and nothing to show.
            await self._announce_presence(session_id)
        return position

    def _stream_meta(self, position: Position, *, resumed: bool = False) -> dict[str, Any]:
        """What ``session/new`` and ``session/load`` say about the event stream."""
        return {
            "epoch": position.epoch,
            "seq": position.seq,
            "resumed": resumed,
            "connectionId": self._connection_id,
        }

    async def _announce_presence(self, session_id: str) -> None:
        """Tell every follower who is here and who drives."""
        people = []
        for p in self._hub.participants(session_id):
            peer = self._hub.peer(session_id, p.connection) or self
            # Read now, so a changed role or a removed person shows at once.
            people.append({"id": p.connection, "driving": p.driving, **peer._identity()})
        with contextlib.suppress(Exception):
            await self._send_json(
                make_notification(
                    PRESENCE_NOTIFICATION,
                    {
                        "sessionId": session_id,
                        "participants": people,
                        "driver": self._hub.driver(session_id),
                    },
                )
            )

    async def _may_prompt(self, session_id: str) -> bool:
        """Return True when this connection drives, or takes the free seat."""
        if not self._hub.is_following(session_id, self._connection_id):
            return True  # a session nobody follows has no seat to hold
        before = self._hub.driver(session_id)
        drives = self._hub.drive_if_free(session_id, self._connection_id)
        if drives and before != self._connection_id and self._hub.followers(session_id) > 1:
            await self._announce_presence(session_id)
        return drives

    async def _handle_take_over(self, req_id: int | str | None, params: dict[str, Any]) -> None:
        """Answer ``_agentforge/session/take_over``: the caller drives from now on."""
        session_id = str(params.get("sessionId", "")).strip()
        session = self._sessions.get(session_id)
        before = self._hub.driver(session_id)
        if session is None or not self._hub.take_over(session_id, self._connection_id):
            await self._send_json(
                make_error(req_id, JSONRPC_INVALID_PARAMS, "Open the session before taking over")
            )
            return
        # A question the old driver has not answered goes to the new one.
        for fut in list(session.pending_answers) if before != self._connection_id else ():
            if not fut.done():
                fut.set_result({_REROUTED: True})
        await self._announce_presence(session_id)
        await self._send_json(make_response(req_id, {"driver": self._connection_id}))

    async def _ask_driver(
        self, method: str, params: dict[str, Any], *, session: ACPSession, timeout: float
    ) -> dict[str, Any]:
        """Put a question to whoever drives *session*, also after a take-over."""
        loop = asyncio.get_running_loop()
        deadline = loop.time() + timeout
        while True:
            driver = self._hub.driver(session.session_id)
            target = self._hub.peer(session.session_id, driver) or self
            remaining = deadline - loop.time()
            if remaining <= 0:
                raise TimeoutError
            answer: dict[str, Any] = await target._request_client(
                method, target._options_for_me(params), session=session, timeout=remaining
            )
            if not answer.get(_REROUTED):
                return answer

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
        sessions = list(self._sessions.values())
        left = [s.session_id for s in sessions if self._follows(s.session_id)]
        orphaned = [session for session in sessions if self._leave(session)]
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
        for session_id in left:
            if self._hub.followers(session_id):
                await self._announce_presence(session_id)

    def _follows(self, session_id: str) -> bool:
        return self._hub.is_following(session_id, self._connection_id)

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
