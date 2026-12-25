"""The Linux OS sandbox launched by ``forge-sandbox``, the Rust binary (RFC-016).

Every decision stays in :class:`~agent_forge.sandbox.bwrap.BwrapSandbox`:
mounts, environment, network mode, limits and the seccomp program. Only the
launcher changes. Each command runs as ``forge-sandbox exec`` with the
:class:`~agent_forge.sandbox.launch_spec.LaunchSpec` and the seccomp program
on two descriptors, and the namespace holder is ``forge-sandbox holder``.
Neither ``bwrap`` nor ``nsenter`` is needed.

This path is experimental: bubblewrap stays the default until the
containment suite and the differential tests pass on both (#877).
"""

from __future__ import annotations

import os
from pathlib import Path
from typing import Final

from agent_forge.host_programs import find_program
from agent_forge.llm.errors import SandboxStartupError
from agent_forge.sandbox.bwrap import BwrapSandbox, Launch
from agent_forge.sandbox.bwrap_netns import NamespaceHolder
from agent_forge.sandbox.launch_spec import to_json

BINARY_ENV: Final = "AGENT_FORGE_FORGE_SANDBOX"
"""Path of the ``forge-sandbox`` binary; otherwise it is looked up on PATH."""


def forge_sandbox_path() -> str | None:
    """Where ``forge-sandbox`` is, or ``None`` when it is not installed."""
    configured = os.environ.get(BINARY_ENV, "").strip()
    if configured:
        return configured if os.access(configured, os.X_OK) else None
    return find_program("forge-sandbox")


def _memfd(name: str, data: bytes) -> int:
    """A descriptor holding *data*, read from its start; no size limit as with a pipe."""
    fd = os.memfd_create(name, os.MFD_CLOEXEC)
    try:
        os.write(fd, data)
        os.lseek(fd, 0, os.SEEK_SET)
        os.set_inheritable(fd, True)
    except BaseException:
        os.close(fd)
        raise
    return fd


class ForgeNamespaceHolder(NamespaceHolder):
    """The namespace holder, served by ``forge-sandbox holder``."""

    def __init__(self, binary: str) -> None:
        super().__init__(binary)
        self._binary = binary

    def _argv(self, control_fd: int) -> list[str]:
        return [self._binary, "holder", "--control-fd", str(control_fd)]


class ForgeSandbox(BwrapSandbox):
    """The OS sandbox with the Rust launcher in place of ``nsenter`` and ``bwrap``."""

    def __init__(self) -> None:
        super().__init__()
        self._forge_path = forge_sandbox_path()

    def _check_launcher_tools(self) -> None:
        if self._forge_path is None:
            msg = (
                f"The forge-sandbox launcher is not installed. Set {BINARY_ENV} to its path, "
                "or use the bubblewrap sandbox."
            )
            raise SandboxStartupError(msg)

    def _new_holder(self) -> NamespaceHolder:
        assert self._forge_path is not None  # noqa: S101
        return ForgeNamespaceHolder(self._forge_path)

    def _prepare_launch(self, command: str, *, setup: bool = False) -> Launch:
        """One ``forge-sandbox exec`` launch.

        It carries no gate: the launcher mounts each source from a handle it
        opened and checked, and follows no link inside the workspace, so there
        is no mount table to check afterwards.
        """
        assert self._forge_path is not None  # noqa: S101
        spec_fd = _memfd("forge-spec", to_json(self._launch_spec(command, setup=setup)))
        try:
            seccomp_fd = _memfd("forge-seccomp", self._seccomp)
        except BaseException:
            os.close(spec_fd)
            raise
        argv = [
            *self._limit_prefix,
            self._forge_path,
            "exec",
            "--spec-fd",
            str(spec_fd),
            "--seccomp-fd",
            str(seccomp_fd),
        ]
        return Launch(argv, (spec_fd, seccomp_fd))

    def describe(self) -> dict[str, str]:
        """The OS sandbox, its launcher and how its limits are enforced."""
        info = super().describe()
        info["label"] = "OS sandbox (forge-sandbox)"
        info["launcher"] = str(Path(self._forge_path)) if self._forge_path else "missing"
        return info
