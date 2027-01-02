"""Bubblewrap-based sandbox implementation."""

from __future__ import annotations

import asyncio
import codecs
import contextlib
import os
import platform
import secrets
import shlex
import shutil
import signal
import tempfile
from dataclasses import dataclass
from pathlib import Path
from typing import TYPE_CHECKING, Final

from agent_forge.host_programs import (
    find_program,
    only_inside_project,
    sandbox_can_write,
    sandbox_path,
    why_missing,
)
from agent_forge.linked_folders import remember_linked_folders
from agent_forge.llm.errors import SandboxStartupError
from agent_forge.observability import get_logger
from agent_forge.sandbox import live_workspaces
from agent_forge.sandbox.backend_mixins import (
    LiveEgressMixin,
    LiveRecordMixin,
    SessionDelegateMixin,
)
from agent_forge.sandbox.base import (
    ExecResult,
    Sandbox,
    SandboxConfig,
    SandboxState,
    apply_sandbox_cache_env,
    create_setup_cache_dir,
    linked_worktree_git_dir,
    parse_published_port,
    parse_published_ports,
    pinned_git_marker,
    pinned_parents,
    protected_workspace_paths,
    refuse_disk_that_ignores_case,
    sanitize_sandbox_env,
    validate_ro_bind_path,
)
from agent_forge.sandbox.bwrap_netns import NamespaceHolder, nsenter_path
from agent_forge.sandbox.egress_proxy import (
    EgressProxyServer,
    build_proxy_env_vars,
    validate_egress_domain,
)
from agent_forge.sandbox.git_folders import ready_git_folders
from agent_forge.sandbox.host_cache_view import link_host_caches, link_tool_folders
from agent_forge.sandbox.jvm_env import (
    MAVEN_HOST_REPOSITORY,
    apply_maven_env,
    host_maven_repository,
    write_maven_settings,
)
from agent_forge.sandbox.launch_spec import LaunchSpec, Mount, to_bwrap_argv
from agent_forge.sandbox.limits import launch_env, limit_plan, limit_prefix, parse_memory
from agent_forge.sandbox.mount_check import REFUSED_EXIT_CODE, LaunchGate, refusal_message
from agent_forge.sandbox.network_policy import EgressPolicy, resolve_egress_policy
from agent_forge.sandbox.output_stream import OutputSink, current_sink
from agent_forge.sandbox.passwd_view import write_passwd_view
from agent_forge.sandbox.ports import (
    PortStream,
    TcpPortStream,
    descendants,
    host_listening_ports,
    pump,
)
from agent_forge.sandbox.private_files import private_files_in
from agent_forge.sandbox.seccomp import build_filter
from agent_forge.sandbox.sessions import LocalPtySessionManager, SessionLimits, SessionSnapshot

if TYPE_CHECKING:
    from collections.abc import Sequence

logger = get_logger("sandbox")

_READ_ONLY_DIRS: Final[tuple[str, ...]] = (
    "/bin",
    "/etc",
    "/lib",
    "/lib64",
    "/opt",
    "/sbin",
    "/usr",
)
#: The sandbox's $HOME without the writable cache (see ``apply_sandbox_cache_env``).
_OFFLINE_HOME: Final = "/tmp/home"  # noqa: S108
_SYSTEM_TOOLCHAIN_DIRS: Final[tuple[str, ...]] = ("/nix",)
_USER_TOOLCHAIN_SUBDIRS: Final[tuple[str, ...]] = (
    ".pyenv",
    ".nvm",
    ".fnm",
    ".volta",
    ".asdf",
    ".mise",
    ".local/share/mise",
    ".local/bin",
    ".cargo",
    # Only artifact caches: ~/.m2/settings.xml and ~/.gradle/gradle.properties
    # can hold credentials (#636, #665).
    MAVEN_HOST_REPOSITORY,
    ".gradle/caches/modules-2",
    ".gradle/wrapper/dists",
    ".rustup",
    ".go",
    "go",
    ".sdkman",
    ".jenv",
    ".rbenv",
    ".phpenv",
    ".dotnet",
    ".ghcup",
    ".cabal",
    ".stack",
    ".foundry",
    ".solcx",
    ".elixir",
    ".mix",
    ".opam",
    ".juliaup",
    ".deno",
    ".bun",
    ".zig",
    ".nimble",
    ".swiftly",
    "quicklisp",
    "miniconda3",
    "mambaforge",
    "anaconda3",
)


class BwrapSandbox(SessionDelegateMixin, LiveEgressMixin, LiveRecordMixin, Sandbox):
    """Bubblewrap-backed sandbox for fast, daemonless isolation on Linux.

    Each ``exec`` launches a fresh ``bwrap`` process over the same workspace
    mount. All of a sandbox's commands share one network namespace with only
    loopback (:class:`NamespaceHolder`); the egress proxy listens inside it and
    is the only way out (ADR-039). Every command also gets a seccomp filter,
    no capabilities, no nested user namespaces, and CPU, memory and process
    limits where the host allows them.
    """

    #: Each command has its own process namespace, which ends with it.
    ends_commands = True

    def __init__(self) -> None:
        self.read_only_paths = None
        self._config = SandboxConfig(backend="bwrap")
        self._state = SandboxState.IDLE
        self._repo_path: str | None = None
        self._setup_cache_dir: str | None = None
        self._cache_views: frozenset[str] | None = None
        self._home_dir: str | None = None
        self._passwd_path: str | None = None
        self._empty_file: str | None = None
        self._egress_proxy: EgressProxyServer | None = None
        self._egress_policy: EgressPolicy | None = None
        self._holder: NamespaceHolder | None = None
        self._nsenter_path: str | None = None
        self._seccomp: bytes = b""
        self._limit_prefix: list[str] = []
        self._launch_env: dict[str, str] = {}
        self._port_servers: list[asyncio.Server] = []
        # Looked up in start, once the project folder is known.
        self._bwrap_path: str | None = None
        self._active_processes: set[asyncio.subprocess.Process] = set()
        self._sessions: LocalPtySessionManager | None = None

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
        """Return the resolved host workspace path while running, if any."""
        return self._repo_path

    @staticmethod
    def _validate_start_config(cfg: SandboxConfig) -> None:
        if cfg.published_ports:
            try:
                parse_published_ports(cfg.published_ports)
            except ValueError as exc:
                raise SandboxStartupError(str(exc)) from exc
            if not cfg.network_enabled:
                msg = "Publishing sandbox ports requires sandbox.network_enabled=True (--network)."
                raise SandboxStartupError(msg)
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
        try:
            parse_memory(cfg.memory_limit)
        except ValueError as exc:
            raise SandboxStartupError(str(exc)) from exc

    @staticmethod
    def _startup_policy(cfg: SandboxConfig, repo_path: str) -> EgressPolicy | None:
        """The policy a new sandbox starts with.

        The legacy open network (``network_enabled`` with no mode) becomes the
        proxied ``open`` mode: any public host, never the host's loopback,
        private ranges or cloud metadata.
        """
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

    async def _open_egress(self, policy: EgressPolicy) -> None:
        """Serve the egress proxy from a socket inside the sandbox's namespace."""
        assert self._holder is not None  # noqa: S101
        try:
            sock = await self._holder.listen()
            proxy = EgressProxyServer(
                policy.domains,
                bind_host="127.0.0.1",
                advertise_host="127.0.0.1",
                auth_token=secrets.token_urlsafe(24),
                allow_any_public=policy.allow_any_public,
                allowed_ports=policy.ports,
                http_methods=policy.http_methods,
                listen_socket=sock,
            )
            await proxy.start()
        except (OSError, ValueError) as exc:
            msg = f"Failed to start sandbox egress proxy: {exc}"
            raise SandboxStartupError(msg) from exc
        self._egress_proxy = proxy
        self._egress_policy = policy
        logger.info("sandbox_egress_policy", backend="bwrap", policy=policy.describe())

    async def _stop_egress_proxy(self) -> None:
        self._egress_policy = None
        if self._egress_proxy is not None:
            proxy = self._egress_proxy
            self._egress_proxy = None
            await proxy.stop()

    async def _start_port_relays(self, cfg: SandboxConfig) -> None:
        """Relay published ports from the host's loopback into the namespace."""
        for spec in cfg.published_ports:
            mapping = parse_published_port(spec)
            target = mapping.container_port

            async def _relay(
                reader: asyncio.StreamReader,
                writer: asyncio.StreamWriter,
                target: int = target,
            ) -> None:
                try:
                    stream = await self.open_port(target)
                except (ConnectionError, OSError, NotImplementedError):
                    writer.close()
                    return
                await asyncio.gather(
                    pump(reader, stream), pump(stream, writer), return_exceptions=True
                )
                with contextlib.suppress(Exception):
                    await stream.close()
                writer.close()

            server = await asyncio.start_server(_relay, host="127.0.0.1", port=mapping.host_port)
            self._port_servers.append(server)

    async def _stop_port_relays(self) -> None:
        servers, self._port_servers = self._port_servers, []
        for server in servers:
            server.close()

    def _check_launcher_tools(self) -> None:
        """Refuse to start without ``bwrap`` and ``nsenter``."""
        for needed in ("bwrap", "nsenter"):
            if only_inside_project(needed):
                raise SandboxStartupError(why_missing(needed))
        if self._bwrap_path is None:
            msg = (
                "bubblewrap sandbox requires the 'bwrap' executable. Install it with your "
                "package manager (for example `sudo apt install bubblewrap` or "
                "`sudo dnf install bubblewrap`), or use --sandbox-backend docker."
            )
            raise SandboxStartupError(msg)
        self._nsenter_path = nsenter_path()
        if self._nsenter_path is None:
            msg = (
                "bubblewrap sandbox requires 'nsenter' from util-linux to share one network "
                "namespace between commands. Install util-linux, or use --sandbox-backend docker."
            )
            raise SandboxStartupError(msg)

    def _new_holder(self) -> NamespaceHolder:
        """The process that owns this sandbox's user and network namespace."""
        assert self._bwrap_path is not None  # noqa: S101
        return NamespaceHolder(self._bwrap_path)

    async def start(self, repo_path: str, config: SandboxConfig | None = None) -> None:
        """Validate availability and cache the sandbox configuration."""
        if self._state == SandboxState.RUNNING:
            msg = "Sandbox is already running"
            raise RuntimeError(msg)

        sandbox_can_write(repo_path)
        self._bwrap_path = find_program("bwrap")
        refuse_disk_that_ignores_case(repo_path)
        remember_linked_folders(repo_path)
        if platform.system() != "Linux":
            msg = "bubblewrap sandbox is only available on Linux"
            raise SandboxStartupError(msg)
        self._check_launcher_tools()
        try:
            self._seccomp = build_filter()
        except ValueError as exc:
            msg = f"{exc}. The bubblewrap sandbox will not run without its seccomp filter."
            raise SandboxStartupError(msg) from exc

        cfg = config or SandboxConfig(backend="bwrap")
        self._validate_start_config(cfg)
        self._config = cfg
        self._repo_path = str(Path(repo_path).resolve())
        self._live_token = live_workspaces.register(self._repo_path)
        self._setup_cache_dir = None
        self._cache_views = None
        self._home_dir = None
        self._passwd_path = None
        self._empty_file = None
        self._limit_prefix = limit_prefix(cpu_limit=cfg.cpu_limit, memory_limit=cfg.memory_limit)
        self._launch_env = launch_env() if self._limit_prefix else {}
        self._holder = self._new_holder()
        try:
            await self._holder.start()
            if cfg.setup_command.strip():
                await self._run_setup(cfg)
            policy = self._startup_policy(cfg, self._repo_path)
            if policy is not None:
                await self._open_egress(policy)
            await self._start_port_relays(cfg)
        except BaseException:
            await self._stop_port_relays()
            await self._stop_egress_proxy()
            await self._holder.stop()
            self._holder = None
            self._cleanup_setup_cache()
            self._forget_live()
            self._repo_path = None
            self._state = SandboxState.STOPPED
            raise

        self._sessions = LocalPtySessionManager(
            limits=SessionLimits(default_max_duration_seconds=cfg.session_duration_cap_seconds)
        )
        self._state = SandboxState.RUNNING
        logger.info(
            "sandbox_started",
            backend="bwrap",
            repo_path=self._repo_path,
            limits=limit_plan().describe(),
        )

    async def _run_setup(self, cfg: SandboxConfig) -> None:
        """Run ``setup_command`` with a writable cache, through the egress proxy.

        Setup uses the session's network mode; with the network off it gets
        the read-only package registries, as Docker setup does (#478). Either
        way it never reaches the host's loopback, LAN or cloud metadata.
        """
        assert self._repo_path is not None  # noqa: S101
        self._setup_cache_dir = create_setup_cache_dir()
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
                cfg.setup_command, timeout_seconds=cfg.setup_timeout_seconds, setup=True
            )
        finally:
            await self._stop_egress_proxy()
        if result.exit_code != 0:
            detail = (result.stderr or result.stdout).strip()
            msg = f"Sandbox setup_command failed (exit {result.exit_code}): {detail}"
            raise SandboxStartupError(msg)

    async def _run_command(
        self, command: str, *, timeout_seconds: int, setup: bool = False
    ) -> ExecResult:
        launch = self._prepare_launch(command, setup=setup)
        try:
            process = await asyncio.create_subprocess_exec(
                *launch.argv,
                stdin=asyncio.subprocess.DEVNULL,
                stdout=asyncio.subprocess.PIPE,
                stderr=asyncio.subprocess.PIPE,
                env=dict(self._launch_env),
                pass_fds=launch.pass_fds,
            )
        except BaseException:
            launch.abandon()
            raise
        finally:
            _close_all(launch.fds)
        launch.close_child_ends()
        # The command starts only once the sandbox's mounts are checked.
        admission = launch.admission()
        try:
            result = await self._collect(process, timeout_seconds=timeout_seconds)
        except BaseException:
            admission.cancel()
            raise
        problem = await admission
        if problem is not None:
            logger.warning("sandbox_launch_refused", backend="bwrap", reason=problem)
            return ExecResult(
                exit_code=REFUSED_EXIT_CODE, stdout="", stderr=refusal_message(problem)
            )
        return result

    def _prepare_launch(self, command: str, *, setup: bool = False) -> Launch:
        """The argv that runs *command*, the descriptors it inherits and its gate.

        The caller closes the descriptors once the child has started.
        Launchers other than bubblewrap override this (RFC-016).
        """
        assert self._repo_path is not None  # noqa: S101
        assert self._bwrap_path is not None  # noqa: S101
        read_fd = self._seccomp_fd()
        gate = LaunchGate()
        try:
            argv = self._build_bwrap_argv(command, seccomp_fd=read_fd, setup=setup, gate=gate)
        except BaseException:
            os.close(read_fd)
            gate.abandon()
            raise
        exact = tuple(self._config.git_folders.values())
        return Launch(argv, (read_fd,), gate, self._bwrap_path, self._repo_path, exact)

    def _seccomp_fd(self) -> int:
        """A pipe holding the seccomp filter; bwrap reads it once."""
        read_fd, write_fd = os.pipe()
        try:
            os.write(write_fd, self._seccomp)
        finally:
            os.close(write_fd)
        return read_fd

    async def _collect(
        self,
        process: asyncio.subprocess.Process,
        *,
        timeout_seconds: int,
    ) -> ExecResult:
        self._active_processes.add(process)

        sink = current_sink()
        try:
            stdout_raw, stderr_raw = await asyncio.wait_for(
                process.communicate() if sink is None else _read_streaming(process, sink),
                timeout=timeout_seconds,
            )
        except TimeoutError:
            await _kill_and_reap(process)
            return ExecResult(
                exit_code=124,
                stdout="",
                stderr=f"Command timed out after {timeout_seconds}s",
            )
        except asyncio.CancelledError:
            with contextlib.suppress(BaseException):
                await _kill_and_reap(process)
            raise
        finally:
            self._active_processes.discard(process)

        return ExecResult(
            exit_code=process.returncode or 0,
            stdout=(stdout_raw or b"").decode("utf-8", errors="replace"),
            stderr=(stderr_raw or b"").decode("utf-8", errors="replace"),
        )

    async def exec(
        self,
        command: str,
        *,
        timeout_seconds: int = 30,
    ) -> ExecResult:
        """Execute a command inside a fresh bubblewrap process."""
        self._ensure_running()
        return await self._run_command(command, timeout_seconds=timeout_seconds)

    async def read_file(self, path: str) -> str:
        """Read a file from the sandbox filesystem."""
        result = await self.exec(f"cat {shlex.quote(path)}")
        if result.exit_code != 0:
            msg = f"File not found in sandbox: {path}"
            raise FileNotFoundError(msg)
        return result.stdout

    async def write_file(self, path: str, content: str) -> None:
        """Write content to a file inside the sandbox."""
        quoted_path = shlex.quote(path)
        parent = os.path.dirname(path)
        if parent:
            mkdir_result = await self.exec(f"mkdir -p {shlex.quote(parent)}")
            if mkdir_result.exit_code != 0:
                msg = f"Failed to create parent directory: {parent} — {mkdir_result.stderr}"
                raise OSError(msg)

        escaped = shlex.quote(content)
        result = await self.exec(f"printf %s {escaped} > {quoted_path}")
        if result.exit_code != 0:
            msg = f"Failed to write file: {path} — {result.stderr}"
            raise OSError(msg)

    def _cleanup_setup_cache(self) -> None:
        if self._setup_cache_dir is not None:
            shutil.rmtree(self._setup_cache_dir, ignore_errors=True)
            self._setup_cache_dir = None
        if self._home_dir is not None:
            shutil.rmtree(self._home_dir, ignore_errors=True)
            self._home_dir = None
        if self._passwd_path is not None:
            Path(self._passwd_path).unlink(missing_ok=True)
            self._passwd_path = None
        if self._empty_file is not None:
            Path(self._empty_file).unlink(missing_ok=True)
            self._empty_file = None
        self._cache_views = None

    async def stop(self) -> None:
        """Kill active child processes and reset the logical sandbox state."""
        await self.close_all_sessions()
        for process in list(self._active_processes):
            if process.returncode is None:
                with contextlib.suppress(ProcessLookupError):
                    process.kill()
                with contextlib.suppress(BaseException):
                    await process.communicate()
        self._active_processes.clear()
        self._forget_live()
        self._repo_path = None
        await self._stop_port_relays()
        await self._stop_egress_proxy()
        if self._holder is not None:
            await self._holder.stop()
            self._holder = None
        self._cleanup_setup_cache()
        self._state = SandboxState.STOPPED
        logger.info("sandbox_stopped", backend="bwrap")

    async def listening_ports(self) -> set[int]:
        """Ports that background sessions in this sandbox listen on."""
        if self._sessions is None:
            return set()
        pids = self._sessions.process_ids()
        return await asyncio.to_thread(host_listening_ports, pids)

    async def stop_listener(self, port: int) -> bool:
        """Cancel the background session whose process tree listens on *port*."""
        if self._sessions is None:
            return False
        for session_id, pid in self._sessions.process_ids_by_session().items():
            ports = await asyncio.to_thread(host_listening_ports, [pid])
            if port in ports:
                await self.cancel_session(session_id)
                return True
        return False

    async def open_port(self, port: int) -> PortStream:
        """Connect to *port* inside the sandbox's namespace; works with the network off."""
        if self._holder is None:
            msg = "Sandbox is not running"
            raise RuntimeError(msg)
        if port not in await self.listening_ports():
            msg = f"No server in this sandbox listens on port {port}"
            raise ConnectionError(msg)
        sock = await self._holder.connect(port)
        reader, writer = await asyncio.open_connection(sock=sock)
        return TcpPortStream(reader, writer)

    def describe(self) -> dict[str, str]:
        """The OS sandbox and how its limits are enforced on this machine."""
        return {
            "backend": "bwrap",
            "label": "OS sandbox (bubblewrap)",
            "limits": limit_plan().describe(),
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
        policy = self.egress_policy
        proxy = self._egress_proxy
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
        """bwrap sandboxes switch network modes live through the egress proxy."""
        return True

    async def set_network_mode(
        self, mode: str, *, extra_domains: Sequence[str] = ()
    ) -> EgressPolicy | None:
        """Change the running sandbox's network mode without restarting it.

        New commands get the new proxy variables; background sessions started
        earlier keep theirs, and lose the network when the mode is ``off``.

        Raises:
            ValueError: For an unknown mode or invalid domains.
            RuntimeError: If the sandbox is not running.
        """
        if self._holder is None or self._repo_path is None:
            msg = "Sandbox is not running"
            raise RuntimeError(msg)
        policy = await self._switch_network_mode(mode, extra_domains)
        logger.info(
            "sandbox_network_mode_changed",
            backend="bwrap",
            policy=policy.describe() if policy is not None else "off",
        )
        return policy

    async def is_alive(self) -> bool:
        """Check if the sandbox has been started and not yet stopped."""
        return self._state == SandboxState.RUNNING and self._repo_path is not None

    async def start_session(
        self,
        command: str,
        *,
        pty: bool = True,
        max_duration_seconds: int | None = None,
        wait_seconds: float = 0.5,
        max_bytes: int = 32 * 1024,
    ) -> SessionSnapshot:
        """Start a resumable PTY or pipe session inside bubblewrap."""
        self._ensure_running()
        assert self._sessions is not None  # noqa: S101
        launch = self._prepare_launch(command)
        # The command starts only once the sandbox's mounts are checked.
        admission = launch.admission()
        try:
            snapshot = await self._sessions.start(
                launch.argv,
                command_label=command,
                env=dict(self._launch_env),
                pty_enabled=pty,
                max_duration_seconds=max_duration_seconds,
                initial_wait_seconds=wait_seconds,
                max_bytes=max_bytes,
                pass_fds=launch.pass_fds,
            )
        except BaseException:
            admission.cancel()
            raise
        finally:
            _close_all(launch.fds)
            launch.close_child_ends()
        problem = await admission
        if problem is not None:
            logger.warning("sandbox_launch_refused", backend="bwrap", reason=problem)
            raise OSError(refusal_message(problem))
        return snapshot

    def _collect_toolchain_ro_binds(self) -> list[str]:
        candidates: list[Path] = []
        if self._config.mount_host_toolchains:
            for sys_dir in _SYSTEM_TOOLCHAIN_DIRS:
                candidates.append(Path(sys_dir))
            home_dir = Path.home()
            for subdir in _USER_TOOLCHAIN_SUBDIRS:
                candidates.append(home_dir / subdir)
        for extra in self._config.extra_ro_binds:
            candidates.append(Path(validate_ro_bind_path(extra)))

        seen = set(_READ_ONLY_DIRS)
        binds: list[str] = []
        for path in candidates:
            if not path.exists():
                continue
            resolved = str(path.resolve())
            if resolved in seen:
                continue
            seen.add(resolved)
            binds.append(resolved)
        return binds

    def _home_binds(self) -> list[Mount]:
        """Bind the sandbox's private cache or home, with views of the host caches."""
        binds: list[Mount] = []
        if self._setup_cache_dir is None and self._config.writable_cache_mounts:
            # One cache and home per sandbox, network on or off, kept between
            # commands so a tool's setup or download is not lost after each
            # command, private to this sandbox and removed when it stops (#665).
            self._setup_cache_dir = create_setup_cache_dir()
        if self._setup_cache_dir is not None:
            binds.append(Mount("bind", "/cache", self._setup_cache_dir))
            home = Path(self._setup_cache_dir) / "home"
        else:
            # Without the cache, $HOME is still one private folder kept between
            # commands and removed when the sandbox stops, as the prompt says.
            if self._home_dir is None:
                self._home_dir = tempfile.mkdtemp(prefix="agent-forge-home-")
            binds.append(Mount("bind", _OFFLINE_HOME, self._home_dir))
            home = Path(self._home_dir)
        if self._passwd_path is None:
            # Programs that read the user database, not $HOME, see the same home.
            sandbox_home = "/cache/home" if self._setup_cache_dir is not None else _OFFLINE_HOME
            self._passwd_path = write_passwd_view(sandbox_home)
        if self._cache_views is None:
            # Host package caches at their usual place in the sandbox home, so
            # every tool finds what the user already downloaded.
            self._cache_views = (
                link_host_caches(home) if self._config.mount_host_toolchains else frozenset()
            )
            if self._config.mount_host_toolchains:
                link_tool_folders(home)
        return binds

    def _hide_private_files(self, toolchains: list[str]) -> list[Mount]:
        """Cover each sign-in file in the mounted tool folders with an empty one."""
        mounts: list[Mount] = []
        for path in private_files_in((*_READ_ONLY_DIRS, *toolchains)):
            if path.is_dir():
                mounts.append(Mount("ro_tmpfs", str(path)))
                continue
            if self._empty_file is None:
                fd, self._empty_file = tempfile.mkstemp(prefix="agent-forge-empty-")
                os.close(fd)
            mounts.append(Mount("ro_bind", str(path), self._empty_file))
        return mounts

    def _launch_spec(self, command: str, *, setup: bool = False) -> LaunchSpec:
        """Every decision about how *command* runs, for any launcher (RFC-016).

        The command joins the shared network namespace, then gets its own
        user, PID, IPC and UTS namespaces, no capabilities and no nested user
        namespaces. The root is read-only except the workspace, ``/tmp`` and
        the sandbox's private home or cache.
        """
        assert self._repo_path is not None  # noqa: S101
        assert self._holder is not None  # noqa: S101
        workspace = self._config.workspace_path

        mounts: list[Mount] = [
            Mount("proc", "/proc"),
            Mount("dev", "/dev"),
            Mount("tmpfs", "/tmp"),  # noqa: S108
            *self._home_binds(),
        ]
        mounts.extend(
            Mount("ro_bind", host_path, host_path)
            for host_path in _READ_ONLY_DIRS
            if Path(host_path).exists()
        )
        if self._passwd_path is not None and Path("/etc/passwd").exists():
            mounts.append(Mount("ro_bind", "/etc/passwd", self._passwd_path))
        toolchains = self._collect_toolchain_ro_binds()
        mounts.extend(Mount("ro_bind", path, path) for path in toolchains)
        mounts.extend(self._hide_private_files(toolchains))
        git_dir = linked_worktree_git_dir(self._repo_path)
        if git_dir is not None:
            mounts.append(Mount("ro_bind", git_dir, git_dir))
        mounts.append(Mount("bind", workspace, self._repo_path))
        pinned = pinned_git_marker(self._repo_path)
        if pinned is not None:
            git_path, is_dir = pinned
            mounts.append(Mount("bind" if is_dir else "ro_bind", f"{workspace}/.git", git_path))
        protected = protected_workspace_paths(self._repo_path)
        mounts.extend(
            Mount("bind", f"{workspace}/{name}", host_path)
            for host_path, name in pinned_parents(self._repo_path, protected)
        )
        mounts.extend(
            Mount("ro_bind", f"{workspace}/{rel}", host_path) for host_path, rel in protected
        )
        mounts.extend(
            Mount("bind", f"{workspace}/{name}/.git", source)
            for name, source in ready_git_folders(self._repo_path, self._config.git_folders)
        )
        git_file = [".git"] if pinned is not None and not pinned[1] else []
        self._note_read_only([*(rel for _, rel in protected), *git_file])

        env_vars = self._build_env_vars(setup=setup)
        shell_path = "/bin/bash" if Path("/bin/bash").exists() else "/bin/sh"
        return LaunchSpec(
            argv=(shell_path, "-lc", _KEEP_PATH_SCRIPT, shell_path, env_vars["PATH"], command),
            chdir=workspace,
            env=env_vars,
            mounts=tuple(mounts),
            namespace_holder_pid=self._holder.pid,
        )

    def _build_bwrap_argv(
        self,
        command: str,
        *,
        seccomp_fd: int,
        setup: bool = False,
        gate: LaunchGate | None = None,
    ) -> list[str]:
        """Argv that runs *command* in the sandbox: resource limits, ``nsenter``, ``bwrap``.

        With *gate*, bubblewrap waits once the root is built until the gate
        admits the launch; every real launch passes one. The seccomp filter
        is read from *seccomp_fd*, which the launch passes on.
        """
        assert self._bwrap_path is not None  # noqa: S101
        return [
            *self._limit_prefix,
            *to_bwrap_argv(
                self._launch_spec(command, setup=setup),
                bwrap_path=self._bwrap_path,
                nsenter_path=self._nsenter_path,
                seccomp_fd=seccomp_fd,
                extra_options=gate.bwrap_options() if gate is not None else (),
            ),
        ]

    def _build_env_vars(self, *, setup: bool = False) -> dict[str, str]:
        use_cache = self._setup_cache_dir is not None or self._config.writable_cache_mounts
        raw_path = sandbox_path("/usr/bin:/bin")
        if use_cache and "/cache/mise/shims" not in raw_path:
            raw_path = f"/cache/mise/shims:/cache/home/.local/bin:{raw_path}"
        env_vars = {"PATH": raw_path}
        env_vars.update(sanitize_sandbox_env(self._config.env_vars))
        apply_sandbox_cache_env(env_vars, use_cache=use_cache or setup)
        proxied = False
        if self._egress_proxy is not None and self._egress_proxy.bound_port is not None:
            env_vars.update(build_proxy_env_vars(self._egress_proxy.proxy_url))
            # Maven reads its proxy from settings.xml, not from the environment (#636).
            # A thread that starts offline gets a proxy, but no /cache, once a host is allowed.
            home = env_vars.get("HOME")
            if home == "/cache/home" and self._setup_cache_dir is not None:
                root, inside = self._setup_cache_dir, "home"
            else:
                root, inside = (self._home_dir if home == _OFFLINE_HOME else None) or "", ""
            proxied = bool(root) and write_maven_settings(
                Path(root), self._egress_proxy.proxy_url, home=inside
            )
        viewed = env_vars.get("HOME") in (
            "/cache/home",
            _OFFLINE_HOME,
        ) and MAVEN_HOST_REPOSITORY in (self._cache_views or ())
        # Maven's read-only tail only when the home holds no view of the host cache:
        # some resolvers, such as Quarkus's, ignore the tail.
        tail = (
            host_maven_repository() if self._config.mount_host_toolchains and not viewed else None
        )
        apply_maven_env(env_vars, tail=tail, proxied=proxied)
        return env_vars

    def _ensure_running(self) -> None:
        if self._state != SandboxState.RUNNING or self._repo_path is None:
            msg = "Sandbox is not running. Call start() first."
            raise RuntimeError(msg)


# Some systems' /etc/profile replaces PATH in a login shell. Put ours ($1) back when
# it did, then run the command ($2) in the same shell.
_KEEP_PATH_SCRIPT = 'case ":$PATH:" in *":$1:"*) ;; *) PATH="$1:$PATH" ;; esac; eval "$2"'

_REAP_TIMEOUT_SECONDS = 5.0


@dataclass
class Launch:
    """One prepared launch: its argv, descriptors and mount check.

    *fds* are closed by the caller once the child has started. A launch with a
    *gate* starts its command only after :meth:`admission` finds the sandbox's
    mounts are the ones asked for. A launcher that needs no such check after
    the fact passes no gate, and its admission is immediate.
    """

    argv: list[str]
    fds: tuple[int, ...]
    gate: LaunchGate | None = None
    bwrap_path: str = ""
    workspace_source: str = ""
    exact_sources: tuple[str, ...] = ()

    @property
    def pass_fds(self) -> tuple[int, ...]:
        """Every descriptor the child inherits."""
        return (*self.fds, *(self.gate.child_fds if self.gate is not None else ()))

    def admission(self) -> asyncio.Future[str | None]:
        """Start the mount check; its result is why the launch was stopped, or ``None``."""
        if self.gate is None:
            return asyncio.ensure_future(_admitted())
        return asyncio.ensure_future(
            self.gate.admit(self.argv, self.bwrap_path, self.workspace_source, self.exact_sources)
        )

    def close_child_ends(self) -> None:
        """Close this process's copies of the gate's child descriptors, after the spawn."""
        if self.gate is not None:
            self.gate.close_child_ends()

    def abandon(self) -> None:
        """Give up on a launch that never spawned."""
        if self.gate is not None:
            self.gate.abandon()


async def _admitted() -> None:
    return None


def _close_all(fds: Sequence[int]) -> None:
    for fd in fds:
        with contextlib.suppress(OSError):
            os.close(fd)


async def _kill_and_reap(process: asyncio.subprocess.Process) -> None:
    """Kill ``process`` and what it started, and wait briefly for it to exit.

    Bubblewrap ends the whole command with its first process, but only once it
    has set that up. A stop that comes earlier would leave the command behind,
    so the process is frozen, its descendants are listed, and all are killed.

    The command can exit on its own between the timeout firing and the kill.
    asyncio then raises ``ProcessLookupError``; that only means there is
    nothing left to kill, so it must not fail the caller.
    """
    if process.returncode is None:
        below: list[int] = []
        with contextlib.suppress(ProcessLookupError, OSError):
            process.send_signal(signal.SIGSTOP)
            below = descendants(process.pid)
        with contextlib.suppress(ProcessLookupError, OSError):
            process.kill()
        for pid in below:
            with contextlib.suppress(ProcessLookupError, PermissionError):
                os.kill(pid, signal.SIGKILL)
    with contextlib.suppress(TimeoutError, OSError, ValueError):
        await asyncio.wait_for(process.communicate(), timeout=_REAP_TIMEOUT_SECONDS)


async def _read_streaming(
    process: asyncio.subprocess.Process,
    sink: OutputSink,
) -> tuple[bytes, bytes]:
    """Read both pipes of ``process`` to the end, passing chunks to ``sink``."""

    async def _pump(stream: asyncio.StreamReader | None) -> bytes:
        if stream is None:
            return b""
        decoder = codecs.getincrementaldecoder("utf-8")(errors="replace")
        parts: list[bytes] = []
        while chunk := await stream.read(4096):
            parts.append(chunk)
            text = decoder.decode(chunk)
            if text:
                sink(text)
        return b"".join(parts)

    stdout_raw, stderr_raw = await asyncio.gather(_pump(process.stdout), _pump(process.stderr))
    await process.wait()
    return stdout_raw, stderr_raw
