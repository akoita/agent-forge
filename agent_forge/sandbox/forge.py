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

import dataclasses
import os
from pathlib import Path
from typing import TYPE_CHECKING, Final

from agent_forge.host_programs import find_program
from agent_forge.llm.errors import SandboxStartupError
from agent_forge.sandbox import live_workspaces
from agent_forge.sandbox.base import ExecResult, linked_worktree_git_dir
from agent_forge.sandbox.bwrap import BwrapSandbox, Launch
from agent_forge.sandbox.bwrap_netns import NamespaceHolder
from agent_forge.sandbox.launch_spec import LaunchSpec, to_json
from agent_forge.sandbox.mount_check import REFUSED_EXIT_CODE

if TYPE_CHECKING:
    from agent_forge.sandbox.base import SandboxConfig

BINARY_ENV: Final = "AGENT_FORGE_FORGE_SANDBOX"
"""Path of the ``forge-sandbox`` binary; otherwise it is looked up on PATH."""


class LaunchRefusedError(OSError):
    """A launch that would open a folder another running sandbox can rename."""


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
        self._workspace_id: tuple[int, int] | None = None

    async def start(self, repo_path: str, config: SandboxConfig | None = None) -> None:
        """Start the sandbox; the workspace folder is identified on its first launch."""
        self._workspace_id = None
        await super().start(repo_path, config)
        try:
            self._pin_sources(self._launch_spec("true"))
        except OSError as exc:  # a refusal, or the launch's own folders could not be made
            await self.stop()
            raise SandboxStartupError(str(exc)) from exc

    async def _run_command(
        self, command: str, *, timeout_seconds: int, setup: bool = False
    ) -> ExecResult:
        try:
            return await super()._run_command(command, timeout_seconds=timeout_seconds, setup=setup)
        except LaunchRefusedError as exc:
            return ExecResult(exit_code=REFUSED_EXIT_CODE, stdout="", stderr=str(exc))

    def _outside_sources(self, spec: LaunchSpec) -> list[str]:
        """Each name the launcher opens by path, and where that name leads now.

        No writable bind of the spec holds these. The launcher follows links
        there, so a sandbox above the name or above its target could change
        what is opened. Nothing is kept between launches: a name can come to
        lead elsewhere.
        """
        writable = [m.source for m in spec.mounts if m.kind in ("bind", "dev_bind") and m.source]
        found: dict[str, None] = {}
        for mount in spec.mounts:
            source = mount.source
            if source is None or any(
                source != root and source.startswith(root.rstrip(os.sep) + os.sep)
                for root in writable
            ):
                continue
            found[os.path.normpath(source)] = None
            found[os.path.realpath(source)] = None
        return list(found)

    def _pin_sources(self, spec: LaunchSpec) -> LaunchSpec:
        """Refuse while another sandbox could rename a source, and name the workspace.

        The launcher opens these folders by name. Only a sandbox running on a
        folder above one of them can put something else at that name.

        Raises:
            LaunchRefusedError: Such a sandbox is running, the record of running
                sandboxes cannot be read, or the workspace folder is gone.
        """
        assert self._repo_path is not None  # noqa: S101
        root = self._repo_path
        try:
            live = live_workspaces.live_paths(self._live_token)
        except OSError as exc:
            msg = (
                f"The record of running sandboxes cannot be read ({exc}), "
                "so this command was not started."
            )
            raise LaunchRefusedError(msg) from exc
        git_dir = linked_worktree_git_dir(root)
        git_forms = {os.path.normpath(git_dir), os.path.realpath(git_dir)} if git_dir else set()
        outside = [
            path for path in self._outside_sources(spec) if path != root and path not in git_forms
        ]
        # The main project's sandbox cannot rename its own ``.git``; each form of
        # that path is judged alone, so the other does not undo the exception.
        above = (
            [
                path
                for form in sorted(git_forms)
                for path in live_workspaces.able_to_rename(
                    live, root, [*outside, form], git_dir=form
                )
            ]
            if git_forms
            else live_workspaces.able_to_rename(live, root, outside)
        )
        if above:
            msg = (
                "Another sandbox is running on a folder that contains this one: "
                f"{above[0]}. Close it, or use the bubblewrap sandbox."
            )
            raise LaunchRefusedError(msg)
        if self._workspace_id is None:
            try:
                found = os.stat(root, follow_symlinks=False)
            except OSError as exc:
                msg = f"The project folder cannot be read ({exc}), so this command was not started."
                raise LaunchRefusedError(msg) from exc
            self._workspace_id = (found.st_dev, found.st_ino)
        mounts = tuple(
            dataclasses.replace(m, source_id=self._workspace_id)
            if m.kind == "bind" and m.source == self._repo_path
            else m
            for m in spec.mounts
        )
        return dataclasses.replace(spec, mounts=mounts)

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

        Raises:
            OSError: Another running sandbox could rename a folder this launch
                opens by name.
        """
        assert self._forge_path is not None  # noqa: S101
        spec = self._pin_sources(self._launch_spec(command, setup=setup))
        spec_fd = _memfd("forge-spec", to_json(spec))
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
