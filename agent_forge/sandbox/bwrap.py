"""Bubblewrap-based sandbox implementation."""

from __future__ import annotations

import asyncio
import codecs
import contextlib
import os
import platform
import shlex
import shutil
from pathlib import Path
from typing import Final

from agent_forge.llm.errors import SandboxStartupError
from agent_forge.observability import get_logger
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
    protected_workspace_paths,
    sanitize_sandbox_env,
    validate_ro_bind_path,
)
from agent_forge.sandbox.egress_proxy import (
    EgressProxyServer,
    build_proxy_env_vars,
    validate_egress_domain,
)
from agent_forge.sandbox.network_policy import effective_network_mode
from agent_forge.sandbox.output_stream import OutputSink, current_sink
from agent_forge.sandbox.ports import PortStream, TcpPortStream, host_listening_ports
from agent_forge.sandbox.sessions import LocalPtySessionManager, SessionLimits, SessionSnapshot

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


class BwrapSandbox(Sandbox):
    """Bubblewrap-backed sandbox for fast, daemonless isolation on Linux.

    The sandbox keeps only configuration state between calls. Each ``exec``
    launches a fresh ``bwrap`` process over the same workspace mount.
    """

    def __init__(self) -> None:
        self._config = SandboxConfig(backend="bwrap")
        self._state = SandboxState.IDLE
        self._repo_path: str | None = None
        self._setup_cache_dir: str | None = None
        self._egress_proxy: EgressProxyServer | None = None
        self._bwrap_path = shutil.which("bwrap")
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
            remapped = [
                spec
                for spec in cfg.published_ports
                if (m := parse_published_port(spec)).host_port != m.container_port
            ]
            if remapped:
                logger.warning(
                    "bwrap_port_remapping_unsupported",
                    ports=remapped,
                    detail="bubblewrap shares host networking directly when network_enabled=True",
                )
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

    async def _start_egress_proxy(self, cfg: SandboxConfig) -> None:
        """Refuse any proxied network mode: bwrap cannot enforce one.

        A proxied bwrap sandbox would need the host network namespace, which
        lets any process skip the proxy and reach the internet and host
        services. Failing closed is safer than an allowlist that does not hold.
        """
        try:
            mode = effective_network_mode(
                cfg.network_mode,
                network_enabled=cfg.network_enabled,
                allowed_egress_domains=cfg.allowed_egress_domains,
            )
        except ValueError as exc:
            raise SandboxStartupError(str(exc)) from exc
        if mode in {"off", "legacy-open"}:
            return
        msg = (
            f"The bwrap backend cannot enforce network mode {mode!r}: it would have to share "
            "the host network, which lets sandboxed processes bypass the egress proxy. "
            "Use the docker backend, or turn the network off."
        )
        raise SandboxStartupError(msg)

    async def _stop_egress_proxy(self) -> None:
        if self._egress_proxy is not None:
            proxy = self._egress_proxy
            self._egress_proxy = None
            await proxy.stop()

    async def start(self, repo_path: str, config: SandboxConfig | None = None) -> None:
        """Validate availability and cache the sandbox configuration."""
        if self._state == SandboxState.RUNNING:
            msg = "Sandbox is already running"
            raise RuntimeError(msg)

        if platform.system() != "Linux":
            msg = "bubblewrap sandbox is only available on Linux"
            raise SandboxStartupError(msg)
        if self._bwrap_path is None:
            msg = (
                "bubblewrap sandbox requires the 'bwrap' executable. Install it with your "
                "package manager (for example `sudo apt install bubblewrap` or "
                "`sudo dnf install bubblewrap`), or use --sandbox-backend docker."
            )
            raise SandboxStartupError(msg)

        cfg = config or SandboxConfig(backend="bwrap")
        self._validate_start_config(cfg)
        self._config = cfg
        self._repo_path = str(Path(repo_path).resolve())
        self._setup_cache_dir = None
        await self._start_egress_proxy(cfg)
        if cfg.setup_command.strip():
            cache_dir = create_setup_cache_dir()
            self._setup_cache_dir = cache_dir
            try:
                argv = self._build_bwrap_argv(cfg.setup_command, network_override=True)
                result = await self._run_bwrap_argv(
                    argv,
                    timeout_seconds=cfg.setup_timeout_seconds,
                )
                if result.exit_code != 0:
                    detail = (result.stderr or result.stdout).strip()
                    msg = f"Sandbox setup_command failed (exit {result.exit_code}): {detail}"
                    raise SandboxStartupError(msg)
            except BaseException:
                await self._stop_egress_proxy()
                self._cleanup_setup_cache()
                self._repo_path = None
                self._state = SandboxState.STOPPED
                raise

        self._sessions = LocalPtySessionManager(
            limits=SessionLimits(default_max_duration_seconds=cfg.session_duration_cap_seconds)
        )
        self._state = SandboxState.RUNNING
        logger.info("sandbox_started", backend="bwrap", repo_path=self._repo_path)

    async def _run_bwrap_argv(
        self,
        argv: list[str],
        *,
        timeout_seconds: int,
    ) -> ExecResult:
        process = await asyncio.create_subprocess_exec(
            *argv,
            stdout=asyncio.subprocess.PIPE,
            stderr=asyncio.subprocess.PIPE,
            env={},
        )
        self._active_processes.add(process)

        sink = current_sink()
        try:
            stdout_raw, stderr_raw = await asyncio.wait_for(
                process.communicate() if sink is None else _read_streaming(process, sink),
                timeout=timeout_seconds,
            )
        except TimeoutError:
            process.kill()
            await process.communicate()
            return ExecResult(
                exit_code=124,
                stdout="",
                stderr=f"Command timed out after {timeout_seconds}s",
            )
        except asyncio.CancelledError:
            process.kill()
            with contextlib.suppress(BaseException):
                await process.communicate()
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
        argv = self._build_bwrap_argv(command)
        return await self._run_bwrap_argv(argv, timeout_seconds=timeout_seconds)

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
        self._repo_path = None
        await self._stop_egress_proxy()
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
        """Connect to *port*; needs the network on, which shares the host network.

        With the network off, every bwrap command gets its own network namespace,
        so nothing outside the server's own session can reach it.
        """
        if not self._config.network_enabled:
            msg = (
                "bwrap sandboxes with the network off cannot forward ports; "
                "turn the network on or use the docker backend"
            )
            raise NotImplementedError(msg)
        if port not in await self.listening_ports():
            msg = f"No server in this sandbox listens on port {port}"
            raise ConnectionError(msg)
        return await TcpPortStream.connect(port)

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
        argv = self._build_bwrap_argv(command)
        return await self._sessions.start(
            argv,
            command_label=command,
            env={},
            pty_enabled=pty,
            max_duration_seconds=max_duration_seconds,
            initial_wait_seconds=wait_seconds,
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
        """Poll a bubblewrap session for new or paginated output."""
        self._ensure_running()
        assert self._sessions is not None  # noqa: S101
        return await self._sessions.poll(
            session_id,
            wait_seconds=wait_seconds,
            offset=offset,
            max_bytes=max_bytes,
        )

    async def write_session(
        self,
        session_id: str,
        data: str,
        *,
        wait_seconds: float = 0.5,
        max_bytes: int = 32 * 1024,
    ) -> SessionSnapshot:
        """Write input bytes to a running bubblewrap session."""
        self._ensure_running()
        assert self._sessions is not None  # noqa: S101
        return await self._sessions.write(
            session_id,
            data,
            wait_seconds=wait_seconds,
            max_bytes=max_bytes,
        )

    async def cancel_session(self, session_id: str) -> SessionSnapshot:
        """Terminate a bubblewrap session and its process group."""
        self._ensure_running()
        assert self._sessions is not None  # noqa: S101
        return await self._sessions.cancel(session_id)

    async def list_sessions(self) -> list[SessionSnapshot]:
        """List snapshots of tracked bubblewrap sessions."""
        if self._sessions is None:
            return []
        return await self._sessions.list_sessions()

    async def close_all_sessions(self) -> None:
        """Cancel and reap all bubblewrap sessions."""
        if self._sessions is not None:
            try:
                await self._sessions.close_all()
            finally:
                self._sessions = None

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

    def _build_bwrap_argv(
        self,
        command: str,
        *,
        network_override: bool | None = None,
    ) -> list[str]:
        assert self._repo_path is not None  # noqa: S101
        assert self._bwrap_path is not None  # noqa: S101

        proxy_active = self._egress_proxy is not None and self._egress_proxy.bound_port is not None
        net_enabled = (
            (self._config.network_enabled or proxy_active)
            if network_override is None
            else network_override
        )
        raw_net = self._config.network_enabled if network_override is None else network_override
        argv = [
            self._bwrap_path,
            "--clearenv",
            "--die-with-parent",
            "--new-session",
            "--unshare-pid",
            "--proc",
            "/proc",
            "--dev",
            "/dev",
            "--tmpfs",
            "/tmp",  # noqa: S108
        ]
        if not net_enabled:
            argv.append("--unshare-net")
        if self._setup_cache_dir is not None:
            argv.extend(["--bind", self._setup_cache_dir, "/cache"])
        elif raw_net and self._config.writable_cache_mounts:
            argv.extend(["--tmpfs", "/cache"])

        for host_path in _READ_ONLY_DIRS:
            if Path(host_path).exists():
                argv.extend(["--ro-bind", host_path, host_path])

        for toolchain_path in self._collect_toolchain_ro_binds():
            argv.extend(["--ro-bind", toolchain_path, toolchain_path])

        git_dir = linked_worktree_git_dir(self._repo_path)
        if git_dir is not None:
            argv.extend(["--ro-bind", git_dir, git_dir])

        argv.extend(
            [
                "--bind",
                self._repo_path,
                self._config.workspace_path,
            ]
        )
        for host_path, rel in protected_workspace_paths(self._repo_path):
            argv.extend(["--ro-bind", host_path, f"{self._config.workspace_path}/{rel}"])
        argv.extend(
            [
                "--remount-ro",
                "/",
                "--chdir",
                self._config.workspace_path,
            ]
        )

        for key, value in self._build_env_vars(network_override=network_override).items():
            argv.extend(["--setenv", key, value])

        shell_path = "/bin/bash" if Path("/bin/bash").exists() else "/bin/sh"
        argv.extend([shell_path, "-lc", command])
        return argv

    def _build_env_vars(self, *, network_override: bool | None = None) -> dict[str, str]:
        raw_net = self._config.network_enabled if network_override is None else network_override
        use_cache = self._setup_cache_dir is not None or (
            raw_net and self._config.writable_cache_mounts
        )
        raw_path = os.environ.get("PATH", "/usr/bin:/bin")
        if use_cache and "/cache/mise/shims" not in raw_path:
            raw_path = f"/cache/mise/shims:/cache/home/.local/bin:{raw_path}"
        env_vars = {"PATH": raw_path}
        env_vars.update(sanitize_sandbox_env(self._config.env_vars))
        apply_sandbox_cache_env(env_vars, use_cache=use_cache)
        if self._egress_proxy is not None and self._egress_proxy.bound_port is not None:
            env_vars.update(build_proxy_env_vars(self._egress_proxy.proxy_url))
        return env_vars

    def _ensure_running(self) -> None:
        if self._state != SandboxState.RUNNING or self._repo_path is None:
            msg = "Sandbox is not running. Call start() first."
            raise RuntimeError(msg)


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
