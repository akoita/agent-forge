"""Sandbox backend selection helpers."""

from __future__ import annotations

from typing import Final

import docker

from agent_forge.llm.errors import SandboxStartupError
from agent_forge.sandbox.base import Sandbox, SandboxConfig
from agent_forge.sandbox.bwrap import BwrapSandbox
from agent_forge.sandbox.docker import DockerSandbox
from agent_forge.sandbox.preflight import check_native

_VALID_BACKENDS: Final[set[str]] = {"auto", "bwrap", "docker", "native"}


def create_sandbox(config: SandboxConfig | None = None) -> Sandbox:
    """Create the configured sandbox backend.

    ``native`` picks the operating system's own sandbox (bubblewrap on Linux
    and WSL2) after a preflight, and refuses to start when it cannot work
    (ADR-039). ``auto`` prefers Docker when the daemon is reachable and
    otherwise uses the native sandbox under the same preflight. No value ever
    falls back to running commands unsandboxed.
    """

    cfg = config or SandboxConfig()
    backend = cfg.backend
    if backend not in _VALID_BACKENDS:
        msg = f"Unknown sandbox backend: {backend}"
        raise SandboxStartupError(msg)

    if backend == "docker":
        return DockerSandbox()
    if backend == "bwrap":
        return BwrapSandbox()
    if backend == "native":
        return _native_sandbox()
    if _docker_available():
        return DockerSandbox()
    native = check_native()
    if native.ok:
        return BwrapSandbox()
    msg = (
        "No sandbox can run on this machine: Docker is not reachable and the native "
        f"sandbox failed its check ({native.detail}). {native.hint}"
    ).strip()
    raise SandboxStartupError(msg)


def _native_sandbox() -> Sandbox:
    """Return the OS-native sandbox, or refuse with the fix (fail closed)."""
    native = check_native()
    if not native.ok:
        msg = f"The native sandbox cannot run here: {native.detail}. {native.hint}".strip()
        raise SandboxStartupError(msg)
    return BwrapSandbox()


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
