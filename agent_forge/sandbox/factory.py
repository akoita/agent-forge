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
_BACKENDS: Final[dict[str, type[Sandbox]]] = {"docker": DockerSandbox, "bwrap": BwrapSandbox}


def create_sandbox(config: SandboxConfig | None = None) -> Sandbox:
    """Create the configured sandbox backend.

    ``native`` picks the operating system's own sandbox (bubblewrap on Linux
    and WSL2) after a preflight, and refuses to start when it cannot work.
    ``auto``, the default, uses the native sandbox when its preflight passes
    and Docker otherwise, and refuses to start when neither works (ADR-039).
    No value ever falls back to running commands unsandboxed.
    """

    cfg = config or SandboxConfig()
    return _BACKENDS[resolve_backend(cfg.backend)]()


def resolve_backend(backend: str) -> str:
    """Return the concrete backend (``docker`` or ``bwrap``) *backend* selects.

    Raises:
        SandboxStartupError: For an unknown value, or when no sandbox can run.
    """
    if backend not in _VALID_BACKENDS:
        msg = f"Unknown sandbox backend: {backend}"
        raise SandboxStartupError(msg)
    if backend in {"docker", "bwrap"}:
        return backend
    native = check_native()
    if native.ok:
        return "bwrap"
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
