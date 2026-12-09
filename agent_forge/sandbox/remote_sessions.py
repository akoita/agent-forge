"""Resumable terminal sessions on a remote machine (#294).

Each session is a :class:`~agent_forge.sandbox.remote_provider.RemoteProcess`
whose output streams into a :class:`~agent_forge.sandbox.sessions.BoundedOutputSpool`,
so ``shell_poll`` pages work exactly as on the local backends.
"""

from __future__ import annotations

import time
import uuid
from dataclasses import dataclass
from typing import TYPE_CHECKING

from agent_forge.sandbox.sessions import (
    BoundedOutputSpool,
    ManagedSessionBase,
    SessionLimits,
    SessionSnapshot,
    build_snapshot,
    cancel_watchdog_task,
    check_session_capacity,
    schedule_session_timeout,
    wait_for_session_activity,
)

if TYPE_CHECKING:
    from agent_forge.sandbox.remote_provider import RemoteMachine, RemoteProcess


@dataclass
class _RemoteSession(ManagedSessionBase):
    process: RemoteProcess | None = None


class RemoteSessionManager:
    """Tracks the background sessions of one remote machine."""

    def __init__(
        self,
        machine: RemoteMachine,
        *,
        cwd: str,
        limits: SessionLimits | None = None,
    ) -> None:
        self._machine = machine
        self._cwd = cwd
        self._limits = limits or SessionLimits()
        self._sessions: dict[str, _RemoteSession] = {}

    @property
    def limits(self) -> SessionLimits:
        """The session limits of this sandbox."""
        return self._limits

    def _refresh(self, session: _RemoteSession) -> bool:
        if session.exit_code is None and session.process is not None:
            session.exit_code = session.process.exit_code
        if session.exit_code is not None and not session.closed:
            session.closed = True
            cancel_watchdog_task(session)
        return session.exit_code is not None

    def _require(self, session_id: str) -> _RemoteSession:
        if session_id not in self._sessions:
            msg = f"Unknown terminal session: {session_id}"
            raise KeyError(msg)
        return self._sessions[session_id]

    def _snapshot(
        self, session: _RemoteSession, offset: int | None, max_bytes: int | None
    ) -> SessionSnapshot:
        return build_snapshot(
            session,
            offset=offset,
            max_bytes=max_bytes or self._limits.default_page_bytes,
            limits=self._limits,
        )

    async def start(
        self,
        command: str,
        *,
        pty: bool,
        max_duration_seconds: int | None,
        wait_seconds: float,
        max_bytes: int | None,
    ) -> SessionSnapshot:
        """Start *command* in the background and return its first output."""
        check_session_capacity(self._sessions, self._limits, self._refresh)
        spool = BoundedOutputSpool(self._limits.max_retained_bytes)
        duration = max_duration_seconds or self._limits.default_max_duration_seconds
        session = _RemoteSession(
            session_id=uuid.uuid4().hex[:12],
            command=command,
            pty=pty,
            spool=spool,
            started_at=time.monotonic(),
            max_duration_seconds=max(1, min(duration, self._limits.default_max_duration_seconds)),
        )
        session.process = await self._machine.spawn(
            command, pty=pty, env=None, cwd=self._cwd, on_output=spool.append
        )
        self._sessions[session.session_id] = session
        schedule_session_timeout(session, self._cancel_for_timeout)
        await wait_for_session_activity(
            session, wait_seconds=wait_seconds, baseline_bytes=0, refresh_fn=self._refresh
        )
        return self._snapshot(session, None, max_bytes)

    async def poll(
        self,
        session_id: str,
        *,
        wait_seconds: float,
        offset: int | None,
        max_bytes: int | None,
    ) -> SessionSnapshot:
        """Return new output, or a page from *offset*."""
        session = self._require(session_id)
        await wait_for_session_activity(
            session,
            wait_seconds=wait_seconds,
            baseline_bytes=session.spool.total_bytes,
            refresh_fn=self._refresh,
        )
        return self._snapshot(session, offset, max_bytes)

    async def write(
        self, session_id: str, data: str, *, wait_seconds: float, max_bytes: int | None
    ) -> SessionSnapshot:
        """Send *data* to a running session and return what it printed."""
        session = self._require(session_id)
        if self._refresh(session) or session.process is None:
            msg = f"Terminal session '{session_id}' has already exited (exit={session.exit_code})"
            raise RuntimeError(msg)
        baseline = session.spool.total_bytes
        await session.process.write(data.encode("utf-8"))
        await wait_for_session_activity(
            session, wait_seconds=wait_seconds, baseline_bytes=baseline, refresh_fn=self._refresh
        )
        return self._snapshot(session, None, max_bytes)

    async def _cancel_for_timeout(self, session_id: str, timed_out: bool) -> SessionSnapshot:
        return await self.cancel(session_id, timed_out=timed_out)

    async def cancel(self, session_id: str, *, timed_out: bool = False) -> SessionSnapshot:
        """Kill a session; one that already ended keeps its exit code."""
        session = self._require(session_id)
        if timed_out:
            session.timed_out = True
        cancel_watchdog_task(session)
        if not self._refresh(session) and session.process is not None:
            await session.process.kill()
            session.exit_code = session.process.exit_code
            if session.exit_code is None:
                session.exit_code = -9
        session.closed = True
        return self._snapshot(session, None, None)

    async def list(self) -> list[SessionSnapshot]:
        """Snapshots of every session this sandbox started."""
        snapshots = []
        for session in self._sessions.values():
            self._refresh(session)
            snapshots.append(self._snapshot(session, session.spool.cursor_offset, None))
        return snapshots

    async def close_all(self) -> None:
        """Kill every running session."""
        for session_id in list(self._sessions):
            await self.cancel(session_id)
