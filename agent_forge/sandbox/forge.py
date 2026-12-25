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
import errno
import os
from pathlib import Path
from typing import TYPE_CHECKING, Final

from agent_forge.host_programs import find_program
from agent_forge.llm.errors import SandboxStartupError
from agent_forge.sandbox import live_workspaces
from agent_forge.sandbox.base import ExecResult, linked_worktree_git_dir
from agent_forge.sandbox.bwrap import BwrapSandbox, Launch
from agent_forge.sandbox.bwrap_netns import NamespaceHolder
from agent_forge.sandbox.launch_spec import LaunchSpec, Mount, to_json
from agent_forge.sandbox.mount_check import REFUSED_EXIT_CODE

if TYPE_CHECKING:
    from agent_forge.sandbox.base import SandboxConfig

BINARY_ENV: Final = "AGENT_FORGE_FORGE_SANDBOX"
"""Path of the ``forge-sandbox`` binary; otherwise the copy in the installed wheel.

``PATH`` is never searched: the launcher runs outside the sandbox, so only a
binary the user named or the package shipped is used. Either one is found by
the same rule as other host programs (:mod:`agent_forge.host_programs`): never
inside a folder a sandbox can write."""

BUNDLED_BINARY: Final = Path(__file__).parent / "bin" / "forge-sandbox"
"""Where a Linux wheel holds the binary (see ``hatch_build.py``)."""


class LaunchRefusedError(OSError):
    """A launch that would open a folder another running sandbox can rename."""


def _identity(source: str | None, *, follow_links: bool) -> tuple[int, int]:
    """Device and inode of *source*, which the launcher must find when it opens it.

    Raises:
        LaunchRefusedError: *source* cannot be read. Without an identity the
            launcher would mount whatever appears at that name.
    """
    try:
        found = os.stat(source or "", follow_symlinks=follow_links)
    except OSError as exc:
        msg = f"{source} cannot be read ({exc.strerror or exc}), so this command was not started."
        raise LaunchRefusedError(msg) from exc
    return (found.st_dev, found.st_ino)


def _unlinked_identity(source: str) -> tuple[int, int]:
    """Device and inode of folder *source*, reached without following a link at any step.

    For a folder the harness made and knows by its real path, such as a git
    folder of ``SandboxConfig.git_folders``.

    Raises:
        LaunchRefusedError: *source* is not such a folder.
    """
    flags = getattr(os, "O_PATH", os.O_RDONLY) | os.O_DIRECTORY | os.O_NOFOLLOW
    try:
        if not os.path.isabs(source):
            raise NotADirectoryError(errno.ENOTDIR, "not a full path")
        handle = os.open(os.sep, flags)
        try:
            for part in filter(None, source.split(os.sep)):
                following = os.open(part, flags, dir_fd=handle)
                os.close(handle)
                handle = following
            found = os.fstat(handle)
        finally:
            os.close(handle)
    except OSError as exc:
        msg = (
            f"{source} is not a folder reached without links ({exc.strerror or exc}), "
            "so this command was not started."
        )
        raise LaunchRefusedError(msg) from exc
    return (found.st_dev, found.st_ino)


def _wanted_binary() -> str:
    """The path named by :data:`BINARY_ENV`, or else the copy in the installed package."""
    return os.environ.get(BINARY_ENV, "").strip() or str(BUNDLED_BINARY)


def forge_sandbox_path() -> str | None:
    """The ``forge-sandbox`` to run, or ``None`` when there is none to trust.

    A named path that is refused is not replaced by the copy in the package.
    """
    wanted = _wanted_binary()
    # A relative value or a bare name would be looked up, which never happens.
    return find_program(wanted) if os.path.isabs(wanted) else None


def forge_sandbox_missing() -> str:
    """Why :func:`forge_sandbox_path` has nothing, in words that hold no path."""
    wanted = _wanted_binary()
    if not os.path.isabs(wanted):
        return f"{BINARY_ENV} must hold a full path"
    if os.path.isfile(wanted) and os.access(wanted, os.X_OK):
        return (
            "forge-sandbox was found only inside the project, where the agent can write, "
            "so it is not used"
        )
    return "forge-sandbox is not installed"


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


class BubblewrapFallback(BwrapSandbox):
    """The bubblewrap sandbox, used because ``forge-sandbox`` was asked for and cannot run.

    It is chosen once, when the sandbox is created. It says why wherever the
    sandbox is described, so the choice is not only in a log.
    """

    def __init__(self, reason: str) -> None:
        super().__init__()
        self._fallback_reason = reason

    def describe(self) -> dict[str, str]:
        """The bubblewrap sandbox, and why the Rust launcher is not used."""
        info = super().describe()
        info["label"] = "OS sandbox (bubblewrap; forge-sandbox not used)"
        info["launcher"] = "bwrap"
        info["launcher_fallback"] = self._fallback_reason
        return info


class ForgeSandbox(BwrapSandbox):
    """The OS sandbox with the Rust launcher in place of ``nsenter`` and ``bwrap``."""

    def __init__(self) -> None:
        super().__init__()
        # Looked up at each start, once the project folder is on record.
        self._forge_path: str | None = None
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

    def _opened_by_name(self, spec: LaunchSpec) -> list[str]:
        """Each source the launcher opens by path: no writable bind of the spec holds it.

        A git folder is always one, and holds nothing: it is writable in the
        sandbox, but no other source is taken to be opened from inside it.
        """
        git = set(self._config.git_folders.values())
        writable = [
            m.source
            for m in spec.mounts
            if m.kind in ("bind", "dev_bind") and m.source and m.source not in git
        ]
        return [
            m.source
            for m in spec.mounts
            if m.source is not None
            and (
                m.source in git
                or not any(
                    m.source != root and m.source.startswith(root.rstrip(os.sep) + os.sep)
                    for root in writable
                )
            )
        ]

    def _outside_sources(self, spec: LaunchSpec) -> list[str]:
        """Each name the launcher opens by path, and where that name leads now.

        The launcher follows links there, so a sandbox above the name or above
        its target could change what is opened. Nothing is kept between
        launches: a name can come to lead elsewhere.
        """
        found: dict[str, None] = {}
        for source in self._opened_by_name(spec):
            found[os.path.normpath(source)] = None
            found[os.path.realpath(source)] = None
        return list(found)

    def _pin_sources(self, spec: LaunchSpec) -> LaunchSpec:
        """Identify each source, then refuse while another sandbox could rename one.

        The launcher opens these folders by name. Only a sandbox running on a
        folder above one of them can put something else at that name. The
        identities are taken first: a sandbox that changed a name before then
        and still runs is on the record and refuses the launch, and one that
        starts later ends in a mismatch in the launcher.

        Raises:
            LaunchRefusedError: Such a sandbox is running, the record of running
                sandboxes cannot be read, or a source cannot be read.
        """
        assert self._repo_path is not None  # noqa: S101
        root = self._repo_path
        if self._workspace_id is None:
            self._workspace_id = _identity(root, follow_links=False)
        by_name = set(self._opened_by_name(spec))
        git = set(self._config.git_folders.values())

        def _named(mount: Mount) -> Mount:
            if mount.source == root:
                return dataclasses.replace(mount, source_id=self._workspace_id)
            if mount.source in git:
                return dataclasses.replace(mount, source_id=_unlinked_identity(mount.source))
            if mount.source in by_name:
                found = _identity(mount.source, follow_links=True)
                return dataclasses.replace(mount, source_id=found)
            return mount

        mounts = tuple(_named(m) for m in spec.mounts)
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
        return dataclasses.replace(spec, mounts=mounts)

    def _check_launcher_tools(self) -> None:
        """Find the launcher, or refuse to start. Called by ``start``."""
        self._forge_path = forge_sandbox_path()
        if self._forge_path is None:
            msg = (
                f"{forge_sandbox_missing()}. Set {BINARY_ENV} to a copy outside the project, "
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
        # The name only: a session's description is shown to everyone who joins it.
        info["launcher"] = "forge-sandbox"
        return info
