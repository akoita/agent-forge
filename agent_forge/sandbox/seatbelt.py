"""macOS Seatbelt sandbox (#480, ADR-039).

Every command runs under ``sandbox-exec`` with a profile generated per command
(:mod:`agent_forge.sandbox.seatbelt_profile`). macOS cannot remount folders, so
the agent works on the project's real path: :attr:`workspace_root` is the
resolved project folder, not ``/workspace``.

What the profile enforces:

- reads: system paths, toolchain folders, the project and a per-session temp
  folder; the rest of the home folder is not readable;
- writes: the project, minus protected paths, and the temp folder;
- network: none, or only the host egress proxy's loopback port, so every
  RFC-008 network mode goes through the proxy policy;
- listening: off, except on ``published_ports`` or after the user allows local
  servers (#500). Seatbelt cannot keep a server on loopback, so a server that
  binds ``0.0.0.0`` would be reachable from the network.

Limits: ``ulimit -u`` caps new processes and core dumps are off. macOS ignores
``RLIMIT_AS`` and has no process-tree memory limit, so a watchdog samples each
command's memory and kills it over ``memory_limit``
(:mod:`agent_forge.sandbox.memory_watchdog`). The command timeout still applies.
"""

from __future__ import annotations

import asyncio
import contextlib
import ipaddress
import os
import platform
import secrets
import shlex
import shutil
import signal
import subprocess
import tempfile
from dataclasses import replace
from pathlib import Path
from typing import TYPE_CHECKING, Final

from agent_forge.host_programs import sandbox_can_write, sandbox_path
from agent_forge.linked_folders import linked_folders, remember_linked_folders
from agent_forge.llm.errors import SandboxStartupError
from agent_forge.observability import get_logger
from agent_forge.sandbox import live_workspaces
from agent_forge.sandbox.backend_mixins import (
    LiveEgressMixin,
    LiveRecordMixin,
    SessionDelegateMixin,
)
from agent_forge.sandbox.base import (
    GIT_METADATA_PATHS,
    PROTECTED_WORKSPACE_PATHS,
    WORKSPACE_CLEAN_ENV,
    ExecResult,
    Sandbox,
    SandboxConfig,
    SandboxState,
    linked_worktree_git_dir,
    parse_published_port,
    pinned_git_marker,
    pinned_parents,
    sanitize_sandbox_env,
    validate_ro_bind_path,
)
from agent_forge.sandbox.bwrap import _USER_TOOLCHAIN_SUBDIRS, _read_streaming
from agent_forge.sandbox.egress_proxy import (
    EgressProxyServer,
    build_proxy_env_vars,
    validate_egress_domain,
)
from agent_forge.sandbox.host_cache_view import link_tool_folders
from agent_forge.sandbox.limits import parse_memory
from agent_forge.sandbox.memory_watchdog import (
    SAMPLE_INTERVAL_SECONDS,
    MemorySampler,
    MemoryTrip,
    default_sampler,
    process_tree,
    watch_memory,
)
from agent_forge.sandbox.network_policy import EgressPolicy, resolve_egress_policy
from agent_forge.sandbox.output_stream import current_sink
from agent_forge.sandbox.ports import PortStream, TcpPortStream, pump
from agent_forge.sandbox.private_files import private_files_in
from agent_forge.sandbox.protected_links import follow
from agent_forge.sandbox.seatbelt_profile import SANDBOX_EXEC, SeatbeltPolicy, sandbox_exec_argv
from agent_forge.sandbox.sessions import LocalPtySessionManager, SessionLimits, SessionSnapshot

if TYPE_CHECKING:
    from collections.abc import Sequence

logger = get_logger("sandbox")

#: New processes a sandbox may start on top of the user's current count.
PROCESS_BUDGET: Final[int] = 256
LIMITS_DESCRIPTION: Final[str] = (
    f"processes capped at {PROCESS_BUDGET} new per command (ulimit -u); "
    f"memory capped by a watchdog sampling every {int(SAMPLE_INTERVAL_SECONDS * 1000)} ms"
)
_NO_WATCHDOG_DESCRIPTION: Final[str] = (
    f"processes capped at {PROCESS_BUDGET} new per command (ulimit -u); "
    "memory not capped (libproc unavailable)"
)
_SYSTEM_TOOLCHAIN_DIRS: Final[tuple[str, ...]] = ("/opt/homebrew", "/usr/local", "/nix")


class SeatbeltSandbox(SessionDelegateMixin, LiveEgressMixin, LiveRecordMixin, Sandbox):
    """``sandbox-exec`` sandbox for macOS, with the agent on the real project path."""

    def __init__(self, *, sampler: MemorySampler | None = None) -> None:
        self.read_only_paths = None
        self._config = SandboxConfig(backend="seatbelt")
        self._sampler = sampler if sampler is not None else default_sampler()
        self._memory_limit = 0
        self._session_watchers: dict[str, asyncio.Task[None]] = {}
        self._state = SandboxState.IDLE
        self._repo_path: str | None = None
        self._temp_dir: str | None = None
        self._egress_proxy: EgressProxyServer | None = None
        self._egress_policy: EgressPolicy | None = None
        self._active_processes: set[asyncio.subprocess.Process] = set()
        self._sessions: LocalPtySessionManager | None = None
        self._port_servers: list[asyncio.Server] = []

    # -- lifecycle ---------------------------------------------------------

    @property
    def state(self) -> SandboxState:
        """Current lifecycle state."""
        return self._state

    @property
    def timeout_cap_seconds(self) -> int:
        """Effective command timeout cap exposed to tools."""
        return self._config.timeout_seconds

    @property
    def session_duration_cap_seconds(self) -> int:
        """Lifetime cap for background terminal sessions exposed to tools."""
        return self._config.session_duration_cap_seconds

    @property
    def host_workspace_path(self) -> str | None:
        """The project folder while running; commands see it at the same path."""
        return self._repo_path

    async def start(self, repo_path: str, config: SandboxConfig | None = None) -> None:
        """Check Seatbelt, resolve the project path and open the egress proxy if needed."""
        if self._state == SandboxState.RUNNING:
            msg = "Sandbox is already running"
            raise RuntimeError(msg)
        sandbox_can_write(repo_path)
        remember_linked_folders(repo_path)
        if platform.system() != "Darwin" or not Path(SANDBOX_EXEC).exists():
            msg = "The Seatbelt sandbox needs macOS with /usr/bin/sandbox-exec."
            raise SandboxStartupError(msg)

        cfg = config or SandboxConfig(backend="seatbelt")
        self._validate(cfg)
        self._memory_limit = parse_memory(cfg.memory_limit)
        repo = str(Path(repo_path).resolve())
        # The agent works on the real path: macOS cannot remount it at /workspace.
        self._config = replace(cfg, backend="seatbelt", workspace_path=repo)
        self._repo_path = repo
        self._live_token = live_workspaces.register(repo)
        self._temp_dir = str(Path(tempfile.mkdtemp(prefix="agent-forge-sb-")).resolve())
        try:
            if cfg.mount_host_toolchains:
                # Commands get this folder as $HOME, where launchers look up versions.
                await asyncio.to_thread(link_tool_folders, Path(self._temp_dir))
            if cfg.setup_command.strip():
                await self._run_setup(cfg)
            policy = self._startup_policy(cfg, repo)
            if policy is not None:
                await self._open_egress(policy)
            await self._start_port_relays(cfg)
        except BaseException:
            await self._stop_port_relays()
            await self._stop_egress_proxy()
            self._cleanup_temp()
            self._forget_live()
            self._repo_path = None
            self._state = SandboxState.STOPPED
            raise
        self._sessions = LocalPtySessionManager(
            limits=SessionLimits(default_max_duration_seconds=cfg.session_duration_cap_seconds)
        )
        self._state = SandboxState.RUNNING
        logger.info("sandbox_started", backend="seatbelt", repo_path=repo)

    @staticmethod
    def _validate(cfg: SandboxConfig) -> None:
        try:
            parse_memory(cfg.memory_limit)
        except ValueError as exc:
            raise SandboxStartupError(str(exc)) from exc
        _validate_published_ports(cfg)
        for raw_bind in cfg.extra_ro_binds:
            try:
                validate_ro_bind_path(raw_bind)
            except ValueError as exc:
                raise SandboxStartupError(str(exc)) from exc
        for domain in cfg.allowed_egress_domains:
            try:
                validate_egress_domain(domain)
            except ValueError as exc:
                raise SandboxStartupError(str(exc)) from exc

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
            return resolve_egress_policy(
                "open", network_enabled=False, allowed_egress_domains=[], repo_path=repo_path
            )
        return policy

    async def _run_setup(self, cfg: SandboxConfig) -> None:
        """Run ``setup_command`` through the proxy: the session's mode, else registries."""
        assert self._repo_path is not None  # noqa: S101
        setup_policy = self._startup_policy(cfg, self._repo_path) or resolve_egress_policy(
            "registries",
            network_enabled=False,
            allowed_egress_domains=[],
            repo_path=self._repo_path,
        )
        assert setup_policy is not None  # noqa: S101
        await self._open_egress(setup_policy)
        try:
            result = await self._run_command(
                cfg.setup_command, timeout_seconds=cfg.setup_timeout_seconds
            )
        finally:
            await self._stop_egress_proxy()
        if result.exit_code != 0:
            detail = (result.stderr or result.stdout).strip()
            msg = f"Sandbox setup_command failed (exit {result.exit_code}): {detail}"
            raise SandboxStartupError(msg)

    async def _open_egress(self, policy: EgressPolicy) -> None:
        try:
            proxy = EgressProxyServer(
                policy.domains,
                bind_host="127.0.0.1",
                advertise_host="127.0.0.1",
                auth_token=secrets.token_urlsafe(24),
                allow_any_public=policy.allow_any_public,
                allowed_ports=policy.ports,
                http_methods=policy.http_methods,
            )
            await proxy.start()
        except (OSError, ValueError) as exc:
            msg = f"Failed to start sandbox egress proxy: {exc}"
            raise SandboxStartupError(msg) from exc
        self._egress_proxy = proxy
        self._egress_policy = policy
        logger.info("sandbox_egress_policy", backend="seatbelt", policy=policy.describe())

    async def _start_port_relays(self, cfg: SandboxConfig) -> None:
        """Relay each published host port to the server's port on loopback.

        Commands run on the Mac's own network stack, so a server already
        listens on the host's loopback. A mapping to the same port needs no
        relay; another host port gets one, as on bubblewrap.
        """
        for spec in cfg.published_ports:
            mapping = parse_published_port(spec)
            if mapping.host_port == mapping.container_port:
                continue
            target = mapping.container_port

            async def _relay(
                reader: asyncio.StreamReader,
                writer: asyncio.StreamWriter,
                target: int = target,
            ) -> None:
                try:
                    stream = await self.open_port(target)
                except (OSError, RuntimeError):
                    writer.close()
                    return
                await asyncio.gather(
                    pump(reader, stream), pump(stream, writer), return_exceptions=True
                )
                with contextlib.suppress(Exception):
                    await stream.close()
                writer.close()

            try:
                server = await asyncio.start_server(
                    _relay, host=mapping.host_ip, port=mapping.host_port
                )
            except OSError as exc:
                msg = f"Cannot publish {spec!r}: {exc}"
                raise SandboxStartupError(msg) from exc
            self._port_servers.append(server)

    async def _stop_port_relays(self) -> None:
        servers, self._port_servers = self._port_servers, []
        for server in servers:
            server.close()

    async def _stop_egress_proxy(self) -> None:
        self._egress_policy = None
        if self._egress_proxy is not None:
            proxy, self._egress_proxy = self._egress_proxy, None
            await proxy.stop()

    def _cleanup_temp(self) -> None:
        if self._temp_dir is not None:
            shutil.rmtree(self._temp_dir, ignore_errors=True)
            self._temp_dir = None

    async def stop(self) -> None:
        """Kill child processes, stop the proxy and remove the temp folder."""
        await self.close_all_sessions()
        for process in list(self._active_processes):
            if process.returncode is None:
                with contextlib.suppress(ProcessLookupError):
                    process.kill()
                with contextlib.suppress(BaseException):
                    await process.communicate()
        self._active_processes.clear()
        await self._stop_port_relays()
        await self._stop_egress_proxy()
        self._cleanup_temp()
        self._forget_live()
        self._repo_path = None
        self._state = SandboxState.STOPPED
        logger.info("sandbox_stopped", backend="seatbelt")

    async def is_alive(self) -> bool:
        """Check if the sandbox has been started and not yet stopped."""
        return self._state == SandboxState.RUNNING and self._repo_path is not None

    def _ensure_running(self) -> None:
        if self._state != SandboxState.RUNNING or self._repo_path is None:
            msg = "Sandbox is not running. Call start() first."
            raise RuntimeError(msg)

    # -- commands ----------------------------------------------------------

    def _policy(self) -> SeatbeltPolicy:
        assert self._repo_path is not None  # noqa: S101
        assert self._temp_dir is not None  # noqa: S101
        repo = Path(self._repo_path)
        protected = [str(repo / rel) for rel in PROTECTED_WORKSPACE_PATHS if (repo / rel).exists()]
        if (repo / ".git").is_dir():
            # Protect git's own files even before they exist, so none can be planted.
            for rel in (".git/hooks", ".git/config", *GIT_METADATA_PATHS):
                if str(repo / rel) not in protected:
                    protected.append(str(repo / rel))
        # What a link at such a path leads to is protected with it.
        for rel in (*PROTECTED_WORKSPACE_PATHS, *GIT_METADATA_PATHS):
            found = follow(repo, rel)
            if found.linked and found.place and str(repo / found.place) not in protected:
                protected.append(str(repo / found.place))
        # So is the .git of each folder that holds another repository on record.
        protected.extend(
            str(repo / folder / ".git")
            for folder in linked_folders(repo)
            if (repo / folder).is_dir()
        )
        self._note_read_only(str(Path(path).relative_to(repo)) for path in protected)
        marker = pinned_git_marker(self._repo_path)
        parents = pinned_parents(
            self._repo_path, [(path, str(Path(path).relative_to(repo))) for path in protected]
        )
        proxy = self._egress_proxy
        read_paths = self._read_paths()
        return SeatbeltPolicy(
            workspace=self._repo_path,
            temp_dir=self._temp_dir,
            protected=tuple(protected),
            pinned=(*((marker[0],) if marker else ()), *(host for host, _ in parents)),
            read_paths=tuple(read_paths),
            hidden=tuple(str(path) for path in private_files_in(read_paths)),
            proxy_port=proxy.bound_port if proxy is not None else None,
            allow_loopback_listen=self._config.allow_local_servers,
            listen_ports=tuple(
                parse_published_port(spec).container_port for spec in self._config.published_ports
            ),
        )

    def _read_paths(self) -> list[str]:
        candidates: list[Path] = []
        if self._config.mount_host_toolchains:
            candidates.extend(Path(p) for p in _SYSTEM_TOOLCHAIN_DIRS)
            home = Path.home()
            candidates.extend(home / sub for sub in _USER_TOOLCHAIN_SUBDIRS)
        candidates.extend(Path(validate_ro_bind_path(p)) for p in self._config.extra_ro_binds)
        assert self._repo_path is not None  # noqa: S101
        git_dir = linked_worktree_git_dir(self._repo_path)
        if git_dir is not None:
            candidates.append(Path(git_dir))
        seen: set[str] = set()
        out: list[str] = []
        for path in candidates:
            if path.exists():
                resolved = str(path.resolve())
                if resolved not in seen:
                    seen.add(resolved)
                    out.append(resolved)
        return out

    def _env(self) -> dict[str, str]:
        assert self._temp_dir is not None  # noqa: S101
        env = {
            "PATH": sandbox_path("/usr/bin:/bin:/usr/sbin:/sbin"),
            "HOME": self._temp_dir,
            "TMPDIR": self._temp_dir,
            "XDG_CACHE_HOME": f"{self._temp_dir}/.cache",
            "LANG": os.environ.get("LANG", "en_US.UTF-8"),
            "TERM": "xterm-256color",
            **dict(WORKSPACE_CLEAN_ENV),
        }
        env.update(sanitize_sandbox_env(self._config.env_vars))
        if self._egress_proxy is not None and self._egress_proxy.bound_port is not None:
            env.update(build_proxy_env_vars(self._egress_proxy.proxy_url))
        return env

    def _argv(self, command: str) -> list[str]:
        budget = _user_process_count() + PROCESS_BUDGET
        # ulimit without -S/-H sets both limits, so the command cannot raise them.
        prelude = f"ulimit -u {budget} || exit 125\nulimit -c 0\n"
        return sandbox_exec_argv(self._policy(), ["/bin/bash", "-c", prelude + command])

    async def _run_command(self, command: str, *, timeout_seconds: int) -> ExecResult:
        assert self._repo_path is not None  # noqa: S101
        process = await asyncio.create_subprocess_exec(
            *self._argv(command),
            stdin=asyncio.subprocess.DEVNULL,
            stdout=asyncio.subprocess.PIPE,
            stderr=asyncio.subprocess.PIPE,
            cwd=self._repo_path,
            env=self._env(),
            start_new_session=True,
        )
        self._active_processes.add(process)
        watcher = self._watch(process.pid)
        sink = current_sink()
        try:
            stdout_raw, stderr_raw = await asyncio.wait_for(
                process.communicate() if sink is None else _read_streaming(process, sink),
                timeout=timeout_seconds,
            )
        except TimeoutError:
            await self._end_process(process)
            return ExecResult(124, "", f"Command timed out after {timeout_seconds}s")
        except asyncio.CancelledError:
            await self._end_process(process)
            raise
        finally:
            self._active_processes.discard(process)
            trip = await _stop_watcher(watcher)
        stdout = (stdout_raw or b"").decode("utf-8", errors="replace")
        stderr = (stderr_raw or b"").decode("utf-8", errors="replace")
        if trip is not None:
            stderr = f"{stderr.rstrip()}\n{trip.message()}".lstrip()
            return ExecResult(exit_code=137, stdout=stdout, stderr=stderr)
        return ExecResult(exit_code=process.returncode or 0, stdout=stdout, stderr=stderr)

    async def _end_process(self, process: asyncio.subprocess.Process) -> None:
        """Kill *process* with its descendants, and wait briefly for it to exit."""
        # Read the tree first: killed parents no longer lead to their children.
        tree = process_tree(self._sampler, process.pid) if self._sampler is not None else []
        _kill_group(process)
        for pid in tree:
            with contextlib.suppress(ProcessLookupError, PermissionError):
                os.kill(pid, signal.SIGKILL)
        with contextlib.suppress(TimeoutError, OSError, ValueError):
            await asyncio.wait_for(process.communicate(), timeout=5.0)

    def _watch(self, pid: int) -> asyncio.Task[MemoryTrip] | None:
        """Start the memory watchdog for a command whose group leader is *pid*."""
        if self._sampler is None or self._memory_limit <= 0:
            return None
        return asyncio.create_task(watch_memory(pid, self._memory_limit, self._sampler))

    async def exec(self, command: str, *, timeout_seconds: int = 30) -> ExecResult:
        """Run *command* under Seatbelt in the project folder."""
        self._ensure_running()
        return await self._run_command(command, timeout_seconds=timeout_seconds)

    async def read_file(self, path: str) -> str:
        """Read a file through the sandbox, so the profile decides."""
        result = await self.exec(f"cat {shlex.quote(path)}")
        if result.exit_code != 0:
            msg = f"File not found in sandbox: {path}"
            raise FileNotFoundError(msg)
        return result.stdout

    async def write_file(self, path: str, content: str) -> None:
        """Write a file through the sandbox, so the profile decides."""
        parent = os.path.dirname(path)
        if parent:
            made = await self.exec(f"mkdir -p {shlex.quote(parent)}")
            if made.exit_code != 0:
                msg = f"Failed to create parent directory: {parent} — {made.stderr}"
                raise OSError(msg)
        result = await self.exec(f"printf %s {shlex.quote(content)} > {shlex.quote(path)}")
        if result.exit_code != 0:
            msg = f"Failed to write file: {path} — {result.stderr}"
            raise OSError(msg)

    # -- network -----------------------------------------------------------

    def describe(self) -> dict[str, str]:
        """The OS sandbox and its limits on this machine."""
        return {
            "backend": "seatbelt",
            "label": "OS sandbox (Seatbelt)",
            "limits": LIMITS_DESCRIPTION if self._sampler is not None else _NO_WATCHDOG_DESCRIPTION,
        }

    @property
    def egress_policy(self) -> EgressPolicy | None:
        """The enforced egress policy while a proxy runs, else ``None``."""
        return self._egress_policy if self._egress_proxy is not None else None

    @property
    def network_mode(self) -> str:
        """The network mode in force: ``off`` or a proxied mode."""
        policy = self.egress_policy
        return policy.mode if policy is not None else "off"

    def network_status(self) -> dict[str, object]:
        """Mode, reachable hosts and proxy request counts of this sandbox."""
        policy, proxy = self.egress_policy, self._egress_proxy
        if policy is None or proxy is None:
            return {"mode": "off", "hosts": [], "requests": 0, "blocked": []}
        return {
            "mode": policy.mode,
            "hosts": ["any public host"] if policy.allow_any_public else list(policy.domains),
            "requests": len(proxy.allowed_requests),
            "blocked": sorted(set(proxy.blocked_requests)),
        }

    @property
    def supports_network_modes(self) -> bool:
        """Seatbelt sandboxes switch network modes live through the egress proxy."""
        return True

    async def set_network_mode(
        self, mode: str, *, extra_domains: Sequence[str] = ()
    ) -> EgressPolicy | None:
        """Change the network mode; new commands get a profile for the new proxy.

        Raises:
            ValueError: For an unknown mode or invalid domains.
            RuntimeError: If the sandbox is not running.
        """
        if self._repo_path is None:
            msg = "Sandbox is not running"
            raise RuntimeError(msg)
        return await self._switch_network_mode(mode, extra_domains)

    @property
    def local_servers_allowed(self) -> bool:
        """Whether servers may listen on any port (the user allowed local servers)."""
        return self._config.allow_local_servers

    def allow_local_servers(self) -> None:
        """Let new commands listen on any port, after the user agreed (#500)."""
        self._config = replace(self._config, allow_local_servers=True)
        logger.info("sandbox_local_servers_allowed", backend="seatbelt")

    async def open_port(self, port: int) -> PortStream:
        """Connect to a server the sandbox runs on the Mac's loopback."""
        if self._repo_path is None:
            msg = "Sandbox is not running"
            raise RuntimeError(msg)
        reader, writer = await asyncio.open_connection("127.0.0.1", port)
        return TcpPortStream(reader, writer)

    # -- sessions ----------------------------------------------------------

    async def start_session(
        self,
        command: str,
        *,
        pty: bool = True,
        max_duration_seconds: int | None = None,
        wait_seconds: float = 0.5,
        max_bytes: int = 32 * 1024,
    ) -> SessionSnapshot:
        """Start a resumable PTY or pipe session under Seatbelt."""
        self._ensure_running()
        assert self._sessions is not None  # noqa: S101
        snapshot = await self._sessions.start(
            self._argv(command),
            command_label=command,
            cwd=self._repo_path,
            env=self._env(),
            pty_enabled=pty,
            max_duration_seconds=max_duration_seconds,
            initial_wait_seconds=wait_seconds,
            max_bytes=max_bytes,
        )
        pid = self._sessions.process_ids_by_session().get(snapshot.session_id)
        if pid is not None:
            watcher = self._watch(pid)
            if watcher is not None:
                self._session_watchers[snapshot.session_id] = asyncio.create_task(
                    self._end_session_on_trip(snapshot.session_id, watcher)
                )
        return snapshot

    async def _end_session_on_trip(
        self, session_id: str, watcher: asyncio.Task[MemoryTrip]
    ) -> None:
        """Wait for the watchdog of a session; if it kills one, say so in its output."""
        try:
            trip = await watcher
        except asyncio.CancelledError:
            watcher.cancel()
            raise
        if self._sessions is not None:
            self._sessions.annotate(session_id, f"\r\n{trip.message()}\r\n")

    async def cancel_session(self, session_id: str) -> SessionSnapshot:
        """Terminate a session and its process group, and stop its memory watchdog."""
        self._ensure_running()
        watcher = self._session_watchers.pop(session_id, None)
        if watcher is not None:
            watcher.cancel()
        return await super().cancel_session(session_id)

    async def close_all_sessions(self) -> None:
        """Cancel and reap every session and its memory watchdog."""
        for task in self._session_watchers.values():
            task.cancel()
        self._session_watchers.clear()
        await super().close_all_sessions()


def _validate_published_ports(cfg: SandboxConfig) -> None:
    """Accept only loopback TCP ports, as the profile only allows loopback listening."""
    for spec in cfg.published_ports:
        try:
            mapping = parse_published_port(spec)
        except ValueError as exc:
            raise SandboxStartupError(str(exc)) from exc
        if mapping.protocol != "tcp":
            msg = f"The Seatbelt sandbox publishes TCP ports only, not {spec!r}."
            raise SandboxStartupError(msg)
        if not ipaddress.ip_address(mapping.host_ip).is_loopback:
            msg = (
                f"The Seatbelt sandbox publishes ports on loopback only, not {spec!r}: "
                "use 127.0.0.1."
            )
            raise SandboxStartupError(msg)
    if cfg.published_ports and not cfg.network_enabled:
        msg = "Publishing sandbox ports requires sandbox.network_enabled=True (--network)."
        raise SandboxStartupError(msg)


async def _stop_watcher(watcher: asyncio.Task[MemoryTrip] | None) -> MemoryTrip | None:
    """Stop a command's watchdog and return its trip, if it killed the command."""
    if watcher is None:
        return None
    if watcher.done():
        if watcher.cancelled():
            return None
        error = watcher.exception()
        if error is not None:
            logger.warning("memory_watchdog_failed", error=str(error))
            return None
        return watcher.result()
    watcher.cancel()
    with contextlib.suppress(asyncio.CancelledError):
        await watcher
    return None


def _kill_group(process: asyncio.subprocess.Process) -> None:
    with contextlib.suppress(ProcessLookupError, PermissionError):
        os.killpg(process.pid, 9)
    with contextlib.suppress(ProcessLookupError):
        process.kill()


def _user_process_count() -> int:
    """Processes the current user runs now; ``ulimit -u`` counts them all."""
    try:
        out = subprocess.run(  # noqa: S603 - fixed argv
            ["/bin/ps", "-U", str(os.getuid()), "-o", "pid="],
            capture_output=True,
            text=True,
            timeout=5,
            check=False,
        ).stdout
    except (OSError, subprocess.SubprocessError):
        return 1024
    return len(out.split())
