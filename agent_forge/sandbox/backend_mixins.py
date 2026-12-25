"""Methods shared by the sandbox backends that run commands on the host.

- :class:`SessionDelegateMixin`: Bubblewrap, Seatbelt and Docker sandboxes
  each keep a session manager in ``self._sessions`` (``None`` until started
  and after shutdown). Only ``start_session`` differs between them.
- :class:`LiveEgressMixin`: Bubblewrap and Seatbelt switch network modes live
  through their egress proxy, with the same policy steps.
"""

from __future__ import annotations

from dataclasses import replace
from typing import TYPE_CHECKING, Protocol

from agent_forge.llm.errors import SandboxStartupError
from agent_forge.sandbox import live_workspaces
from agent_forge.sandbox.network_policy import resolve_egress_policy

if TYPE_CHECKING:
    from collections.abc import Sequence

    from agent_forge.sandbox.base import SandboxConfig
    from agent_forge.sandbox.egress_proxy import EgressProxyServer
    from agent_forge.sandbox.network_policy import EgressPolicy
    from agent_forge.sandbox.sessions import SessionSnapshot


class SessionManager(Protocol):
    """The calls the shared methods make on a backend's session manager."""

    async def poll(
        self,
        session_id: str,
        *,
        wait_seconds: float = ...,
        offset: int | None = ...,
        max_bytes: int | None = ...,
    ) -> SessionSnapshot: ...

    async def write(
        self,
        session_id: str,
        data: str,
        *,
        wait_seconds: float = ...,
        max_bytes: int | None = ...,
    ) -> SessionSnapshot: ...

    async def cancel(self, session_id: str) -> SessionSnapshot: ...

    async def list_sessions(self) -> list[SessionSnapshot]: ...

    async def close_all(self) -> None: ...


class LiveRecordMixin:
    """Keep the record that tells other sandboxes this one is running on its folder."""

    _live_token: str | None = None

    def _forget_live(self) -> None:
        live_workspaces.unregister(self._live_token)
        self._live_token = None


class SessionDelegateMixin:
    """Poll, write, cancel, list and close sessions through ``self._sessions``.

    Put it before :class:`~agent_forge.sandbox.base.Sandbox` in the bases so
    these methods replace the base class's "not supported" defaults.
    """

    _sessions: SessionManager | None

    if TYPE_CHECKING:

        def _ensure_running(self) -> None: ...

    def _running_sessions(self) -> SessionManager:
        self._ensure_running()
        assert self._sessions is not None  # noqa: S101 - set whenever the sandbox runs
        return self._sessions

    async def poll_session(
        self,
        session_id: str,
        *,
        wait_seconds: float = 0.5,
        offset: int | None = None,
        max_bytes: int = 32 * 1024,
    ) -> SessionSnapshot:
        """Poll a session for new or paginated output."""
        return await self._running_sessions().poll(
            session_id, wait_seconds=wait_seconds, offset=offset, max_bytes=max_bytes
        )

    async def write_session(
        self,
        session_id: str,
        data: str,
        *,
        wait_seconds: float = 0.5,
        max_bytes: int = 32 * 1024,
    ) -> SessionSnapshot:
        """Write input to a running session and return its recent output."""
        return await self._running_sessions().write(
            session_id, data, wait_seconds=wait_seconds, max_bytes=max_bytes
        )

    async def cancel_session(self, session_id: str) -> SessionSnapshot:
        """Terminate a session and its process group."""
        return await self._running_sessions().cancel(session_id)

    async def list_sessions(self) -> list[SessionSnapshot]:
        """List snapshots of tracked sessions."""
        if self._sessions is None:
            return []
        return await self._sessions.list_sessions()

    async def close_all_sessions(self) -> None:
        """Cancel and reap every session, then drop the manager."""
        if self._sessions is not None:
            try:
                await self._sessions.close_all()
            finally:
                self._sessions = None


class LiveEgressMixin:
    """Switch a running sandbox's network mode through its egress proxy (RFC-008)."""

    _config: SandboxConfig
    _repo_path: str | None
    _egress_proxy: EgressProxyServer | None
    _egress_policy: EgressPolicy | None

    if TYPE_CHECKING:

        async def _open_egress(self, policy: EgressPolicy) -> None: ...

        async def _stop_egress_proxy(self) -> None: ...

    async def _switch_network_mode(
        self, mode: str, extra_domains: Sequence[str]
    ) -> EgressPolicy | None:
        """Apply *mode*: stop, retarget or start the proxy, then record the new config.

        Raises:
            ValueError: For an unknown mode, invalid domains, or a proxy that
                cannot start.
            RuntimeError: If the sandbox is not running.
        """
        if self._repo_path is None:
            msg = "Sandbox is not running"
            raise RuntimeError(msg)
        policy = resolve_egress_policy(
            mode,
            network_enabled=False,
            allowed_egress_domains=list(extra_domains),
            repo_path=self._repo_path,
        )
        if policy is None:
            await self._stop_egress_proxy()
        elif self._egress_proxy is not None:
            self._egress_proxy.update_policy(
                policy.domains,
                allow_any_public=policy.allow_any_public,
                allowed_ports=policy.ports,
                http_methods=policy.http_methods,
            )
            self._egress_policy = policy
        else:
            try:
                await self._open_egress(policy)
            except SandboxStartupError as exc:
                raise ValueError(str(exc)) from exc
        self._config = replace(
            self._config,
            network_mode=policy.mode if policy is not None else "off",
            allowed_egress_domains=list(extra_domains),
            network_enabled=False,
        )
        return policy
