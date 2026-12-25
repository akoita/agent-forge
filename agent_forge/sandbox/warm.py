"""Warm sandboxes that outlive one agent turn.

An interactive session (Studio, ACP clients) keeps one sandbox alive across
turns, so a server the agent starts in turn 1 still answers in turn 2. The
sandbox stops when the session closes, when its workspace changes, when the
bridge shuts down, or after it has been idle for ``idle_timeout_seconds``.

Unattended runs (``agent-forge run``, the queue, the hosted service) keep
their one-sandbox-per-run lifecycle and do not use this module.
"""

from __future__ import annotations

import asyncio
import contextlib
from dataclasses import asdict
from pathlib import Path
from typing import TYPE_CHECKING, Any

from agent_forge.observability import get_logger
from agent_forge.protected_files import sandbox_stopped

if TYPE_CHECKING:
    from collections.abc import Callable, Collection

    from agent_forge.sandbox.base import Sandbox, SandboxConfig

logger = get_logger(__name__)

DEFAULT_SESSION_IDLE_TIMEOUT_SECONDS = 1800.0
WARM_TERMINAL_SESSION_MAX_SECONDS = 24 * 3600
"""Background sessions (dev servers) in a warm sandbox live until the sandbox stops."""


def _create_default_sandbox(config: SandboxConfig) -> Sandbox:
    from agent_forge.sandbox.factory import create_sandbox

    return create_sandbox(config)


class WarmSandbox:
    """One reusable sandbox with an idle timer.

    Call :meth:`acquire` at the start of a turn and :meth:`release` when the
    turn ends. The idle timer only runs while no turn holds the sandbox.
    """

    def __init__(
        self,
        *,
        idle_timeout_seconds: float | None = DEFAULT_SESSION_IDLE_TIMEOUT_SECONDS,
        name: str = "",
        previewable: bool = False,
    ) -> None:
        self.idle_timeout_seconds = idle_timeout_seconds
        self.name = name
        self.previewable = previewable
        """True when a client can open this sandbox's servers (Studio's preview pane)."""
        self._sandbox: Sandbox | None = None
        self._repo_path: str | None = None
        self._key: tuple[str, dict[str, Any]] | None = None
        self._holders = 0
        self._lock = asyncio.Lock()
        self._idle_task: asyncio.Task[None] | None = None

    @property
    def sandbox(self) -> Sandbox | None:
        """The running sandbox, or ``None`` when none is started."""
        return self._sandbox

    @property
    def repo_path(self) -> str | None:
        """Host workspace the running sandbox mounts."""
        return self._repo_path

    @property
    def in_use(self) -> bool:
        """True while a turn holds the sandbox."""
        return self._holders > 0

    async def acquire(
        self,
        repo_path: str,
        config: SandboxConfig,
        factory: Callable[[SandboxConfig], Sandbox] | None = None,
    ) -> Sandbox:
        """Return a started sandbox for *repo_path* and *config*, reusing a live one.

        A running sandbox is replaced when the workspace or sandbox settings
        changed, or when it no longer responds.
        """
        async with self._lock:
            self._cancel_idle_timer()
            key = (repo_path, asdict(config))
            current = self._sandbox
            if current is not None and (self._key != key or not await _is_alive(current)):
                await self._stop_locked(reason="settings changed or sandbox died")
            if self._sandbox is None:
                from agent_forge.host_programs import sandbox_can_write

                sandbox_can_write(repo_path)  # before the factory's own checks
                sandbox = (factory or _create_default_sandbox)(config)
                try:
                    await sandbox.start(repo_path=repo_path, config=config)
                except BaseException:
                    self._schedule_idle_timer()
                    raise
                self._sandbox = sandbox
                self._repo_path = repo_path
                self._key = key
                logger.info("warm_sandbox_started", name=self.name, backend=config.backend)
            self._holders += 1
            return self._sandbox

    def release(self) -> None:
        """Mark the end of a turn and start the idle timer when nothing holds the sandbox."""
        self._holders = max(0, self._holders - 1)
        if self._holders == 0:
            self._schedule_idle_timer()

    def touch(self) -> None:
        """Restart the idle timer: someone is still using the sandbox (a preview tab)."""
        if self._holders == 0 and self._sandbox is not None:
            self._schedule_idle_timer()

    async def close(self, *, reason: str = "closed") -> None:
        """Stop the sandbox now, whatever its state."""
        self._cancel_idle_timer()
        async with self._lock:
            await self._stop_locked(reason=reason)

    def _schedule_idle_timer(self) -> None:
        self._cancel_idle_timer()
        timeout = self.idle_timeout_seconds
        if self._sandbox is None or timeout is None or timeout <= 0:
            return
        self._idle_task = asyncio.get_running_loop().create_task(self._stop_when_idle(timeout))

    def _cancel_idle_timer(self) -> None:
        task = self._idle_task
        self._idle_task = None
        if task is not None and not task.done() and task is not asyncio.current_task():
            task.cancel()

    async def _stop_when_idle(self, timeout: float) -> None:
        await asyncio.sleep(timeout)
        # Detach first so a concurrent acquire/close cannot cancel a stop in progress.
        if self._idle_task is asyncio.current_task():
            self._idle_task = None
        async with self._lock:
            if self._holders == 0:
                await self._stop_locked(reason="idle timeout")

    async def _stop_locked(self, *, reason: str) -> None:
        sandbox = self._sandbox
        self._sandbox = None
        self._repo_path = None
        self._key = None
        if sandbox is None:
            return
        logger.info("warm_sandbox_stopped", name=self.name, reason=reason)
        try:
            await sandbox.close_all_sessions()
        except Exception:  # stopping must not fail because a session did
            logger.exception("warm_sandbox_close_sessions_failed", name=self.name)
        finally:
            await sandbox.stop()
            await sandbox_stopped(sandbox)


async def _is_alive(sandbox: Sandbox) -> bool:
    try:
        return await sandbox.is_alive()
    except Exception:  # noqa: BLE001 - a failing health check means "replace it"
        return False


class WarmSandboxPool:
    """Warm sandboxes keyed by interactive session id.

    The Studio bridge owns one pool, so a session keeps its sandbox when the
    browser reconnects, and the preview tunnel can find the sandbox serving a port.
    """

    def __init__(
        self,
        *,
        idle_timeout_seconds: float | None = DEFAULT_SESSION_IDLE_TIMEOUT_SECONDS,
        previewable: bool = False,
    ) -> None:
        self.idle_timeout_seconds = idle_timeout_seconds
        self.previewable = previewable
        self._leases: dict[str, WarmSandbox] = {}

    def lease(self, session_id: str) -> WarmSandbox:
        """Return the warm sandbox slot for *session_id*, creating an empty one."""
        lease = self._leases.get(session_id)
        if lease is None:
            lease = WarmSandbox(
                idle_timeout_seconds=self.idle_timeout_seconds,
                name=session_id,
                previewable=self.previewable,
            )
            self._leases[session_id] = lease
        return lease

    def get(self, session_id: str) -> WarmSandbox | None:
        """Return the slot for *session_id* without creating one."""
        return self._leases.get(session_id)

    def running(self) -> dict[str, Sandbox]:
        """Map session ids to their running sandboxes."""
        return {sid: lease.sandbox for sid, lease in self._leases.items() if lease.sandbox}

    async def close_session(self, session_id: str, *, reason: str = "session closed") -> None:
        """Stop and forget the sandbox of one session."""
        lease = self._leases.pop(session_id, None)
        if lease is not None:
            await lease.close(reason=reason)

    async def close_other_workspaces(self, repo_path: str, *, keep: Collection[str] = ()) -> None:
        """Stop idle sandboxes that mount a workspace other than *repo_path* or *keep*."""
        for session_id, lease in list(self._leases.items()):
            if lease.in_use or lease.repo_path is None or lease.repo_path == repo_path:
                continue
            if lease.repo_path in keep:
                continue
            await self.close_session(session_id, reason="workspace changed")

    async def close_workspace(self, repo_path: str, *, nested: bool = False) -> None:
        """Stop idle sandboxes that mount *repo_path*; busy ones finish first.

        With *nested*, so do those that mount a folder right under it.
        """
        for session_id, lease in list(self._leases.items()):
            mounted = lease.repo_path
            inside = nested and mounted is not None and str(Path(mounted).parent) == repo_path
            if lease.in_use or (mounted != repo_path and not inside):
                continue
            await self.close_session(session_id, reason="project closed")

    async def close_all(self) -> None:
        """Stop every sandbox in the pool."""
        for session_id in list(self._leases):
            with contextlib.suppress(Exception):
                await self.close_session(session_id, reason="shutdown")
