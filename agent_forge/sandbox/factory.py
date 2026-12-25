"""Sandbox backend selection helpers."""

from __future__ import annotations

import platform
from pathlib import Path
from typing import Final

import docker

from agent_forge.host_programs import record_current_folder, sandbox_can_write
from agent_forge.llm.errors import SandboxStartupError
from agent_forge.observability import get_logger
from agent_forge.sandbox.base import Sandbox, SandboxConfig
from agent_forge.sandbox.bwrap import BwrapSandbox
from agent_forge.sandbox.docker import DockerSandbox
from agent_forge.sandbox.preflight import check_forge, check_native
from agent_forge.sandbox.remote import RemoteSandbox
from agent_forge.sandbox.seatbelt import SeatbeltSandbox

logger = get_logger("sandbox")

_VALID_BACKENDS: Final[set[str]] = {"auto", "bwrap", "docker", "native", "remote", "seatbelt"}
_BACKENDS: Final[dict[str, type[Sandbox]]] = {
    "docker": DockerSandbox,
    "bwrap": BwrapSandbox,
    "seatbelt": SeatbeltSandbox,
    "remote": RemoteSandbox,
}


def create_sandbox(config: SandboxConfig | None = None, *, repo_path: str | None = None) -> Sandbox:
    """Create the configured sandbox backend.

    ``native`` picks the operating system's own sandbox (bubblewrap on Linux
    and WSL2, Seatbelt on macOS) after a preflight, and refuses to start when it cannot work.
    ``auto``, the default, uses the native sandbox when its preflight passes
    and Docker otherwise, and refuses to start when neither works (ADR-039).
    ``remote`` runs commands on a machine a provider starts, such as an E2B
    microVM (ADR-047); ``auto`` never picks it, because it sends the project
    to a third party. No value ever falls back to running commands unsandboxed.

    Pass *repo_path*, the project the sandbox will run on: the checks here run
    host programs, and one found inside the project must not be used. Without
    it, work inside the project or have opened it first.
    """

    cfg = config or SandboxConfig()
    if repo_path is not None:
        sandbox_can_write(repo_path)
    backend = resolve_backend(cfg.backend, runtime=cfg.runtime)
    if backend == "bwrap" and cfg.launcher == "forge":
        return _linux_sandbox_with_forge()
    return _BACKENDS[backend]()


def launcher_fallback() -> str:
    """Why ``launcher = "forge"`` uses bubblewrap here, or an empty string when it does not."""
    forge = check_forge()
    return "" if forge.ok else f"{forge.detail}. {forge.hint}".strip()


def _linux_sandbox_with_forge() -> Sandbox:
    """The Linux OS sandbox on ``forge-sandbox``, or on bubblewrap when that cannot run.

    Both launchers apply the same mounts, network mode, limits and seccomp
    filter, so the fallback changes how a command starts, not what it may do.
    The choice is made here, once: a sandbox never changes its launcher, and a
    launch that the Rust launcher refuses is not tried again with bubblewrap.
    """
    # The check runs the launcher before any project is opened here, so a caller
    # that opened none still has the folder it works in on record.
    record_current_folder()
    reason = launcher_fallback()
    if reason:
        from agent_forge.sandbox.forge import BubblewrapFallback

        logger.warning("sandbox_launcher_fallback", wanted="forge", used="bwrap", reason=reason)
        return BubblewrapFallback(reason)
    from agent_forge.sandbox.forge import ForgeSandbox

    return ForgeSandbox()


def resolve_backend(backend: str, *, runtime: str = "") -> str:
    """Return the concrete backend (``docker``, ``bwrap``, ``seatbelt``, ``remote``) to use.

    A container *runtime* such as gVisor's ``runsc`` is a Docker option, so it
    makes ``auto`` choose Docker, and it is refused with a backend that cannot
    honor it rather than silently ignored (#295).

    Raises:
        SandboxStartupError: For an unknown value, or when no sandbox can run.
    """
    if backend not in _VALID_BACKENDS:
        msg = f"Unknown sandbox backend: {backend}"
        raise SandboxStartupError(msg)
    if runtime:
        return _backend_for_runtime(backend, runtime)
    if backend in {"docker", "bwrap", "seatbelt", "remote"}:
        return backend
    native = check_native()
    if native.ok:
        return _native_backend()
    if backend == "native":
        msg = f"The native sandbox cannot run here: {native.detail}. {native.hint}".strip()
        raise SandboxStartupError(msg)
    if _docker_available():
        return "docker"
    msg = (
        "No sandbox can run on this machine: the native sandbox failed its check "
        f"({native.detail}) and Docker is not reachable. {native.hint}"
    ).strip()
    raise SandboxStartupError(msg)


def _backend_for_runtime(backend: str, runtime: str) -> str:
    """Docker, when *backend* allows it; the runtime applies to Docker containers only."""
    if backend not in {"auto", "docker"}:
        msg = (
            f"sandbox.runtime = {runtime!r} needs the Docker backend, but sandbox.backend is "
            f"{backend!r}. Set sandbox.backend to 'docker' or 'auto', or clear sandbox.runtime."
        )
        raise SandboxStartupError(msg)
    if backend == "auto" and not _docker_available():
        msg = (
            f"sandbox.runtime = {runtime!r} runs sandboxes in Docker, and Docker is not "
            "reachable. Start Docker, or clear sandbox.runtime to use the native sandbox."
        )
        raise SandboxStartupError(msg)
    return "docker"


def _docker_available() -> bool:
    """Return True when the Docker daemon is reachable."""
    try:
        client = docker.from_env()
        try:
            client.ping()
        finally:
            close = getattr(client, "close", None)
            if callable(close):
                close()
    except Exception:  # noqa: BLE001
        return False
    return True


def _native_backend() -> str:
    return "seatbelt" if platform.system() == "Darwin" else "bwrap"


def shows_git_folders(backend: str, *, runtime: str = "") -> bool:
    """Whether *backend* shows ``SandboxConfig.git_folders``: only one with mounts can."""
    return resolve_backend(backend, runtime=runtime) in {"docker", "bwrap"}


def workspace_dir_for(backend: str, repo_path: str | None, *, runtime: str = "") -> str | None:
    """The folder the agent sees as its workspace, when it is not ``/workspace``.

    Seatbelt cannot remount the project, so the agent works on its real path
    (#480). Every other backend mounts it at ``/workspace`` and gets ``None``.
    """
    if not repo_path or runtime:
        return None  # a container runtime means Docker, which mounts /workspace
    if backend != "seatbelt" and (
        platform.system() != "Darwin" or backend not in {"auto", "native"}
    ):
        return None
    sandbox_can_write(repo_path)
    try:
        concrete = resolve_backend(backend)
    except SandboxStartupError:
        return None
    return str(Path(repo_path).resolve()) if concrete == "seatbelt" else None
