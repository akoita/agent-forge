"""One live copy of each session, with its events in one order (RFC-018, #873).

Several connections can follow the same session. The hub holds the session's
state once, gives every event a sequence number, and sends each event to every
connection in that order. A connection that joins late, or comes back after a
drop, gets the events it missed from a bounded log.

The hub knows nothing about a protocol. An interface supplies the state object,
a *sink* per connection, and a function that stamps the number on a message.
"""

from __future__ import annotations

import asyncio
import contextlib
import secrets
from collections import deque
from dataclasses import dataclass, field
from typing import TYPE_CHECKING, Any

if TYPE_CHECKING:
    from collections.abc import Awaitable, Callable

    Message = dict[str, Any]
    Sink = Callable[[Message], Awaitable[None]]
    Stamp = Callable[[int], Message]

DEFAULT_LOG_SIZE = 5000
"""Events kept per session for late joiners and reconnects."""


@dataclass
class _Shared:
    """The ordered events of one session and the connections that follow it."""

    epoch: str = field(default_factory=lambda: secrets.token_hex(8))
    seq: int = 0
    turn_start_seq: int = 1
    log: deque[tuple[int, Message]] = field(default_factory=deque)
    sinks: dict[str, Sink] = field(default_factory=dict)
    #: Who each following connection is, in the order they joined.
    people: dict[str, tuple[str, Any]] = field(default_factory=dict)
    #: The connection whose input the session takes; None when that one left.
    driver: str | None = None
    lock: asyncio.Lock = field(default_factory=asyncio.Lock)


@dataclass(frozen=True)
class Position:
    """Where a session's event stream stands.

    Attributes:
        epoch: Changes when the numbering starts again, such as after a restart.
        seq: Number of the last event; 0 before the first.
    """

    epoch: str
    seq: int


@dataclass(frozen=True)
class Participant:
    """One connection that follows a session.

    Attributes:
        connection: The connection's name in the hub.
        name: What to call it on screen.
        driving: The session takes its input.
    """

    connection: str
    name: str
    driving: bool


class SessionHub:
    """Live sessions of one process, each with one ordered event stream.

    Args:
        log_size: Events kept per session for late joiners and reconnects.
    """

    def __init__(self, *, log_size: int = DEFAULT_LOG_SIZE) -> None:
        #: Live session states by session id, owned by the interface that made them.
        self.states: dict[str, Any] = {}
        self._shared: dict[str, _Shared] = {}
        self._log_size = max(1, log_size)

    def _of(self, session_id: str) -> _Shared:
        shared = self._shared.get(session_id)
        if shared is None:
            shared = _Shared(log=deque(maxlen=self._log_size))
            self._shared[session_id] = shared
        return shared

    def position(self, session_id: str) -> Position:
        """Return the epoch and last sequence number of *session_id*."""
        shared = self._of(session_id)
        return Position(shared.epoch, shared.seq)

    def followers(self, session_id: str) -> int:
        """Return how many connections follow *session_id*."""
        shared = self._shared.get(session_id)
        return len(shared.sinks) if shared is not None else 0

    def is_following(self, session_id: str, connection: str) -> bool:
        """Return True when *connection* follows *session_id*."""
        shared = self._shared.get(session_id)
        return shared is not None and connection in shared.sinks

    def mark_turn_start(self, session_id: str) -> None:
        """Remember that the next event opens a turn, for late joiners."""
        shared = self._of(session_id)
        shared.turn_start_seq = shared.seq + 1

    def can_resume(self, session_id: str, epoch: str, after: int) -> bool:
        """Return True when every event after *after* is still in the log."""
        shared = self._shared.get(session_id)
        if shared is None or epoch != shared.epoch or after < 0 or after > shared.seq:
            return False
        first_kept = shared.log[0][0] if shared.log else shared.seq + 1
        return after + 1 >= first_kept

    async def attach(
        self,
        session_id: str,
        connection: str,
        sink: Sink,
        *,
        after: int | None = None,
        from_turn_start: bool = False,
        name: str = "",
        peer: Any = None,
        can_drive: bool = True,
    ) -> Position:
        """Make *connection* follow *session_id*, after sending it what it missed.

        Args:
            session_id: The session to follow.
            connection: A name unique to the connection.
            sink: Sends one message to the connection.
            after: Send the logged events numbered above this one first.
            from_turn_start: Send the logged events of the turn in progress first.
            name: What to call the connection on screen.
            peer: The interface's own object for the connection, given back by
                :meth:`peer`.
            can_drive: False for a connection that only watches: it never gets
                the seat by opening the session first.

        Returns:
            The stream's position once the connection follows it.
        """
        shared = self._of(session_id)
        async with shared.lock:
            start: int | None = None
            if after is not None:
                start = after + 1
            elif from_turn_start:
                start = shared.turn_start_seq
            if start is not None:
                for seq, message in list(shared.log):
                    if seq >= start:
                        await sink(message)
            shared.sinks[connection] = sink
            shared.people[connection] = (name, peer)
            if can_drive and shared.driver is None and len(shared.sinks) == 1:
                # The first to open a session drives it.
                shared.driver = connection
            return Position(shared.epoch, shared.seq)

    def detach(self, session_id: str, connection: str) -> int:
        """Stop *connection* following *session_id*; return how many still do."""
        shared = self._shared.get(session_id)
        if shared is None:
            return 0
        shared.sinks.pop(connection, None)
        shared.people.pop(connection, None)
        if shared.driver == connection:
            # Nobody is picked in its place: someone takes over, or sends the next prompt.
            shared.driver = None
        return len(shared.sinks)

    def participants(self, session_id: str) -> list[Participant]:
        """Return who follows *session_id*, in the order they joined."""
        shared = self._shared.get(session_id)
        if shared is None:
            return []
        return [
            Participant(connection, name, connection == shared.driver)
            for connection, (name, _) in shared.people.items()
        ]

    def driver(self, session_id: str) -> str | None:
        """Return the connection that drives *session_id*, if one does."""
        shared = self._shared.get(session_id)
        return shared.driver if shared is not None else None

    def peer(self, session_id: str, connection: str | None) -> Any:
        """Return the object *connection* gave when it joined, or None."""
        shared = self._shared.get(session_id)
        if shared is None or connection is None or connection not in shared.people:
            return None
        return shared.people[connection][1]

    def take_over(self, session_id: str, connection: str) -> bool:
        """Make *connection* the driver; return False when it does not follow the session."""
        shared = self._shared.get(session_id)
        if shared is None or connection not in shared.sinks:
            return False
        shared.driver = connection
        return True

    def drive_if_free(self, session_id: str, connection: str) -> bool:
        """Return True when *connection* drives, taking the seat if nobody has it."""
        shared = self._shared.get(session_id)
        if shared is None or connection not in shared.sinks:
            return False
        if shared.driver is None:
            shared.driver = connection
        return shared.driver == connection

    def forget(self, session_id: str) -> None:
        """Drop a session nobody follows: its state, its log and its numbering."""
        if self.followers(session_id) == 0:
            self.states.pop(session_id, None)
            self._shared.pop(session_id, None)

    async def publish(self, session_id: str, stamp: Stamp, *, exclude: str = "") -> int:
        """Number one event and send it to every follower, in order.

        Args:
            session_id: The session the event belongs to.
            stamp: Builds the message for a sequence number.
            exclude: A connection that must not get it, such as the one whose
                own input the event repeats. The event is still logged.

        Returns:
            The event's sequence number.
        """
        shared = self._of(session_id)
        async with shared.lock:
            shared.seq += 1
            message = stamp(shared.seq)
            shared.log.append((shared.seq, message))
            for connection, sink in list(shared.sinks.items()):
                if connection == exclude:
                    continue
                # One broken connection must not stop the others.
                with contextlib.suppress(Exception):
                    await sink(message)
            return shared.seq
