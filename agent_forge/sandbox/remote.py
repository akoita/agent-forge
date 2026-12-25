"""Run the agent's commands on a remote machine, such as a microVM (#294, ADR-047).

:class:`RemoteSandbox` turns any :class:`~agent_forge.sandbox.remote_provider.RemoteSandboxProvider`
into a :class:`~agent_forge.sandbox.base.Sandbox`:

1. ``start`` asks the provider for a machine with the network rules of the
   session's mode, uploads the project and runs ``setup_command``.
2. Commands, files and terminal sessions run on that machine.
3. ``stop`` downloads the project, checks every entry
   (:mod:`agent_forge.sandbox.remote_sync`), writes the changes to the host
   folder and deletes the machine.

The provider's key stays on the host, and the machine's environment goes
through :func:`~agent_forge.sandbox.base.sanitize_sandbox_env`.
"""

from __future__ import annotations

import asyncio
import math
import shlex
from dataclasses import replace
from importlib.metadata import entry_points
from pathlib import Path
from typing import TYPE_CHECKING, Final

import structlog

from agent_forge.llm.errors import SandboxStartupError
from agent_forge.sandbox.base import (
    ExecResult,
    Sandbox,
    SandboxConfig,
    SandboxState,
    sanitize_sandbox_env,
)
from agent_forge.sandbox.egress_proxy import validate_egress_domain
from agent_forge.sandbox.exec_kill import EXEC_ID_VAR, kill_script, new_exec_id
from agent_forge.sandbox.limits import parse_memory
from agent_forge.sandbox.network_policy import EgressPolicy, resolve_egress_policy
from agent_forge.sandbox.output_stream import TIMEOUT_EXIT_CODE, current_sink
from agent_forge.sandbox.remote_provider import (
    RemoteEgress,
    RemoteMachine,
    RemoteMachineSpec,
    RemoteSandboxProvider,
)
from agent_forge.sandbox.remote_sessions import RemoteSessionManager
from agent_forge.sandbox.remote_sync import (
    MAX_ARCHIVE_BYTES,
    SyncReport,
    WorkspaceSyncError,
    apply_workspace_archive,
    pack_workspace,
)
from agent_forge.sandbox.sessions import SessionLimits

if TYPE_CHECKING:
    from collections.abc import Sequence

    from agent_forge.sandbox.sessions import SessionSnapshot

logger = structlog.get_logger(__name__)

#: Entry-point group for third-party remote sandbox providers.
PROVIDER_ENTRY_POINT_GROUP: Final = "agent_forge.remote_sandbox_providers"
_BUILTIN_PROVIDERS: Final[dict[str, str]] = {
    "e2b": "agent_forge.sandbox.providers.e2b:E2BProvider",
}
_UPLOAD_PATH: Final = "/tmp/agent-forge-workspace-in.tgz"  # noqa: S108 - path on the remote machine
_DOWNLOAD_PATH: Final = "/tmp/agent-forge-workspace-out.tgz"  # noqa: S108 - path on the remote machine
_TRANSFER_TIMEOUT_SECONDS: Final = 600
_END_EXEC_SECONDS: Final = 5


def remote_provider_names() -> list[str]:
    """Names accepted by ``sandbox.remote_provider``: built-in and installed."""
    names = set(_BUILTIN_PROVIDERS)
    names.update(ep.name for ep in entry_points(group=PROVIDER_ENTRY_POINT_GROUP))
    return sorted(names)


def load_remote_provider(name: str) -> RemoteSandboxProvider:
    """Create the provider called *name*.

    Raises:
        SandboxStartupError: No provider is configured, the name is unknown, or
            the provider's package is not installed.
    """
    cleaned = name.strip().lower()
    if not cleaned:
        msg = (
            "The remote sandbox needs a provider: set sandbox.remote_provider "
            f"(one of: {', '.join(remote_provider_names())})."
        )
        raise SandboxStartupError(msg)
    target = _BUILTIN_PROVIDERS.get(cleaned)
    try:
        if target is not None:
            module_name, _, attr = target.partition(":")
            module = __import__(module_name, fromlist=[attr])
            factory = getattr(module, attr)
        else:
            matches = [
                ep for ep in entry_points(group=PROVIDER_ENTRY_POINT_GROUP) if ep.name == cleaned
            ]
            if not matches:
                msg = (
                    f"Unknown remote sandbox provider {name!r}; "
                    f"use one of: {', '.join(remote_provider_names())}"
                )
                raise SandboxStartupError(msg)
            factory = matches[0].load()
        provider = factory()
    except ImportError as exc:
        msg = f"The remote sandbox provider {cleaned!r} is not installed: {exc}"
        raise SandboxStartupError(msg) from exc
    if not isinstance(provider, RemoteSandboxProvider):
        msg = f"Remote sandbox provider {cleaned!r} does not implement RemoteSandboxProvider"
        raise SandboxStartupError(msg)
    return provider


def check_provider_options(provider: RemoteSandboxProvider, options: dict[str, str]) -> None:
    """Refuse ``sandbox.remote_options`` keys the provider does not declare.

    Raises:
        SandboxStartupError: A key is unknown to the provider.
    """
    unknown = sorted(set(options) - provider.option_names)
    if unknown:
        accepted = ", ".join(sorted(provider.option_names)) or "none"
        msg = (
            f"The {provider.name} provider does not accept sandbox.remote_options "
            f"{', '.join(unknown)} (accepted: {accepted})."
        )
        raise SandboxStartupError(msg)


def require_egress(provider: RemoteSandboxProvider, egress: RemoteEgress) -> None:
    """Refuse network rules the provider cannot enforce, before any machine starts.

    Raises:
        SandboxStartupError: The provider lacks the capability.
    """
    missing = provider.capabilities.refuses(egress)
    if missing:
        msg = (
            f"The {provider.name} remote sandbox provider cannot enforce {missing}; "
            'use network_mode = "off" or another provider.'
        )
        raise SandboxStartupError(msg)


def egress_for(policy: EgressPolicy | None) -> RemoteEgress:
    """The provider network rules that implement *policy*; ``None`` is no network."""
    if policy is None:
        return RemoteEgress()
    if policy.allow_any_public:
        return RemoteEgress(allow_public=True)
    return RemoteEgress(domains=policy.domains)


class RemoteSandbox(Sandbox):
    """A sandbox whose commands run on a machine a provider starts elsewhere."""

    #: Commands never write the project folder; a sync does, without protected paths.
    ends_commands = True
    read_only_paths = None

    def __init__(self, provider: RemoteSandboxProvider | None = None) -> None:
        self._provider = provider
        self._config = SandboxConfig(backend="remote")
        self._machine: RemoteMachine | None = None
        self._repo_path: str | None = None
        self._state = SandboxState.STOPPED
        self._egress_policy: EgressPolicy | None = None
        self._sessions: RemoteSessionManager | None = None
        self.last_sync: SyncReport | None = None

    @property
    def timeout_cap_seconds(self) -> int:
        """Effective command timeout cap exposed to tools."""
        return self._config.timeout_seconds

    @property
    def session_duration_cap_seconds(self) -> int:
        """Lifetime cap for background terminal sessions exposed to tools."""
        return self._config.session_duration_cap_seconds

    # -- lifecycle ---------------------------------------------------------

    async def start(self, repo_path: str, config: SandboxConfig | None = None) -> None:
        """Start a machine, upload the project and run ``setup_command``."""
        if self._state == SandboxState.RUNNING:
            msg = "Sandbox is already running"
            raise RuntimeError(msg)
        cfg = config or SandboxConfig(backend="remote")
        repo = str(Path(repo_path).resolve())
        memory_bytes = self._validate(cfg)
        policy = self._startup_policy(cfg, repo)
        provider = self._provider or load_remote_provider(cfg.remote_provider)
        check_provider_options(provider, cfg.remote_options)
        # setup_command may install dependencies: registries unless the session allows more.
        setup_policy = policy
        if (
            cfg.setup_command.strip()
            and policy is None
            and provider.capabilities.live_egress
            and provider.capabilities.domain_allowlist
        ):
            setup_policy = resolve_egress_policy(
                "registries", network_enabled=False, allowed_egress_domains=[], repo_path=repo
            )
        require_egress(provider, egress_for(policy))
        require_egress(provider, egress_for(setup_policy))
        spec = RemoteMachineSpec(
            template=cfg.remote_template,
            cpu_count=max(1, math.ceil(cfg.cpu_limit)),
            memory_mb=max(1, memory_bytes // (1024 * 1024)),
            lifetime_seconds=cfg.remote_lifetime_seconds,
            env=sanitize_sandbox_env(cfg.env_vars),
            egress=egress_for(setup_policy),
            labels={"agent-forge": "sandbox"},
            options=dict(cfg.remote_options),
        )
        archive = pack_workspace(repo)
        machine = await provider.create(spec)
        self._machine = machine
        self._config = replace(cfg, backend="remote")
        try:
            await self._upload(machine, archive, cfg.workspace_path)
            if cfg.setup_command.strip():
                await self._run_setup(machine, cfg)
            if setup_policy != policy:
                await machine.set_egress(egress_for(policy))
        except BaseException:
            self._machine = None
            await machine.destroy()
            raise
        self._egress_policy = policy
        self._repo_path = repo
        self._provider = provider
        self._sessions = RemoteSessionManager(
            machine,
            cwd=cfg.workspace_path,
            limits=SessionLimits(default_max_duration_seconds=cfg.session_duration_cap_seconds),
        )
        self._state = SandboxState.RUNNING
        logger.info(
            "sandbox_started",
            backend="remote",
            provider=provider.name,
            machine=machine.machine_id,
            network=policy.describe() if policy is not None else "off",
        )

    @staticmethod
    def _validate(cfg: SandboxConfig) -> int:
        """Refuse settings a remote machine cannot honour; return the memory cap in bytes."""
        try:
            memory = parse_memory(cfg.memory_limit)
        except ValueError as exc:
            raise SandboxStartupError(str(exc)) from exc
        if cfg.published_ports:
            msg = "The remote sandbox cannot publish ports to this machine; remove published_ports."
            raise SandboxStartupError(msg)
        if cfg.extra_ro_binds:
            msg = "The remote sandbox cannot mount host folders; remove extra_ro_binds."
            raise SandboxStartupError(msg)
        if cfg.remote_lifetime_seconds <= 0:
            msg = "sandbox.remote_lifetime_seconds must be positive."
            raise SandboxStartupError(msg)
        if not cfg.workspace_path.startswith("/"):
            msg = "The remote workspace path must be absolute."
            raise SandboxStartupError(msg)
        for domain in cfg.allowed_egress_domains:
            try:
                validate_egress_domain(domain)
            except ValueError as exc:
                raise SandboxStartupError(str(exc)) from exc
        return memory

    @staticmethod
    def _startup_policy(cfg: SandboxConfig, repo_path: str) -> EgressPolicy | None:
        try:
            policy = resolve_egress_policy(
                cfg.network_mode,
                network_enabled=cfg.network_enabled,
                allowed_egress_domains=cfg.allowed_egress_domains,
                repo_path=repo_path,
            )
        except ValueError as exc:
            raise SandboxStartupError(str(exc)) from exc
        if policy is None and cfg.network_enabled:
            # The legacy open network still blocks private ranges here.
            return resolve_egress_policy(
                "open", network_enabled=False, allowed_egress_domains=[], repo_path=repo_path
            )
        return policy

    @staticmethod
    async def _upload(machine: RemoteMachine, archive: bytes, workspace: str) -> None:
        owner = await machine.run("id -un", timeout_seconds=30)
        user = owner.stdout.strip()
        if owner.exit_code != 0 or not user:
            msg = f"Cannot read the remote machine's user: {owner.stderr.strip()}"
            raise SandboxStartupError(msg)
        ws = shlex.quote(workspace)
        made = await machine.run(
            f"install -d -o {shlex.quote(user)} {ws}", timeout_seconds=30, as_root=True
        )
        if made.exit_code != 0:
            msg = f"Cannot create {workspace} on the remote machine: {made.stderr.strip()}"
            raise SandboxStartupError(msg)
        await machine.write_bytes(_UPLOAD_PATH, archive)
        unpacked = await machine.run(
            f"tar -xzf {_UPLOAD_PATH} -C {ws} && rm -f {_UPLOAD_PATH}",
            timeout_seconds=_TRANSFER_TIMEOUT_SECONDS,
        )
        if unpacked.exit_code != 0:
            msg = f"Cannot unpack the project on the remote machine: {unpacked.stderr.strip()}"
            raise SandboxStartupError(msg)

    @staticmethod
    async def _run_setup(machine: RemoteMachine, cfg: SandboxConfig) -> None:
        result = await machine.run(
            cfg.setup_command,
            timeout_seconds=cfg.setup_timeout_seconds,
            cwd=cfg.workspace_path,
        )
        if result.exit_code != 0:
            detail = (result.stderr or result.stdout).strip()
            msg = f"Sandbox setup_command failed (exit {result.exit_code}): {detail}"
            raise SandboxStartupError(msg)

    async def stop(self) -> None:
        """Bring the project's changes back, then delete the machine.

        Raises:
            WorkspaceSyncError: The changes could not come back. The host folder
                is unchanged and the machine is deleted anyway.
        """
        machine, self._machine = self._machine, None
        repo, self._repo_path = self._repo_path, None
        self._state = SandboxState.STOPPED
        self._egress_policy = None
        if machine is None:
            return
        failure: WorkspaceSyncError | None = None
        try:
            if self._sessions is not None:
                await self._sessions.close_all()
            if repo is not None:
                data = await self._download(machine)
                self.last_sync = apply_workspace_archive(repo, data)
                logger.info(
                    "sandbox_workspace_synced",
                    backend="remote",
                    written=len(self.last_sync.written),
                    deleted=len(self.last_sync.deleted),
                    skipped=len(self.last_sync.skipped),
                )
        except WorkspaceSyncError as exc:
            failure = exc
        except Exception as exc:  # noqa: BLE001 - any provider failure loses the changes
            failure = WorkspaceSyncError(f"Cannot download the project from the machine: {exc}")
        finally:
            self._sessions = None
            await machine.destroy()
            logger.info("sandbox_stopped", backend="remote", machine=machine.machine_id)
        if failure is not None:
            logger.warning("sandbox_workspace_sync_failed", backend="remote", error=str(failure))
            raise failure

    async def _download(self, machine: RemoteMachine) -> bytes:
        ws = shlex.quote(self._config.workspace_path)
        # Root reads every file the agent left; tar stores links without following them.
        packed = await machine.run(
            f"tar -czf {_DOWNLOAD_PATH} --exclude=./.git -C {ws} . ; rc=$?; "
            f"[ $rc -le 1 ] && stat -c %s {_DOWNLOAD_PATH}",
            timeout_seconds=_TRANSFER_TIMEOUT_SECONDS,
            as_root=True,
        )
        size_text = packed.stdout.strip().splitlines()[-1:] if packed.stdout.strip() else []
        if packed.exit_code != 0 or not size_text or not size_text[0].isdigit():
            msg = f"Cannot pack the project on the remote machine: {packed.stderr.strip()}"
            raise WorkspaceSyncError(msg)
        if int(size_text[0]) > MAX_ARCHIVE_BYTES:
            msg = "The project on the remote machine is too large to bring back."
            raise WorkspaceSyncError(msg)
        return await machine.read_bytes(_DOWNLOAD_PATH)

    async def is_alive(self) -> bool:
        """Whether the machine still runs."""
        if self._state != SandboxState.RUNNING or self._machine is None:
            return False
        return await self._machine.is_alive()

    def _require_machine(self) -> RemoteMachine:
        if self._state != SandboxState.RUNNING or self._machine is None:
            msg = "Sandbox is not running. Call start() first."
            raise RuntimeError(msg)
        return self._machine

    # -- commands and files ------------------------------------------------

    async def exec(self, command: str, *, timeout_seconds: int = 30) -> ExecResult:
        """Run *command* on the machine in the workspace."""
        machine = self._require_machine()
        exec_id = new_exec_id()
        try:
            result = await machine.run(
                command,
                timeout_seconds=timeout_seconds,
                env={EXEC_ID_VAR: exec_id},
                cwd=self._config.workspace_path,
                on_output=current_sink(),
            )
        except asyncio.CancelledError:
            await self._end_exec(machine, exec_id)
            raise
        if result.exit_code == TIMEOUT_EXIT_CODE:
            await self._end_exec(machine, exec_id)
        return result

    async def _end_exec(self, machine: RemoteMachine, exec_id: str) -> None:
        """Kill what a stopped command left running: providers only close its stream."""
        try:
            await machine.run(kill_script(exec_id), timeout_seconds=_END_EXEC_SECONDS)
        except Exception as exc:  # noqa: BLE001 — the stop must reach the caller either way
            logger.warning("sandbox_exec_kill_failed", error=str(exc))

    async def read_file(self, path: str) -> str:
        """Read a file from the machine."""
        data = await self._require_machine().read_bytes(path)
        return data.decode("utf-8", errors="replace")

    async def write_file(self, path: str, content: str) -> None:
        """Write a file on the machine, creating parent folders."""
        await self._require_machine().write_bytes(path, content.encode("utf-8"))

    # -- sessions ----------------------------------------------------------

    def _require_sessions(self) -> RemoteSessionManager:
        self._require_machine()
        provider = self._provider
        if provider is None or not provider.capabilities.background_processes:
            name = provider.name if provider is not None else "remote"
            msg = f"The {name} provider does not support background terminal sessions."
            raise NotImplementedError(msg)
        assert self._sessions is not None  # noqa: S101
        return self._sessions

    async def start_session(
        self,
        command: str,
        *,
        pty: bool = True,
        max_duration_seconds: int | None = None,
        wait_seconds: float = 0.5,
        max_bytes: int = 32 * 1024,
    ) -> SessionSnapshot:
        """Start a background session on the machine."""
        return await self._require_sessions().start(
            command,
            pty=pty,
            max_duration_seconds=max_duration_seconds,
            wait_seconds=wait_seconds,
            max_bytes=max_bytes,
        )

    async def poll_session(
        self,
        session_id: str,
        *,
        wait_seconds: float = 0.5,
        offset: int | None = None,
        max_bytes: int = 32 * 1024,
    ) -> SessionSnapshot:
        """Return a session's new output."""
        return await self._require_sessions().poll(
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
        """Send input to a running session."""
        return await self._require_sessions().write(
            session_id, data, wait_seconds=wait_seconds, max_bytes=max_bytes
        )

    async def cancel_session(self, session_id: str) -> SessionSnapshot:
        """Kill a session."""
        return await self._require_sessions().cancel(session_id)

    async def list_sessions(self) -> list[SessionSnapshot]:
        """Snapshots of this sandbox's sessions."""
        return [] if self._sessions is None else await self._sessions.list()

    async def close_all_sessions(self) -> None:
        """Kill every session."""
        if self._sessions is not None:
            await self._sessions.close_all()

    # -- network -----------------------------------------------------------

    def describe(self) -> dict[str, str]:
        """The provider and machine that run commands."""
        provider = self._provider
        label = provider.label if provider is not None and provider.label else ""
        info = {"backend": "remote", "label": label or "Remote sandbox"}
        if provider is not None:
            info["provider"] = provider.name
            if not provider.capabilities.sizing:
                info["limits"] = "machine size set by the provider's template"
        if self._machine is not None:
            info["machine"] = self._machine.machine_id
        return info

    @property
    def network_mode(self) -> str:
        """The network mode in force."""
        policy = self._egress_policy
        return policy.mode if policy is not None else "off"

    def network_status(self) -> dict[str, object]:
        """Mode and reachable hosts; the provider keeps no request counts."""
        policy = self._egress_policy
        if policy is None:
            return {"mode": "off", "hosts": [], "requests": 0, "blocked": []}
        return {
            "mode": policy.mode,
            "hosts": ["any public host"] if policy.allow_any_public else list(policy.domains),
            "requests": 0,
            "blocked": [],
        }

    @property
    def supports_network_modes(self) -> bool:
        """Whether the provider changes a running machine's network rules."""
        provider = self._provider
        return provider is not None and provider.capabilities.live_egress

    async def set_network_mode(
        self, mode: str, *, extra_domains: Sequence[str] = ()
    ) -> EgressPolicy | None:
        """Apply a new network mode on the machine.

        Raises:
            ValueError: For an unknown mode or invalid domains.
            RuntimeError: If the sandbox is not running.
        """
        machine = self._require_machine()
        assert self._repo_path is not None  # noqa: S101
        assert self._provider is not None  # noqa: S101
        if not self._provider.capabilities.live_egress:
            msg = f"The {self._provider.name} provider cannot change a running machine's network."
            raise NotImplementedError(msg)
        policy = resolve_egress_policy(
            mode,
            network_enabled=False,
            allowed_egress_domains=list(extra_domains),
            repo_path=self._repo_path,
        )
        egress = egress_for(policy)
        missing = self._provider.capabilities.refuses(egress)
        if missing:
            msg = f"The {self._provider.name} provider cannot enforce {missing}."
            raise ValueError(msg)
        await machine.set_egress(egress)
        self._egress_policy = policy
        self._config = replace(
            self._config,
            network_mode=policy.mode if policy is not None else "off",
            allowed_egress_domains=list(extra_domains),
            network_enabled=False,
        )
        return policy
