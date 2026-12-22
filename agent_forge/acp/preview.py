"""Forward servers in a Studio session's sandbox to the user's browser (#335).

Each forwarded sandbox port gets its own loopback listener on the host, so the
app runs at the root of its own origin. It never shares the bridge origin, so
its scripts cannot read Studio's session or reach the bridge API. Cookies ignore
ports, so the relay also drops Studio's cookies from the requests it forwards.
"""

from __future__ import annotations

import asyncio
import contextlib
import time
from dataclasses import dataclass, field
from typing import TYPE_CHECKING, Any

from agent_forge.acp.preview_http import MAX_HEAD_BYTES, UnrelayableRequestError, pump_requests
from agent_forge.observability import get_logger
from agent_forge.sandbox.ports import PortStream, pump

if TYPE_CHECKING:
    from agent_forge.sandbox.base import Sandbox
    from agent_forge.sandbox.warm import WarmSandboxPool

logger = get_logger(__name__)

PREVIEW_HOST = "127.0.0.1"
LOG_TAIL_BYTES = 32 * 1024
"""How much of a background command's output the processes tray shows."""

"""Loopback address the forwarded preview listeners bind to."""

RERUN_TIMEOUT_SECONDS = 600
"""Longest a command rerun from the verification panel may take."""

RERUN_OUTPUT_CHARS = 200_000
"""Output a rerun returns, from the end, so a long log keeps its failures."""


class PreviewError(Exception):
    """A port cannot be forwarded; the message is safe to show to the user."""


@dataclass
class _Forward:
    session_id: str
    port: int
    sandbox: Sandbox
    server: asyncio.base_events.Server
    host_port: int
    connections: set[asyncio.Task[None]] = field(default_factory=set)


class PortForwarder:
    """Loopback listeners that relay to ports inside warm sandboxes."""

    def __init__(self, pool: WarmSandboxPool, *, host: str = PREVIEW_HOST) -> None:
        self._pool = pool
        self._host = host
        self._forwards: dict[tuple[str, int], _Forward] = {}
        self._lock = asyncio.Lock()

    async def list_ports(self) -> list[dict[str, Any]]:
        """Listening ports in each running session sandbox, with their forward URL if any."""
        await self._drop_stale()
        rows: list[dict[str, Any]] = []
        for session_id, sandbox in self._pool.running().items():
            try:
                ports = await sandbox.listening_ports()
            except Exception as exc:  # noqa: BLE001 - a sandbox that cannot report has no ports
                logger.debug("preview_list_ports_failed", session_id=session_id, error=str(exc))
                continue
            for port in sorted(ports):
                forward = self._forwards.get((session_id, port))
                rows.append(
                    {
                        "sessionId": session_id,
                        "port": port,
                        "url": self._url(forward) if forward is not None else None,
                    }
                )
        return rows

    async def list_processes(self) -> list[dict[str, Any]]:
        """Background commands the agent started in each running session sandbox."""
        rows: list[dict[str, Any]] = []
        for session_id, sandbox in self._pool.running().items():
            try:
                snapshots = await sandbox.list_sessions()
            except Exception as exc:  # noqa: BLE001 - a sandbox that cannot report has none
                logger.debug("preview_list_processes_failed", session_id=session_id, error=str(exc))
                continue
            rows.extend(
                {
                    "sessionId": session_id,
                    "processId": snap.session_id,
                    "command": snap.command,
                    "running": snap.running,
                    "exitCode": snap.exit_code,
                    "elapsedSeconds": snap.elapsed_seconds,
                }
                for snap in snapshots
            )
        return rows

    async def read_log(
        self, session_id: str, process_id: str, *, max_bytes: int = LOG_TAIL_BYTES
    ) -> dict[str, Any]:
        """Return the tail of a background command's output without moving the agent's cursor.

        Raises:
            PreviewError: The session sandbox or the command is unknown.
        """
        sandbox = self._running_sandbox(session_id)
        try:
            probe = await sandbox.poll_session(process_id, wait_seconds=0, offset=0, max_bytes=1)
            start = max(probe.page.window_start_offset, probe.page.total_bytes - max_bytes)
            snap = await sandbox.poll_session(
                process_id, wait_seconds=0, offset=start, max_bytes=max_bytes
            )
        except (KeyError, ValueError, NotImplementedError) as exc:
            msg = f"No background command {process_id} in this session."
            raise PreviewError(msg) from exc
        return {
            "text": snap.page.text,
            "truncated": snap.page.offset > 0,
            "running": snap.running,
            "exitCode": snap.exit_code,
        }

    async def run_command(
        self, session_id: str, command: str, *, timeout_seconds: int = RERUN_TIMEOUT_SECONDS
    ) -> dict[str, Any]:
        """Run *command* again in the session's sandbox, as the user asked from Studio.

        The verification panel's Rerun button uses this. The command runs where
        the agent ran it, so it sees the same files and tools.

        Raises:
            PreviewError: The session sandbox is not running.
        """
        sandbox = self._running_sandbox(session_id)
        lease = self._pool.get(session_id)
        if lease is not None:
            lease.touch()
        started = time.monotonic()
        result = await sandbox.exec(command, timeout_seconds=timeout_seconds)
        output = result.stdout + (result.stderr if result.stderr else "")
        if len(output) > RERUN_OUTPUT_CHARS:
            output = "[earlier output cut]\n" + output[-RERUN_OUTPUT_CHARS:]
        return {
            "command": command,
            "exitCode": result.exit_code,
            "output": output,
            "durationMs": int((time.monotonic() - started) * 1000),
        }

    async def stop_process(self, session_id: str, process_id: str) -> None:
        """Stop a background command and its process group.

        Raises:
            PreviewError: The session sandbox or the command is unknown.
        """
        sandbox = self._running_sandbox(session_id)
        try:
            await sandbox.cancel_session(process_id)
        except (KeyError, ValueError, NotImplementedError) as exc:
            msg = f"No background command {process_id} in this session."
            raise PreviewError(msg) from exc
        await self._close_port_forwards(session_id)

    async def stop_port(self, port: int, session_id: str | None = None) -> None:
        """Stop whatever listens on *port* in a session sandbox, then drop its forward.

        Raises:
            PreviewError: Nothing listens on *port*, or the backend cannot stop it.
        """
        session_id, sandbox = await self._find_sandbox(port, session_id)
        try:
            stopped = await sandbox.stop_listener(port)
        except NotImplementedError as exc:
            msg = "This sandbox cannot stop servers from Studio. Ask the agent to stop it."
            raise PreviewError(msg) from exc
        except RuntimeError as exc:
            raise PreviewError(str(exc)) from exc
        if not stopped:
            msg = f"Nothing in the agent sandbox listens on port {port}."
            raise PreviewError(msg)
        await self._close_port_forwards(session_id, port)

    async def forward(self, port: int, session_id: str | None = None) -> str:
        """Start (or reuse) a loopback listener for *port* and return its URL.

        Raises:
            PreviewError: No running session sandbox has a server on *port*.
        """
        await self._drop_stale()
        async with self._lock:
            session_id, sandbox = await self._find_sandbox(port, session_id)
            existing = self._forwards.get((session_id, port))
            if existing is not None and existing.sandbox is sandbox:
                return self._url(existing)
            if existing is not None:
                await self._close_forward(existing)
            forward = await self._start_forward(session_id, port, sandbox)
            self._forwards[(session_id, port)] = forward
            logger.info("preview_forward_started", port=port, host_port=forward.host_port)
            return self._url(forward)

    async def close_all(self) -> None:
        """Stop every listener and drop open connections."""
        async with self._lock:
            for forward in list(self._forwards.values()):
                await self._close_forward(forward)
            self._forwards.clear()

    def _running_sandbox(self, session_id: str) -> Sandbox:
        sandbox = self._pool.running().get(session_id)
        if sandbox is None:
            msg = "That agent sandbox is not running."
            raise PreviewError(msg)
        return sandbox

    async def _close_port_forwards(self, session_id: str, port: int | None = None) -> None:
        """Drop listeners whose sandbox port no longer serves (all of a session's by default)."""
        sandbox = self._pool.running().get(session_id)
        try:
            live = await sandbox.listening_ports() if sandbox is not None else set()
        except Exception:  # noqa: BLE001 - treat as "no ports"
            live = set()
        async with self._lock:
            for key, forward in list(self._forwards.items()):
                if forward.session_id != session_id or (port is not None and forward.port != port):
                    continue
                if forward.port not in live:
                    await self._close_forward(forward)
                    del self._forwards[key]

    def _url(self, forward: _Forward) -> str:
        return f"http://{self._host}:{forward.host_port}/"

    async def _find_sandbox(self, port: int, session_id: str | None) -> tuple[str, Sandbox]:
        running = self._pool.running()
        if session_id is not None:
            running = {k: v for k, v in running.items() if k == session_id}
        if not running:
            msg = "No agent sandbox is running. Ask the agent to start the server first."
            raise PreviewError(msg)
        for sid, sandbox in running.items():
            try:
                ports = await sandbox.listening_ports()
            except Exception as exc:  # noqa: BLE001 - treat as "no ports" and keep looking
                logger.debug("preview_list_ports_failed", session_id=sid, error=str(exc))
                continue
            if port in ports:
                return sid, sandbox
        msg = f"Nothing in the agent sandbox listens on port {port}."
        raise PreviewError(msg)

    async def _start_forward(self, session_id: str, port: int, sandbox: Sandbox) -> _Forward:
        holder: list[_Forward] = []

        async def _handle(reader: asyncio.StreamReader, writer: asyncio.StreamWriter) -> None:
            task = asyncio.current_task()
            if holder and task is not None:
                holder[0].connections.add(task)
            lease = self._pool.get(session_id)
            if lease is not None:
                lease.touch()  # browsing the preview counts as activity
            try:
                await _relay(sandbox, port, reader, writer)
            finally:
                if holder and task is not None:
                    holder[0].connections.discard(task)

        server = await asyncio.start_server(_handle, self._host, 0, limit=MAX_HEAD_BYTES)
        host_port = int(server.sockets[0].getsockname()[1])
        forward = _Forward(session_id, port, sandbox, server, host_port)
        holder.append(forward)
        return forward

    async def _drop_stale(self) -> None:
        running = self._pool.running()
        async with self._lock:
            for key, forward in list(self._forwards.items()):
                if running.get(forward.session_id) is not forward.sandbox:
                    await self._close_forward(forward)
                    del self._forwards[key]

    async def _close_forward(self, forward: _Forward) -> None:
        forward.server.close()
        for task in list(forward.connections):
            task.cancel()
        with contextlib.suppress(Exception):
            await forward.server.wait_closed()


async def _relay(
    sandbox: Sandbox,
    port: int,
    reader: asyncio.StreamReader,
    writer: asyncio.StreamWriter,
) -> None:
    stream: PortStream | None = None
    tasks: list[asyncio.Task[None]] = []
    try:
        stream = await sandbox.open_port(port)
        upstream = asyncio.create_task(pump_requests(reader, stream))
        downstream = asyncio.create_task(pump(stream, writer))
        tasks = [upstream, downstream]
        await asyncio.wait(tasks, return_when=asyncio.FIRST_COMPLETED)
        if upstream.done() and isinstance(upstream.exception(), UnrelayableRequestError):
            raise UnrelayableRequestError(str(upstream.exception()))
        await downstream
    except (OSError, ConnectionError, NotImplementedError, RuntimeError) as exc:
        logger.info("preview_connection_failed", port=port, error=str(exc))
    finally:
        for task in tasks:
            task.cancel()
        await asyncio.gather(*tasks, return_exceptions=True)
        if stream is not None:
            await stream.close()
        writer.close()
        with contextlib.suppress(Exception):
            await writer.wait_closed()
