"""Docker-based sandbox implementation.

Uses the Docker SDK to manage isolated containers for tool execution.
Implements security constraints per spec § 4.3.
"""

from __future__ import annotations

import asyncio
import codecs
import contextlib
import os
import platform
import secrets
import shlex
import shutil
import time
from dataclasses import replace
from pathlib import Path
from typing import TYPE_CHECKING, Any, cast

import docker
from docker.errors import APIError, ImageNotFound, NotFound
from docker.types import Mount

from agent_forge.host_programs import sandbox_can_write
from agent_forge.linked_folders import remember_linked_folders
from agent_forge.llm.errors import SandboxStartupError
from agent_forge.observability import get_logger
from agent_forge.sandbox import container_mounts, live_workspaces
from agent_forge.sandbox.backend_mixins import LiveRecordMixin, SessionDelegateMixin
from agent_forge.sandbox.base import (
    CACHE_TEMP_DIR,
    GVISOR_RUNTIME,
    ExecResult,
    Sandbox,
    SandboxConfig,
    SandboxState,
    apply_sandbox_cache_env,
    create_setup_cache_dir,
    linked_worktree_git_dir,
    parse_published_ports,
    pinned_git_marker,
    pinned_parents,
    protected_workspace_paths,
    refuse_disk_that_ignores_case,
    sanitize_sandbox_env,
)
from agent_forge.sandbox.container_mounts import Bind
from agent_forge.sandbox.devcontainer import DevcontainerSpec, ensure_dockerfile_image
from agent_forge.sandbox.docker_sessions import DockerSessionManager
from agent_forge.sandbox.egress_proxy import (
    EgressProxyServer,
    build_proxy_env_vars,
)
from agent_forge.sandbox.exec_kill import EXEC_ID_VAR, kill_script, new_exec_id
from agent_forge.sandbox.git_folders import ready_git_folders
from agent_forge.sandbox.image_build import BUNDLED_DOCKERFILES, image_freshness
from agent_forge.sandbox.network_policy import EgressPolicy, resolve_egress_policy
from agent_forge.sandbox.orphans import OWNER_LABEL, owner_label, reap_orphaned_sandboxes_once
from agent_forge.sandbox.output_stream import OutputSink, current_sink, threadsafe_sink
from agent_forge.sandbox.passwd_view import write_container_passwd
from agent_forge.sandbox.ports import (
    RELAY_SCRIPT,
    STOP_LISTENER_SCRIPT,
    DockerExecPortStream,
    PortStream,
    parse_listening_ports,
    relay_env,
)
from agent_forge.sandbox.project_toolchains import ToolchainPlan, plan_from_specs
from agent_forge.sandbox.scratch_space import CACHE_SIZE, TMP_SIZE, explain_full_sandbox
from agent_forge.sandbox.sessions import SessionLimits, SessionSnapshot

if TYPE_CHECKING:
    from collections.abc import Coroutine, Sequence

    from docker.models.containers import Container
    from docker.models.networks import Network

logger = get_logger("sandbox")

# Retry policy for sandbox start (spec § 7.2)
_START_MAX_RETRIES = 2
_MISSING_SOURCE = "bind source path does not exist"
_START_RETRY_DELAY_S = 5.0
_MOUNT_PROBE_TIMEOUT_S = 30.0
#: What docker-py reports for a unix socket. SSH gives ``http+docker://ssh``.
_LOCAL_SOCKET_URL = "http+docker://localhost"
#: Container label holding the workspace's resolved host path.
WORKSPACE_LABEL = "agent-forge.workspace"
_NETWORK_REMOVE_ATTEMPTS = 10
_NETWORK_REMOVE_DELAY_S = 0.5
# How long killing a stopped command may take before it is left to the container's end.
_END_EXEC_SECONDS = 5.0


def _network_gateway(network: Network) -> str:
    """Return the IPv4 gateway of a Docker network, the host side of its bridge."""
    configs = (network.attrs.get("IPAM") or {}).get("Config") or []
    for item in configs:
        gateway = str(item.get("Gateway") or "")
        if gateway and ":" not in gateway:
            return gateway
    msg = f"Docker network {network.name!r} has no IPv4 gateway"
    raise ValueError(msg)


#: What a container runs between commands.
_IDLE_COMMAND = ("/bin/sh", "-c", "while :; do /bin/sleep 3600; done")


class MountsRefusedError(SandboxStartupError):
    """A new container does not show the folders it was asked to show."""


def _runs_more_than_idle(rows: list[tuple[str, str, str, str]]) -> bool:
    """Whether *rows* (pid, parent, state, command) hold more than the idle loop.

    A command can take the loop's name, or stop the loop and stand in for it.
    So only the expected chain of parents counts, and nothing in it may be stopped.
    """
    alive = [row for row in rows if not row[2].startswith("Z")]
    if any(state[:1] in ("T", "t") for _, _, state, _ in alive):
        return True
    pids = {pid for pid, _, _, _ in alive}
    idle = " ".join(_IDLE_COMMAND)
    outside = [row for row in alive if row[1] not in pids]
    init = next((pid for pid, _, _, command in outside if command.endswith(f" -- {idle}")), None)
    loop = next(
        (
            pid
            for pid, parent, _, command in alive
            if command == idle and (parent == init if init else parent not in pids)
        ),
        None,
    )
    pause = next(
        (
            pid
            for pid, parent, _, command in alive
            if loop and parent == loop and command == "/bin/sleep 3600"
        ),
        None,
    )
    return bool(pids - {init, loop, pause})


class DockerSandbox(SessionDelegateMixin, LiveRecordMixin, Sandbox):
    """Docker-based sandbox for isolated tool execution.

    Each instance manages a single container with security constraints:
    - No host network (``--network none``); with an egress allowlist the
      container joins a per-sandbox ``--internal`` network whose only reachable
      endpoint is the host egress proxy, so the allowlist cannot be bypassed
    - Read-only root filesystem (``--read-only``)
    - No new privileges (``--security-opt no-new-privileges``)
    - PID limit (``--pids-limit 256``)
    - Tmpfs for ``/tmp`` (``noexec``, ``nosuid``, 128m) and ``/cache`` (``nosuid``, 1g)
    - CPU and memory limits from config
    """

    def __init__(self) -> None:
        self.read_only_paths = None
        self._client: docker.DockerClient = docker.from_env()
        self._container: Container | None = None
        self._state = SandboxState.IDLE
        self._config = SandboxConfig()
        self._sessions: DockerSessionManager | None = None
        self._repo_path: str | None = None
        self._setup_cache_dir: str | None = None
        self._passwd_path: str | None = None
        self._repo_real: str | None = None
        self._requested_binds: list[Bind] = []
        self._mounts_confirmed = True
        self._egress_proxy: EgressProxyServer | None = None
        self._egress_network: Network | None = None
        self._egress_policy: EgressPolicy | None = None
        self._exec_env: dict[str, str] = {}
        self._shell: str = "bash"
        self._host_uid = os.getuid()
        self._host_gid = os.getgid()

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
        """Return the resolved host workspace path mounted into the container."""
        return self._repo_path

    @property
    def container_id(self) -> str | None:
        """Return the underlying Docker container ID while active, if any."""
        return str(self._container.id) if self._container is not None else None

    # ------------------------------------------------------------------
    # Lifecycle
    # ------------------------------------------------------------------

    async def _prepare_image(self, cfg: SandboxConfig, repo_path: str) -> str:
        if not cfg.dockerfile:
            freshness = await asyncio.to_thread(image_freshness, self._client, cfg.image)
            if freshness == "stale":
                msg = (
                    f"Sandbox image '{cfg.image}' is out of date: it was built from an older "
                    "Dockerfile than this agent-forge version ships, so its toolchains and "
                    f"fixes may be behind. Rebuild it. {_build_hint(cfg.image)}"
                )
                raise SandboxStartupError(msg)
            return cfg.image
        resolved_repo = Path(repo_path).resolve()
        raw_df = Path(cfg.dockerfile)
        df_path = raw_df.resolve() if raw_df.is_absolute() else (resolved_repo / raw_df).resolve()
        raw_ctx = Path(cfg.build_context) if cfg.build_context else resolved_repo
        ctx_path = (
            raw_ctx.resolve() if raw_ctx.is_absolute() else (resolved_repo / raw_ctx).resolve()
        )
        spec = DevcontainerSpec(
            source_path=df_path,
            dockerfile=df_path,
            build_context=ctx_path,
            build_args=dict(cfg.build_args),
            build_target=cfg.build_target,
        )
        return await asyncio.to_thread(ensure_dockerfile_image, self._client, spec)

    async def _run_setup_phase(self, repo_path: str, image: str, cfg: SandboxConfig) -> str:
        """Install pinned toolchains, then run ``setup_command``, in a throwaway container.

        Each step gets its own egress policy (#478). The toolchain step runs no
        project code and may reach the registries plus the toolchain download
        hosts. ``setup_command`` runs project code, so it gets the session's
        policy, or the read-only registries when the session network is off.
        Neither step ever uses the unproxied bridge network unless the user
        chose the legacy open network.
        """
        cache_dir = create_setup_cache_dir()
        plan = plan_from_specs(cfg.toolchain_pins)
        opened_for_setup = False
        session_policy = self._egress_policy if self._egress_proxy is not None else None
        setup_container: Container | None = None
        try:
            if not self._legacy_open():
                first = self._setup_policy(repo_path, plan, session_policy)
                opened_for_setup = await self._apply_setup_policy(first)
            neighbours = await asyncio.to_thread(self._neighbours, frozenset())
            run_kwargs = self._build_container_run_kwargs(
                image=image,
                cfg=cfg,
                repo_path=repo_path,
                network_enabled=True,
                published_ports={},
                setup_cache_dir=cache_dir,
            )
            setup_container = await self._run_checked(run_kwargs, cfg, neighbours)
            if plan.pins:
                await self._install_toolchains(setup_container, plan, cfg)
            if cfg.setup_command.strip():
                if not self._legacy_open():
                    await self._apply_setup_policy(
                        self._setup_policy(repo_path, None, session_policy)
                    )
                result, _ = await self._exec_container_with_fallback(
                    setup_container,
                    cfg.setup_command,
                    timeout_seconds=cfg.setup_timeout_seconds,
                )
                if result.exit_code != 0:
                    detail = (result.stderr or result.stdout).strip()
                    msg = f"Sandbox setup_command failed (exit {result.exit_code}): {detail}"
                    raise SandboxStartupError(msg)
        except Exception as exc:
            shutil.rmtree(cache_dir, ignore_errors=True)
            if isinstance(exc, SandboxStartupError):
                raise
            msg = f"Sandbox setup_command failed: {exc}"
            raise SandboxStartupError(msg) from exc
        finally:
            if setup_container is not None:
                await self._stop_container_instance(setup_container)
            await self._restore_session_policy(session_policy, opened_for_setup=opened_for_setup)
        return cache_dir

    @staticmethod
    def _setup_policy(
        repo_path: str,
        plan: ToolchainPlan | None,
        session_policy: EgressPolicy | None,
    ) -> EgressPolicy:
        """The egress one setup step may use; see :meth:`_run_setup_phase`."""
        if session_policy is not None and session_policy.allow_any_public:
            return session_policy
        base = session_policy or resolve_egress_policy(
            "registries",
            network_enabled=False,
            allowed_egress_domains=[],
            repo_path=repo_path,
        )
        assert base is not None  # noqa: S101 - registries always yields a policy
        if plan is None or not plan.pins:
            return base
        domains = tuple(dict.fromkeys((*base.domains, *plan.egress_domains())))
        return EgressPolicy(mode=base.mode, domains=domains, http_methods=base.http_methods)

    async def _apply_setup_policy(self, policy: EgressPolicy) -> bool:
        """Enforce *policy* for setup; return whether a proxy was opened for it."""
        if self._egress_proxy is not None:
            self._egress_proxy.update_policy(
                policy.domains,
                allow_any_public=policy.allow_any_public,
                allowed_ports=policy.ports,
                http_methods=policy.http_methods,
            )
            self._egress_policy = policy
            return False
        await self._open_egress(policy)
        return True

    async def _restore_session_policy(
        self, session_policy: EgressPolicy | None, *, opened_for_setup: bool
    ) -> None:
        if opened_for_setup:
            await self._stop_egress_proxy()
            self._egress_policy = None
        elif session_policy is not None and self._egress_proxy is not None:
            await self._apply_setup_policy(session_policy)

    async def _install_toolchains(
        self, container: Container, plan: ToolchainPlan, cfg: SandboxConfig
    ) -> None:
        """Install the project's pinned versions with mise (no project code runs)."""
        pins = ", ".join(f"{pin.spec} from {pin.source}" for pin in plan.pins)
        probe, _ = await self._exec_container_with_fallback(
            container, "command -v mise", timeout_seconds=30
        )
        if probe.exit_code != 0:
            msg = (
                f"The project pins {pins}, but the image {cfg.image} has no mise to install "
                'them. Use the universal sandbox image (toolchain = "auto") or a devcontainer.'
            )
            raise SandboxStartupError(msg)
        logger.info("sandbox_toolchain_install", pins=pins)
        result, _ = await self._exec_container_with_fallback(
            container, plan.install_command(), timeout_seconds=cfg.setup_timeout_seconds
        )
        if result.exit_code != 0:
            detail = (result.stderr or result.stdout).strip()[-800:]
            proxy = self._egress_proxy
            blocked = sorted(set(proxy.blocked_requests)) if proxy is not None else []
            hint = (
                f" The setup network refused {', '.join(blocked)}; use a devcontainer or "
                'setup_command with network_mode = "allowlist" for this tool.'
                if blocked
                else ""
            )
            msg = f"Could not install the pinned toolchains ({pins}): {detail}{hint}"
            raise SandboxStartupError(msg)

    async def start(self, repo_path: str, config: SandboxConfig | None = None) -> None:
        """Create and start the sandbox container.

        Retries up to 2 times with a 5s delay if the Docker daemon is
        temporarily unavailable (spec § 7.2).
        """
        if self._state == SandboxState.RUNNING:
            msg = "Sandbox is already running"
            raise RuntimeError(msg)

        sandbox_can_write(repo_path)
        refuse_disk_that_ignores_case(repo_path)
        remember_linked_folders(repo_path)
        cfg = config or SandboxConfig()
        self._config = cfg
        self._exec_env = {}
        self._shell = "bash"
        # Resolved once, here: a link that appears later is then noticed, not followed.
        self._repo_real = os.path.realpath(repo_path)
        self._mounts_confirmed = True
        self._live_token = live_workspaces.register(repo_path)
        try:
            await self._start(repo_path, cfg)
        except BaseException:
            self._forget_live()
            raise

    async def _start(self, repo_path: str, cfg: SandboxConfig) -> None:
        await asyncio.to_thread(self._require_runtime, cfg.runtime)
        await asyncio.to_thread(reap_orphaned_sandboxes_once, self._client)
        published_ports = self._resolve_published_ports(cfg)
        await self._start_egress_proxy(cfg, repo_path)
        try:
            self._passwd_path = await asyncio.to_thread(self._write_passwd, cfg)
            image = await self._prepare_image(cfg, repo_path)
            self._setup_cache_dir = (
                await self._run_setup_phase(repo_path, image, cfg)
                if cfg.setup_command.strip() or cfg.toolchain_pins
                else None
            )
        except BaseException:
            await self._stop_egress_proxy()
            self._cleanup_host_files()
            raise

        try:
            neighbours = await asyncio.to_thread(self._neighbours, frozenset())
        except MountsRefusedError:
            await self._stop_egress_proxy()
            self._cleanup_host_files()
            self._state = SandboxState.STOPPED
            raise
        run_kwargs = self._build_container_run_kwargs(
            image=image,
            cfg=cfg,
            repo_path=repo_path,
            network_enabled=cfg.network_enabled,
            published_ports=published_ports,
            setup_cache_dir=self._setup_cache_dir,
        )

        last_exc: Exception | None = None
        for attempt in range(_START_MAX_RETRIES + 1):
            try:
                created = await self._run_checked(run_kwargs, cfg, neighbours)
                self._container = created
                self._sessions = DockerSessionManager(
                    self._client,
                    container_id=str(self._container.id),
                    user=f"{self._host_uid}:{self._host_gid}",
                    environment=lambda: dict(self._exec_env),
                    limits=SessionLimits(
                        default_max_duration_seconds=cfg.session_duration_cap_seconds
                    ),
                )

                self._repo_path = os.path.realpath(repo_path)
                self._state = SandboxState.RUNNING
                logger.info(
                    "sandbox_started",
                    container=self._container.short_id,
                    image=image,
                    attempt=attempt + 1,
                )
                return
            except MountsRefusedError:
                # Final: the same request would meet the same folder.
                await self._stop_egress_proxy()
                self._cleanup_host_files()
                self._state = SandboxState.STOPPED
                raise
            except (APIError, Exception) as exc:  # noqa: BLE001
                last_exc = exc
                if _is_missing_image_error(exc):
                    # Retrying cannot fix a missing local image; fail fast with a fix.
                    break
                if attempt < _START_MAX_RETRIES:
                    logger.warning(
                        "sandbox_start_retry",
                        attempt=attempt + 1,
                        delay_s=_START_RETRY_DELAY_S,
                        error=str(exc),
                    )
                    await asyncio.sleep(_START_RETRY_DELAY_S)

        await self._stop_egress_proxy()
        self._cleanup_host_files()
        self._state = SandboxState.STOPPED
        if last_exc is not None and _is_missing_image_error(last_exc):
            msg = (
                f"Sandbox image {image!r} is not available locally and could not be pulled. "
                f"{_build_hint(image)} Docker said: {last_exc}"
            )
            raise SandboxStartupError(msg) from last_exc
        msg = (
            f"Failed to start sandbox container after {_START_MAX_RETRIES + 1} attempts: {last_exc}"
        )
        raise SandboxStartupError(msg) from last_exc

    async def _start_egress_proxy(self, cfg: SandboxConfig, repo_path: str) -> None:
        """Start the allowlist proxy on a per-sandbox internal network.

        The container joins a Docker network created with ``internal=True``: it
        has no route to the internet, the host LAN or cloud metadata. The proxy
        listens only on that network's gateway address, so it is the sandbox's
        single exit and enforces the allowlist even for processes that ignore
        ``HTTP_PROXY``. Any failure here stops the start (fail closed).
        """
        try:
            policy = resolve_egress_policy(
                cfg.network_mode,
                network_enabled=cfg.network_enabled,
                allowed_egress_domains=cfg.allowed_egress_domains,
                repo_path=repo_path,
            )
        except ValueError as exc:
            msg = f"Failed to start sandbox egress proxy: {exc}"
            raise SandboxStartupError(msg) from exc
        if policy is None:
            return
        if cfg.published_ports:
            msg = (
                f"sandbox.published_ports cannot be combined with network mode {policy.mode!r}: "
                "published ports need the open bridge network, which would bypass the proxy. "
                "Use the Studio preview tunnel, which works without network access."
            )
            raise SandboxStartupError(msg)
        await self._open_egress(policy)

    async def _open_egress(self, policy: EgressPolicy) -> None:
        """Create the internal network and start the proxy that enforces *policy*."""
        try:
            network = await asyncio.to_thread(self._create_egress_network)
        except ValueError as exc:
            msg = f"Failed to start sandbox egress proxy: {exc}"
            raise SandboxStartupError(msg) from exc
        except APIError as exc:
            msg = f"Failed to create the sandbox egress network: {exc}"
            raise SandboxStartupError(msg) from exc
        self._egress_network = network
        try:
            gateway = _network_gateway(network)
            # Bound to the internal network's gateway only; a per-run token is also required.
            proxy = EgressProxyServer(
                policy.domains,
                bind_host=gateway,
                advertise_host=gateway,
                auth_token=secrets.token_urlsafe(24),
                allow_any_public=policy.allow_any_public,
                allowed_ports=policy.ports,
                http_methods=policy.http_methods,
            )
            await proxy.start()
        except (ValueError, OSError) as exc:
            await self._remove_egress_network()
            msg = (
                f"Failed to start sandbox egress proxy: {exc}. The allowlist needs the proxy to "
                "listen on the sandbox network's gateway, which requires a Linux Docker engine "
                "on this machine."
            )
            raise SandboxStartupError(msg) from exc
        self._egress_proxy = proxy
        self._egress_policy = policy
        logger.info("sandbox_egress_policy", policy=policy.describe())

    def describe(self) -> dict[str, str]:
        """The Docker container, its image, and its runtime when one is set."""
        info = {"backend": "docker", "label": "Docker container", "image": self._config.image}
        if self._config.runtime:
            info["runtime"] = self._config.runtime
            if self._config.runtime.startswith(GVISOR_RUNTIME):
                info["label"] = "Docker container (gVisor)"
        if not self._mounts_confirmed:
            # Shown by every client: the start could not prove what it mounted.
            info["mounts"] = "unconfirmed"
            info["label"] += ", folders not confirmed"
        if self._config.devcontainer_skipped:
            info["setup_skipped"] = ", ".join(self._config.devcontainer_skipped)
            info["label"] += ", devcontainer setup steps not run"
        return info

    def _require_runtime(self, runtime: str) -> None:
        """Fail closed when the requested container runtime is not registered with Docker.

        Docker would also reject an unknown runtime, but only after the egress
        proxy and setup phase start, and with a terse error. Checking first gives
        the user the fix and never falls back to the default runtime (#295).
        """
        if not runtime:
            return
        try:
            runtimes = self._client.info().get("Runtimes") or {}
        except Exception as exc:
            msg = f"Could not ask Docker which container runtimes it has: {exc}"
            raise SandboxStartupError(msg) from exc
        if runtime in runtimes:
            return
        known = ", ".join(sorted(runtimes)) or "none"
        hint = (
            " Install gVisor and register it with `sudo runsc install`, then reload Docker. "
            "See docs/features/gvisor-runtime.md."
            if runtime.startswith(GVISOR_RUNTIME)
            else ""
        )
        msg = (
            f"Docker has no {runtime!r} container runtime (it has: {known}), so the sandbox "
            f"will not start.{hint}"
        )
        raise SandboxStartupError(msg)

    @property
    def egress_policy(self) -> EgressPolicy | None:
        """The enforced egress policy while a proxy runs, else ``None``."""
        return self._egress_policy if self._egress_proxy is not None else None

    @property
    def network_mode(self) -> str:
        """The network mode in force: ``off``, a proxied mode, or ``legacy-open``."""
        policy = self.egress_policy
        if policy is not None:
            return policy.mode
        return "legacy-open" if self._legacy_open() else "off"

    def network_status(self) -> dict[str, object]:
        """Mode, reachable hosts and proxy request counts of this sandbox."""
        policy = self.egress_policy
        proxy = self._egress_proxy
        if policy is None or proxy is None:
            return {"mode": self.network_mode, "hosts": [], "requests": 0, "blocked": []}
        return {
            "mode": policy.mode,
            "hosts": ["any public host"] if policy.allow_any_public else list(policy.domains),
            "requests": len(proxy.allowed_requests),
            "blocked": sorted(set(proxy.blocked_requests)),
        }

    @property
    def supports_network_modes(self) -> bool:
        """Docker sandboxes switch network modes live through the egress proxy."""
        return True

    def _legacy_open(self) -> bool:
        cfg = self._config
        return cfg.network_enabled and not cfg.network_mode and not cfg.allowed_egress_domains

    async def set_network_mode(
        self, mode: str, *, extra_domains: Sequence[str] = ()
    ) -> EgressPolicy | None:
        """Change the running sandbox's network mode without restarting it.

        ``off`` detaches the container from its egress network and stops the
        proxy. Any other mode updates the running proxy, or creates the internal
        network and proxy and attaches the container. New commands get the
        proxy variables; background sessions started earlier keep theirs.

        Args:
            mode: ``off``, ``registries``, ``allowlist`` or ``open``.
            extra_domains: Hosts added to ``allowlist`` mode.

        Returns:
            The policy now enforced, or ``None`` for ``off``.

        Raises:
            ValueError: For an unknown mode, invalid domains, or a sandbox on
                the legacy open network, whose mode cannot be narrowed live.
            RuntimeError: If the sandbox is not running.
        """
        if self._container is None or self._repo_path is None:
            msg = "Sandbox is not running"
            raise RuntimeError(msg)
        if self._legacy_open():
            msg = "This sandbox uses the open bridge network; restart it to change network mode"
            raise ValueError(msg)
        policy = resolve_egress_policy(
            mode,
            network_enabled=False,
            allowed_egress_domains=list(extra_domains),
            repo_path=self._repo_path,
        )
        container = self._container
        if policy is None:
            if self._egress_network is not None:
                with contextlib.suppress(APIError, NotFound):
                    await asyncio.to_thread(self._egress_network.disconnect, container, force=True)
            await self._stop_egress_proxy()
            self._exec_env = {}
        elif self._egress_proxy is not None:
            self._egress_proxy.update_policy(
                policy.domains,
                allow_any_public=policy.allow_any_public,
                allowed_ports=policy.ports,
                http_methods=policy.http_methods,
            )
            self._egress_policy = policy
            self._exec_env = build_proxy_env_vars(self._egress_proxy.proxy_url)
        else:
            if self._config.runtime.startswith(GVISOR_RUNTIME):
                # gVisor sets up its network stack when the sandbox starts and does not
                # take network interfaces added later, so the switch would silently do
                # nothing. Fail loudly instead; the sandbox stays offline (#295).
                msg = (
                    "This sandbox runs under gVisor, which cannot join a network after it "
                    f"starts. Start a new session with sandbox.network_mode = {policy.mode!r} "
                    "to use this network."
                )
                raise ValueError(msg)
            try:
                await self._open_egress(policy)
            except SandboxStartupError as exc:
                raise ValueError(str(exc)) from exc
            assert self._egress_network is not None  # noqa: S101
            assert self._egress_proxy is not None  # noqa: S101
            try:
                await asyncio.to_thread(self._attach_egress_network, container)
            except APIError as exc:
                await self._stop_egress_proxy()
                msg = f"Could not attach the sandbox to its egress network: {exc}"
                raise ValueError(msg) from exc
            self._exec_env = build_proxy_env_vars(self._egress_proxy.proxy_url)
        self._config = replace(
            self._config,
            network_mode=policy.mode if policy is not None else "off",
            allowed_egress_domains=list(extra_domains),
            network_enabled=False,
        )
        logger.info(
            "sandbox_network_mode_changed",
            policy=policy.describe() if policy is not None else "off",
        )
        return policy

    def _attach_egress_network(self, container: Container) -> None:
        assert self._egress_network is not None  # noqa: S101
        none_network = self._client.networks.get("none")
        with contextlib.suppress(APIError, NotFound):
            none_network.disconnect(container, force=True)
        self._egress_network.connect(container)

    def _create_egress_network(self) -> Network:
        network = self._client.networks.create(
            f"agent-forge-egress-{secrets.token_hex(6)}",
            driver="bridge",
            internal=True,
            labels={"agent-forge.role": "egress"},
        )
        network.reload()
        return network

    async def _stop_egress_proxy(self) -> None:
        if self._egress_proxy is not None:
            proxy = self._egress_proxy
            self._egress_proxy = None
            await proxy.stop()
        await self._remove_egress_network()

    async def _remove_egress_network(self) -> None:
        network = self._egress_network
        if network is None:
            return
        self._egress_network = None
        for attempt in range(_NETWORK_REMOVE_ATTEMPTS):
            try:
                await asyncio.to_thread(network.remove)
                return
            except NotFound:
                return
            except APIError as exc:
                # A container started with remove=True may still be detaching.
                if attempt == _NETWORK_REMOVE_ATTEMPTS - 1:
                    logger.warning("egress_network_remove_failed", error=str(exc))
                    return
                await asyncio.sleep(_NETWORK_REMOVE_DELAY_S)

    @staticmethod
    async def _stop_container_instance(container: Container) -> None:
        try:
            await asyncio.to_thread(container.stop, timeout=2)
        except NotFound:
            pass
        except APIError as exc:
            logger.warning("container_stop_error_forcing_remove", error=str(exc))
            try:
                await asyncio.to_thread(container.remove, force=True)
            except NotFound:
                pass
            except APIError as remove_exc:
                logger.warning("container_force_remove_error", error=str(remove_exc))

    def _cleanup_host_files(self) -> None:
        if self._setup_cache_dir is not None:
            shutil.rmtree(self._setup_cache_dir, ignore_errors=True)
            self._setup_cache_dir = None
        self._remove_passwd()

    def _remove_passwd(self) -> None:
        if self._passwd_path is not None:
            shutil.rmtree(os.path.dirname(self._passwd_path), ignore_errors=True)
            self._passwd_path = None

    def _write_passwd(self, cfg: SandboxConfig) -> str:
        """Write the user database that the setup container and the sandbox both show."""
        home = self._build_environment(cfg)["HOME"]
        try:
            workspaces = live_workspaces.live_paths(None)
        except OSError as exc:
            msg = f"The sandbox could not find out which other sandboxes are running: {exc}"
            raise MountsRefusedError(msg) from exc
        if self._repo_real is not None:
            workspaces.append(self._repo_real)
        return write_container_passwd(
            self._host_uid, self._host_gid, home, [os.path.realpath(path) for path in workspaces]
        )

    async def stop(self) -> None:
        """Stop and remove the sandbox container."""
        if self._container is None:
            self._forget_live()
            await self._stop_egress_proxy()
            self._cleanup_host_files()
            self._state = SandboxState.STOPPED
            return

        try:
            await self.close_all_sessions()
            await self._stop_container_instance(self._container)
        finally:
            self._container = None
            self._repo_path = None
            self._forget_live()
            await self._stop_egress_proxy()
            self._cleanup_host_files()
            self._shell = "bash"
            self._state = SandboxState.STOPPED
            logger.info("sandbox_stopped")

    async def is_alive(self) -> bool:
        """Check if the sandbox container is still running."""
        if self._container is None:
            return False
        try:
            await asyncio.to_thread(self._container.reload)
            status: str = self._container.status
            return status == "running"
        except (NotFound, APIError):
            self._state = SandboxState.STOPPED
            return False

    async def listening_ports(self) -> set[int]:
        """Ports that servers in the container listen on (its own network namespace)."""
        if self._container is None:
            return set()
        result = await self.exec("cat /proc/net/tcp /proc/net/tcp6 2>/dev/null", timeout_seconds=10)
        return parse_listening_ports(result.stdout)

    async def stop_listener(self, port: int) -> bool:
        """Stop the container processes listening on *port* (TERM, then KILL)."""
        if self._container is None:
            return False
        command = f"python3 -c {shlex.quote(STOP_LISTENER_SCRIPT)} {int(port)}"
        result = await self.exec(command, timeout_seconds=15)
        if result.exit_code != 0:
            msg = f"could not stop the server on port {port}: {result.stderr.strip()[:200]}"
            raise RuntimeError(msg)
        return result.stdout.strip() not in ("", "0")

    async def open_port(self, port: int) -> PortStream:
        """Relay a connection to *port* through ``docker exec``; works with the network off."""
        if self._container is None:
            msg = "Sandbox is not running"
            raise RuntimeError(msg)
        container_id = str(self._container.id)

        def _start_relay() -> tuple[Any, Any]:
            created = self._client.api.exec_create(
                container_id,
                ["sh", "-c", RELAY_SCRIPT],
                stdin=True,
                stdout=True,
                stderr=False,
                tty=False,
                user=f"{self._host_uid}:{self._host_gid}",
                environment=relay_env(port),
            )
            sock = self._client.api.exec_start(created["Id"], socket=True, tty=False)
            return getattr(sock, "_sock", sock), sock

        raw_sock, owner = await asyncio.to_thread(_start_relay)
        return DockerExecPortStream(raw_sock, keepalive=owner)

    # ------------------------------------------------------------------
    # Execution
    # ------------------------------------------------------------------

    @staticmethod
    def _is_missing_bash(message: str) -> bool:
        lower = message.lower()
        return "bash" in lower and any(
            marker in lower for marker in ("not found", "no such file", "executable file not found")
        )

    async def _run_shell_command(
        self,
        container: Container,
        shell: str,
        command: str,
        timeout_seconds: int,
    ) -> tuple[ExecResult, bool]:
        sink = current_sink()
        user = f"{self._host_uid}:{self._host_gid}"
        exec_id = new_exec_id()
        environment = {**self._exec_env, EXEC_ID_VAR: exec_id}
        argv = [shell, "-c", command]
        output: object
        call: Coroutine[Any, Any, Any]
        if sink is None:
            call = asyncio.to_thread(
                container.exec_run, argv, demux=True, user=user, environment=environment
            )
        else:
            push = threadsafe_sink(sink, asyncio.get_running_loop())
            call = asyncio.to_thread(_stream_exec, container, argv, user, push, environment)
        running = asyncio.ensure_future(call)
        try:
            exit_code, output = await asyncio.wait_for(
                asyncio.shield(running), timeout=timeout_seconds
            )
        except TimeoutError:
            await self._end_exec(container, shell, exec_id, running)
            return (
                ExecResult(
                    exit_code=124,
                    stdout="",
                    stderr=f"Command timed out after {timeout_seconds}s",
                ),
                False,
            )
        except asyncio.CancelledError:
            await self._end_exec(container, shell, exec_id, running)
            raise
        except APIError as exc:
            err_msg = str(exc)
            return (
                ExecResult(exit_code=1, stdout="", stderr=f"Docker exec error: {err_msg}"),
                shell == "bash" and self._is_missing_bash(err_msg),
            )

        output_tuple = cast("tuple[bytes | None, bytes | None] | None", output)
        stdout_raw, stderr_raw = output_tuple or (None, None)
        normalized_exit_code = int(exit_code) if exit_code is not None else 1
        stdout_text = (stdout_raw or b"").decode("utf-8", errors="replace")
        stderr_text = (stderr_raw or b"").decode("utf-8", errors="replace")
        missing_bash = (
            shell == "bash"
            and normalized_exit_code in (126, 127)
            and not stdout_text
            and self._is_missing_bash(stderr_text)
        )
        return ExecResult(normalized_exit_code, stdout_text, stderr_text), missing_bash

    async def _end_exec(
        self, container: Container, shell: str, exec_id: str, running: asyncio.Future[Any]
    ) -> None:
        """Kill the processes of the exec *exec_id* and wait for its reader to end.

        Docker has no call that stops an exec, so a second exec kills it. The
        first may still be starting when the stop comes: look again until the
        reader is done.
        """
        user = f"{self._host_uid}:{self._host_gid}"
        argv = [shell, "-c", kill_script(exec_id)]
        deadline = time.monotonic() + _END_EXEC_SECONDS
        while not running.done() and time.monotonic() < deadline:
            killer = asyncio.ensure_future(
                asyncio.to_thread(container.exec_run, argv, user=user, demux=True)
            )
            await asyncio.wait({killer}, timeout=_END_EXEC_SECONDS)
            if killer.done() and (error := killer.exception()) is not None:
                logger.warning("sandbox_exec_kill_failed", error=str(error))
                break  # the container is gone, and its processes with it
            await asyncio.wait({running}, timeout=0.2)
        if running.done():
            running.exception()  # its outcome no longer matters
        else:
            logger.warning("sandbox_exec_still_running", exec_id=exec_id)
            running.add_done_callback(lambda done: done.cancelled() or done.exception())

    async def _exec_container_with_fallback(
        self,
        container: Container,
        command: str,
        *,
        timeout_seconds: int,
    ) -> tuple[ExecResult, bool]:
        result, retry_with_sh = await self._run_shell_command(
            container, self._shell, command, timeout_seconds
        )
        if retry_with_sh:
            self._shell = "sh"
            result, _ = await self._run_shell_command(container, "sh", command, timeout_seconds)
        return result, retry_with_sh

    async def exec(
        self,
        command: str,
        *,
        timeout_seconds: int = 30,
    ) -> ExecResult:
        """Execute a command inside the running sandbox."""
        self._ensure_running()
        assert self._container is not None  # noqa: S101
        result, _ = await self._exec_container_with_fallback(
            self._container,
            command,
            timeout_seconds=timeout_seconds,
        )
        return explain_full_sandbox(result, self._config.memory_limit)

    async def read_file(self, path: str) -> str:
        """Read a file from the sandbox filesystem."""
        result = await self.exec(f"cat {shlex.quote(path)}")
        if result.exit_code != 0:
            msg = f"File not found in sandbox: {path}"
            raise FileNotFoundError(msg)
        return result.stdout

    async def write_file(self, path: str, content: str) -> None:
        """Write content to a file inside the sandbox."""
        # Create parent directories first
        parent = "/".join(path.rsplit("/", 1)[:-1])
        if parent:
            mkdir_result = await self.exec(f"mkdir -p {shlex.quote(parent)}")
            if mkdir_result.exit_code != 0:
                msg = f"Failed to create parent directory: {parent} — {mkdir_result.stderr}"
                raise OSError(msg)

        # Pass content via quoted shell argument
        self._ensure_running()
        assert self._container is not None  # noqa: S101

        escaped = shlex.quote(content)
        result = await self.exec(f"printf %s {escaped} > {shlex.quote(path)}")
        if result.exit_code != 0:
            msg = f"Failed to write file: {path} — {result.stderr}"
            raise OSError(msg)

    async def start_session(
        self,
        command: str,
        *,
        pty: bool = True,
        max_duration_seconds: int | None = None,
        wait_seconds: float = 0.5,
        max_bytes: int = 32 * 1024,
    ) -> SessionSnapshot:
        """Start a resumable PTY or pipe session inside the running container."""
        self._ensure_running()
        assert self._sessions is not None  # noqa: S101
        return await self._sessions.start(
            command,
            pty_enabled=pty,
            max_duration_seconds=max_duration_seconds,
            initial_wait_seconds=wait_seconds,
            max_bytes=max_bytes,
        )

    # ------------------------------------------------------------------
    # Internals
    # ------------------------------------------------------------------

    def _ensure_running(self) -> None:
        """Raise if the sandbox is not in RUNNING state."""
        if self._state != SandboxState.RUNNING or self._container is None:
            msg = "Sandbox is not running. Call start() first."
            raise RuntimeError(msg)

    def _resolve_published_ports(self, cfg: SandboxConfig) -> dict[str, tuple[str, int]]:
        if not cfg.published_ports:
            return {}
        try:
            ports = parse_published_ports(cfg.published_ports)
        except ValueError as exc:
            raise SandboxStartupError(str(exc)) from exc
        if not cfg.network_enabled:
            msg = "Publishing sandbox ports requires sandbox.network_enabled=True (--network)."
            raise SandboxStartupError(msg)
        return ports

    def _engine_cpus(self, limit: float) -> float:
        """*limit*, or every CPU Docker has when it has fewer: it refuses to start on more."""
        try:
            available = self._client.info().get("NCPU")
        except Exception:  # noqa: BLE001 — the engine reports its own problem at start
            return limit
        return min(limit, available) if isinstance(available, int) and available > 0 else limit

    def _build_container_run_kwargs(
        self,
        *,
        image: str,
        cfg: SandboxConfig,
        repo_path: str,
        network_enabled: bool,
        published_ports: dict[str, tuple[str, int]],
        setup_cache_dir: str | None,
    ) -> dict[str, Any]:
        proxy_active = self._egress_proxy is not None and self._egress_proxy.bound_port is not None
        # An explicit network mode wins over network_enabled; only the legacy
        # configuration (no mode, no allowlist) gets the unproxied bridge network.
        legacy_open = network_enabled and not cfg.network_mode and not cfg.allowed_egress_domains
        effective_network = legacy_open or proxy_active
        # /cache is a folder kept from setup or a tmpfs of its own, never both.
        tmpfs = self._build_tmpfs(mount_cache_tmpfs=setup_cache_dir is None)
        environment = self._build_environment(cfg)
        binds = self._binds(cfg, repo_path, setup_cache_dir)
        self._requested_binds = binds

        run_kwargs: dict[str, Any] = {
            "image": image,
            "entrypoint": "",
            # Full paths: PATH can name folders that project code wrote to.
            "command": list(_IDLE_COMMAND),
            "detach": True,
            "init": True,
            "remove": True,
            "read_only": True,
            "cap_drop": ["ALL"],
            "security_opt": ["no-new-privileges"],
            "pids_limit": 256,
            "tmpfs": tmpfs,
            "nano_cpus": int(self._engine_cpus(cfg.cpu_limit) * 1e9),
            "mem_limit": cfg.memory_limit,
            "environment": environment,
            # Bind mounts, not volumes: a missing source fails instead of being created.
            "mounts": [
                Mount(bind.target, bind.source, type="bind", read_only=bind.read_only)
                for bind in binds
            ],
            "working_dir": cfg.workspace_path,
            "user": f"{self._host_uid}:{self._host_gid}",
            # Lets a later process stop this container if this one dies.
            "labels": {
                OWNER_LABEL: owner_label(),
                WORKSPACE_LABEL: self._repo_real or os.path.realpath(repo_path),
            },
        }
        if cfg.runtime:
            run_kwargs["runtime"] = cfg.runtime
        if proxy_active and self._egress_network is not None:
            # Enforced allowlist: the internal network's only reachable host is the proxy.
            run_kwargs["network"] = self._egress_network.name
        elif not effective_network:
            run_kwargs["network_mode"] = "none"
        elif published_ports:
            run_kwargs["ports"] = published_ports
        return run_kwargs

    async def commands_left(self) -> bool | None:
        """Whether the container runs more than its own idle loop."""
        if self._container is None:
            return False
        try:
            found = await asyncio.to_thread(self._container.top, ps_args="-eo pid,ppid,stat,args")
            rows = [[str(cell) for cell in row] for row in found["Processes"]]
            return _runs_more_than_idle([(p, up, st, args) for p, up, st, args in rows])
        except Exception:  # noqa: BLE001 - an unreadable list tells nothing
            return None

    def _binds(self, cfg: SandboxConfig, repo_path: str, setup_cache_dir: str | None) -> list[Bind]:
        """Return every host path a container shows, the workspace first."""
        root = self._repo_real or os.path.realpath(repo_path)
        binds = [Bind(repo_path, cfg.workspace_path, read_only=False, walk=root)]

        def outside(source: str, target: str, *, read_only: bool) -> None:
            binds.append(Bind(source, target, read_only, walk=os.path.realpath(source)))

        if setup_cache_dir is not None:
            outside(setup_cache_dir, "/cache", read_only=False)
        git_dir = linked_worktree_git_dir(repo_path)
        if git_dir is not None:
            outside(git_dir, git_dir, read_only=True)
        inside: list[tuple[str, str, bool]] = []
        pinned = pinned_git_marker(repo_path)
        if pinned is not None:
            inside.append((pinned[0], ".git", not pinned[1]))
        protected = protected_workspace_paths(repo_path)
        inside.extend((host, name, False) for host, name in pinned_parents(repo_path, protected))
        inside.extend((host, rel, True) for host, rel in protected)
        self._note_read_only(rel for _, rel, read_only in inside if read_only)
        binds.extend(
            Bind(host, f"{cfg.workspace_path}/{rel}", read_only, walk=os.path.join(root, rel))
            for host, rel, read_only in inside
        )
        if self._passwd_path is not None:
            # Programs that ask the user database for their home find the sandbox HOME.
            outside(self._passwd_path, container_mounts.USER_DATABASE, read_only=True)
        for name, source in ready_git_folders(root, cfg.git_folders):
            place = f"{cfg.workspace_path}/{name}/.git"
            # As asked for: this source was made without links, so one found later is wrong.
            binds.append(Bind(source, place, read_only=False, walk=source, foreign=True))
        return binds

    def _daemon_is_local(self) -> bool:
        """Whether the daemon runs on this computer, outside a virtual machine.

        Only then do host and container name the same files the same way, so
        that every bind can be confirmed.
        """
        if platform.system() != "Linux":
            return False
        if str(getattr(self._client.api, "base_url", "")) != _LOCAL_SOCKET_URL:
            return False  # reached over TCP or SSH
        try:
            system = str(self._client.info().get("OperatingSystem", ""))
        except Exception:  # noqa: BLE001 - an unreadable daemon is treated as the strict case
            return True
        return "Docker Desktop" not in system

    def _neighbours(self, own: frozenset[str]) -> list[str]:
        """Return the folder of every other running sandbox that can be found.

        The records of this computer, plus the workspaces of sandbox containers
        on the daemon: those also cover a container whose owner died, an older
        release and another computer using the same daemon.

        Raises:
            MountsRefusedError: The answer cannot be had. "Nobody" would be a guess.
        """
        try:
            found = live_workspaces.live_paths(self._live_token)
            # ignore_removed: a sandbox that stops during the listing is not an error.
            listed = self._client.containers.list(
                filters={"label": OWNER_LABEL}, ignore_removed=True
            )
            for container in listed:
                if container.id in own:
                    continue
                labelled = (container.labels or {}).get(WORKSPACE_LABEL)
                if isinstance(labelled, str) and labelled:
                    found.append(labelled)
                    continue
                # A release without the label: the source the daemon reports.
                attrs = container.attrs or {}
                workdir = (attrs.get("Config") or {}).get("WorkingDir")
                found.extend(
                    str(mount.get("Source"))
                    for mount in attrs.get("Mounts") or []
                    if mount.get("Type") == "bind" and mount.get("Destination") == workdir
                )
        except (OSError, APIError) as exc:
            msg = f"The sandbox could not find out which other sandboxes are running: {exc}"
            raise MountsRefusedError(msg) from exc
        return found

    async def _run_checked(
        self, run_kwargs: dict[str, Any], cfg: SandboxConfig, neighbours: list[str]
    ) -> Container:
        """Create a container and return it only once its mounts are accepted.

        Args:
            run_kwargs: From :meth:`_build_container_run_kwargs`, just built.
            cfg: The sandbox configuration.
            neighbours: :meth:`_neighbours` as read before the binds were built.
        """
        while True:
            try:
                created = await asyncio.to_thread(lambda: self._client.containers.run(**run_kwargs))
                break
            except APIError as exc:
                # Each time leaves something out, so this ends.
                if not self._drop_unseen(run_kwargs, exc):
                    raise
        binds = self._requested_binds
        assert created is not None  # noqa: S101
        try:
            await self._confirm_mounts(created, binds, cfg, neighbours)
        except BaseException:
            # Also a cancelled start: nothing else knows this container yet.
            await asyncio.shield(self._stop_container_instance(created))
            raise
        return cast("Container", created)

    def _drop_unseen(self, run_kwargs: dict[str, Any], exc: APIError) -> bool:
        """Leave out what the harness made when *exc* says that Docker does not find it.

        A Docker with a temporary folder of its own, or on another computer, sees the
        project but not these files. The container then shows the image's own user
        database, on its read-only root, or no git data in the inner repositories.
        No other mount is ever left out.
        """
        said = str(exc.explanation or "").rstrip()
        if _MISSING_SOURCE not in said:
            return False
        git = [bind for bind in self._requested_binds if bind.foreign]
        if any(said.endswith(bind.source) for bind in git):
            logger.warning(
                "sandbox_git_folders_not_shown",
                detail="Docker cannot read this computer's temporary folder, so the "
                "repositories inside the project have no git data.",
            )
            self._leave_out(run_kwargs, {bind.target for bind in git})
            return True
        path = self._passwd_path
        if path is None or not said.endswith(path):
            return False
        logger.warning(
            "sandbox_user_database_not_shown",
            detail="Docker cannot read this computer's temporary folder, so programs that ask "
            "the user database for their home get the image's home, not $HOME.",
        )
        self._leave_out(run_kwargs, {container_mounts.USER_DATABASE})
        self._remove_passwd()
        return True

    def _leave_out(self, run_kwargs: dict[str, Any], targets: set[str]) -> None:
        run_kwargs["mounts"] = [m for m in run_kwargs["mounts"] if m["Target"] not in targets]
        self._requested_binds = [b for b in self._requested_binds if b.target not in targets]

    async def _confirm_mounts(
        self,
        container: Container,
        binds: list[Bind],
        cfg: SandboxConfig,
        neighbours: list[str],
    ) -> None:
        """Raise :class:`MountsRefusedError` unless *container* may be used.

        Runs before anything else in the container. See
        :mod:`agent_forge.sandbox.container_mounts` for the rules.
        """

        def _probe() -> str:
            result = container.exec_run(
                container_mounts.probe_command(binds),
                workdir="/",
                environment=container_mounts.PROBE_ENVIRONMENT,
                user=f"{self._host_uid}:{self._host_gid}",
                demux=True,
            )
            answer = getattr(result, "output", None)
            stdout = answer[0] if isinstance(answer, tuple) else answer
            return stdout.decode("utf-8", errors="replace") if isinstance(stdout, bytes) else ""

        try:
            output = await asyncio.wait_for(
                asyncio.to_thread(_probe), timeout=_MOUNT_PROBE_TIMEOUT_S
            )
        except (APIError, TimeoutError, OSError) as exc:
            logger.warning("sandbox_mount_probe_failed", error=str(exc))
            output = ""
        verdict = container_mounts.judge(
            output,
            binds,
            cfg.workspace_path,
            await asyncio.to_thread(container_mounts.host_identities, binds),
        )
        # A devcontainer can name a shipped image and still set its environment.
        stock_image = (
            not cfg.dockerfile
            and cfg.toolchain != "devcontainer"
            and cfg.image.strip() in BUNDLED_DOCKERFILES
        )
        self._mounts_confirmed = verdict.confirmed and stock_image
        if self._mounts_confirmed:
            return
        # A sandbox that ran while the container was created counts, even if it has stopped.
        own = frozenset({str(container.id)})
        live = [*neighbours, *await asyncio.to_thread(self._neighbours, own)]
        root = binds[0].walk
        outside = [bind.walk for bind in binds[1:] if not bind.walk.startswith(root + os.sep)]
        git_bind = next((bind for bind in binds[1:] if bind.target == bind.source), None)
        above = live_workspaces.able_to_rename(
            live, root, outside, git_dir=git_bind.walk if git_bind is not None else None
        )
        problem = container_mounts.refusal(
            verdict,
            local_daemon=await asyncio.to_thread(self._daemon_is_local),
            stock_image=stock_image,
            sharing=live_workspaces.sharing(live, root),
            above=above,
        )
        if problem is not None:
            logger.warning("sandbox_mounts_refused", wrong=list(verdict.wrong))
            raise MountsRefusedError(problem)
        logger.warning(
            "sandbox_mounts_unconfirmed",
            stock_image=stock_image,
            inside=list(verdict.unknown_inside),
            outside=list(verdict.unknown_outside),
        )

    def _build_environment(self, cfg: SandboxConfig) -> dict[str, str]:
        environment = sanitize_sandbox_env(cfg.env_vars)
        apply_sandbox_cache_env(environment, use_cache=True)
        # /tmp is small and its files cannot be run. Build tools compile into the
        # temporary folder and run the result, so it sits next to the caches,
        # where both already hold.
        environment.setdefault("TMPDIR", CACHE_TEMP_DIR)
        if self._egress_proxy is not None and self._egress_proxy.bound_port is not None:
            environment.update(build_proxy_env_vars(self._egress_proxy.proxy_url))
        return environment

    def _build_tmpfs(self, *, mount_cache_tmpfs: bool) -> dict[str, str]:
        """Build the in-memory folders, which count against the container's memory.

        ``/cache`` is there with the network off too: the network can open while the
        sandbox runs, and downloads and builds then need the room (#981).
        """
        tmpfs = {"/tmp": self._tmpfs_options(size=TMP_SIZE, executable=False)}  # noqa: S108
        if mount_cache_tmpfs:
            tmpfs["/cache"] = self._tmpfs_options(size=CACHE_SIZE, executable=True)
            # TMPDIR must exist before the first command, and nothing can create a
            # folder in a tmpfs before the container starts.
            tmpfs[CACHE_TEMP_DIR] = self._tmpfs_options(size=CACHE_SIZE, executable=True)
        return tmpfs

    def _tmpfs_options(self, *, size: str, executable: bool) -> str:
        exec_flag = "exec" if executable else "noexec"
        return (
            f"rw,{exec_flag},nosuid,nodev,size={size},"
            f"uid={self._host_uid},gid={self._host_gid},mode=1777"
        )


def _stream_exec(
    container: Container,
    argv: list[str],
    user: str,
    push: OutputSink,
    environment: dict[str, str] | None = None,
) -> tuple[int | None, tuple[bytes, bytes]]:
    """Run ``argv`` in ``container`` and push output chunks as they arrive.

    Returns the same shape as ``Container.exec_run(..., demux=True)``. Runs in
    a worker thread.
    """
    client = container.client
    if client is None:  # pragma: no cover - a model from a live client always has one
        msg = "container has no Docker client"
        raise APIError(msg)
    api = client.api
    exec_id = api.exec_create(
        container.id, argv, stdout=True, stderr=True, user=user, environment=environment
    )["Id"]
    stdout: list[bytes] = []
    stderr: list[bytes] = []
    decoders = (
        codecs.getincrementaldecoder("utf-8")(errors="replace"),
        codecs.getincrementaldecoder("utf-8")(errors="replace"),
    )
    for chunks in api.exec_start(exec_id, stream=True, demux=True):
        for chunk, sink_list, decoder in zip(chunks, (stdout, stderr), decoders, strict=True):
            if chunk:
                sink_list.append(chunk)
                text = decoder.decode(chunk)
                if text:
                    push(text)
    exit_code = api.exec_inspect(exec_id).get("ExitCode")
    return exit_code, (b"".join(stdout), b"".join(stderr))


def _build_hint(image: str) -> str:
    """How to get *image*: its ``make`` target when agent-forge ships it."""
    name = BUNDLED_DOCKERFILES.get(image)
    if name is None:
        return "Build or pull it, pass --sandbox-image, or use --sandbox-backend bwrap."
    target = "build-sandbox" + ("" if name == "Dockerfile" else "-" + name.split(".", 1)[1])
    return (
        f"Build it with `make {target}` in the agent-forge checkout (Studio offers to build "
        "it for you), pass --sandbox-image, or use --sandbox-backend bwrap."
    )


def _is_missing_image_error(exc: BaseException) -> bool:
    """Return True when Docker failed because the sandbox image does not exist."""
    if isinstance(exc, ImageNotFound):
        return True
    text = str(exc).lower()
    return "pull access denied" in text or "no such image" in text
