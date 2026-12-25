"""Check a sandbox's finished mount table before its command may start.

Bubblewrap looks up every bind source and destination by path while it builds
the root. A path inside the workspace can change between two lookups, because
a command already running there may rename it. So bubblewrap is told to wait
once the root is built (``--block-fd``), and :func:`problem_in` compares each
mount the sandbox got with the mount that was asked for. Only a table with no
surprise lets the command start; anything else stops the launch.

The comparison uses ``/proc/<pid>/mountinfo`` on both sides. A bind mount shows
the device and the path inside that device of what was mounted, whatever name
it was reached by, so a mount of the wrong object cannot look right.
"""

from __future__ import annotations

import asyncio
import contextlib
import json
import os
import posixpath
import re
import signal
from dataclasses import dataclass
from typing import TYPE_CHECKING

if TYPE_CHECKING:
    from collections.abc import Collection

#: Device nodes bubblewrap binds from the host into a ``--dev`` mount.
_DEV_NODES = ("null", "zero", "full", "random", "urandom", "tty")

#: Arguments each bubblewrap option takes, for the options the sandbox uses.
_OPTION_ARITY = {
    "--unshare-user": 0,
    "--unshare-net": 0,
    "--unshare-pid": 0,
    "--unshare-ipc": 0,
    "--unshare-uts": 0,
    "--unshare-cgroup-try": 0,
    "--disable-userns": 0,
    "--clearenv": 0,
    "--die-with-parent": 0,
    "--new-session": 0,
    "--cap-drop": 1,
    "--proc": 1,
    "--dev": 1,
    "--tmpfs": 1,
    "--dir": 1,
    "--remount-ro": 1,
    "--chdir": 1,
    "--seccomp": 1,
    "--info-fd": 1,
    "--block-fd": 1,
    "--setenv": 2,
    "--bind": 2,
    "--ro-bind": 2,
    "--dev-bind": 2,
}
_BIND_OPTIONS = frozenset({"--bind", "--ro-bind", "--dev-bind"})
_OCTAL_ESCAPE = re.compile(r"\\([0-7]{3})")


@dataclass(frozen=True)
class MountLine:
    """One line of ``mountinfo``: what is mounted (*device*, *root*) and where."""

    device: str
    root: str
    mount_point: str


@dataclass(frozen=True)
class Requested:
    """The mounts one bubblewrap command line asks for."""

    binds: tuple[tuple[str, str], ...]
    """``(source, destination)`` in command-line order."""
    dev_mounts: tuple[str, ...]
    """Destinations of ``--dev``."""


def _unescape(text: str) -> str:
    return _OCTAL_ESCAPE.sub(lambda m: chr(int(m.group(1), 8)), text)


def parse_mountinfo(text: str) -> list[MountLine]:
    """Parse the content of a ``mountinfo`` file; malformed lines are skipped."""
    lines: list[MountLine] = []
    for raw in text.splitlines():
        fields = raw.split(" ")
        if len(fields) < 5:  # id, parent, device, root, mount point
            continue
        lines.append(MountLine(fields[2], _unescape(fields[3]), _unescape(fields[4])))
    return lines


def requested_mounts(argv: list[str], bwrap_path: str) -> Requested:
    """Read the mounts out of a bubblewrap command line.

    Args:
        argv: The whole launch command; bubblewrap's options start after
            *bwrap_path* and end at ``--``.
        bwrap_path: The bubblewrap executable in *argv*.

    Raises:
        ValueError: An option is unknown here, so its mounts cannot be checked.
    """
    index = argv.index(bwrap_path) + 1
    binds: list[tuple[str, str]] = []
    dev_mounts: list[str] = []
    while index < len(argv) and argv[index] != "--":
        option = argv[index]
        arity = _OPTION_ARITY.get(option)
        if arity is None:
            msg = f"cannot check the mounts of bubblewrap option {option}"
            raise ValueError(msg)
        values = argv[index + 1 : index + 1 + arity]
        if option in _BIND_OPTIONS:
            binds.append((values[0], values[1]))
        elif option == "--dev":
            dev_mounts.append(values[0])
        index += 1 + arity
    return Requested(tuple(binds), tuple(dev_mounts))


def is_final(table: list[MountLine]) -> bool:
    """Whether *table* is a sandbox whose root is built.

    Bubblewrap builds the root under ``/newroot`` of a temporary file system
    and makes it ``/`` last, so exactly one mount at ``/`` with that root
    means every mount is in place.
    """
    roots = [line for line in table if line.mount_point == "/"]
    return len(roots) == 1 and roots[0].root == "/newroot"


def _below(path: str, parent: str) -> str | None:
    """*path* relative to *parent* when it is *parent* or inside it (``""`` for itself)."""
    if path == parent:
        return ""
    prefix = parent.rstrip("/") + "/"
    return path[len(prefix) :] if path.startswith(prefix) else None


def _join(base: str, rel: str) -> str:
    return posixpath.join(base, rel) if rel else base


def locate(path: str, host: list[MountLine]) -> tuple[str, str] | None:
    """The device and the path inside it of *path*, from the host's mount table.

    The lookup is by name only: the last mount whose mount point holds *path*
    most closely is the one on top.
    """
    best: MountLine | None = None
    best_rel = ""
    for line in host:
        rel = _below(path, line.mount_point)
        if rel is None:
            continue
        if best is None or len(line.mount_point) >= len(best.mount_point):
            best, best_rel = line, rel
    if best is None:
        return None
    return best.device, _join(best.root, best_rel)


def _expected_binds(
    requested: Requested,
    host: list[MountLine],
    workspace_source: str,
    exact_sources: Collection[str],
) -> dict[str, tuple[str, str]] | str:
    """What each destination must show: the bind itself and the host mounts below it."""
    expected: dict[str, tuple[str, str]] = {}
    for source, dest in requested.binds:
        # Paths in the workspace are compared as asked for: the sandbox never
        # binds through a link there. So are *exact_sources*, which the harness made
        # and knows by their real path. Elsewhere bubblewrap resolves links.
        inside = _below(source, workspace_source) is not None
        exact = inside or source in exact_sources
        real = source if exact else os.path.realpath(source)
        found = locate(real, host)
        if found is None:
            return f"the host mount of {source} is unknown"
        expected[dest] = found
        for line in host:
            rel = _below(line.mount_point, real)
            if rel:
                expected[_join(dest, rel)] = (line.device, line.root)
    return expected


def problem_in(
    table: list[MountLine],
    host: list[MountLine],
    requested: Requested,
    workspace_source: str,
    exact_sources: Collection[str] = (),
) -> str | None:
    """Why *table* is not the sandbox that was asked for, or ``None`` when it is.

    Args:
        table: The sandbox's mounts, once :func:`is_final`.
        host: The mounts of the process that started the sandbox.
        requested: The mounts on the bubblewrap command line.
        workspace_source: The workspace folder on the host.
        exact_sources: Sources outside the workspace that must not be links either.

    Every mount must be one of: a file system made inside the sandbox (its
    device does not exist on the host), a device node of a ``--dev`` mount, a
    requested bind showing exactly the requested object, or a host mount that
    lies below a requested source. Every requested bind must be there.
    """
    expected = _expected_binds(requested, host, workspace_source, exact_sources)
    if isinstance(expected, str):
        return expected
    host_devices = {line.device for line in host}
    devices = _expected_devices(requested, host)
    terminals = {line.device for line in host if line.mount_point == "/dev/pts"}
    consoles = {_join(dest, "console") for dest in requested.dev_mounts}

    seen: dict[str, tuple[str, str]] = {}
    for line in table:
        shown = (line.device, line.root)
        if line.device not in host_devices:
            continue
        if line.mount_point in devices:
            ok = devices[line.mount_point] == shown
        elif line.mount_point in consoles:
            ok = line.device in terminals
        else:
            ok = expected.get(line.mount_point) == shown
            seen[line.mount_point] = shown
        if not ok:
            kind = "mount" if line.mount_point in seen else "device"
            return f"unexpected {kind} at {line.mount_point}"
    missing = [dest for _source, dest in requested.binds if seen.get(dest) != expected[dest]]
    return f"the mount at {missing[0]} is missing" if missing else None


def _expected_devices(
    requested: Requested, host: list[MountLine]
) -> dict[str, tuple[str, str] | None]:
    """The host device node each ``--dev`` mount must show at each node's place."""
    return {
        _join(dest, node): locate(f"/dev/{node}", host)
        for dest in requested.dev_mounts
        for node in _DEV_NODES
    }


#: How long a sandbox may take to build its root before the launch is stopped.
_BUILD_TIMEOUT_SECONDS = 20.0
_POLL_SECONDS = 0.001

REFUSED_EXIT_CODE = 125
"""Exit code of a command that was not started because its mounts were wrong."""


def refusal_message(problem: str) -> str:
    """What the caller reads when a launch is stopped."""
    return (
        "The sandbox did not start this command: its mounts were not the ones asked for "
        f"({problem}). A path in the workspace changed while the sandbox was starting. "
        "Run the command again."
    )


class LaunchGate:
    """Holds one bubblewrap launch until its mount table is checked.

    Bubblewrap writes its sandbox process id to ``--info-fd`` and waits on
    ``--block-fd`` once the root is built. :meth:`admit` reads the id, checks
    the mounts and either lets the command start or kills the sandbox.
    Closing the gate without a decision would let the command start, so
    :meth:`admit` always decides first.
    """

    def __init__(self) -> None:
        self._info_read, self.info_fd = os.pipe()
        self.block_fd, self._block_write = os.pipe()
        self._pid: int | None = None

    @property
    def child_fds(self) -> tuple[int, int]:
        """The descriptors bubblewrap inherits: for ``--info-fd`` and ``--block-fd``."""
        return self.info_fd, self.block_fd

    def bwrap_options(self) -> list[str]:
        """The bubblewrap options that put this gate in front of the command."""
        return ["--info-fd", str(self.info_fd), "--block-fd", str(self.block_fd)]

    def close_child_ends(self) -> None:
        """Close this process's copies of the child's descriptors, after the spawn."""
        for name in ("info_fd", "block_fd"):
            fd = getattr(self, name)
            if fd >= 0:
                os.close(fd)
                setattr(self, name, -1)

    def _close(self) -> None:
        self.close_child_ends()
        for name in ("_info_read", "_block_write"):
            fd = getattr(self, name)
            if fd >= 0:
                os.close(fd)
                setattr(self, name, -1)

    def abandon(self) -> None:
        """Give up on a launch that never spawned; nothing waits on the gate."""
        self._close()

    async def _sandbox_pid(self) -> int | None:
        """The sandbox's first process, or ``None`` when bubblewrap ended before saying."""
        loop = asyncio.get_running_loop()
        os.set_blocking(self._info_read, False)
        buffer = b""
        while True:
            readable = asyncio.Event()
            loop.add_reader(self._info_read, readable.set)
            try:
                await readable.wait()
            finally:
                loop.remove_reader(self._info_read)
            try:
                chunk = os.read(self._info_read, 4096)
            except BlockingIOError:
                continue
            if not chunk:
                return None
            buffer += chunk
            with contextlib.suppress(ValueError, KeyError, TypeError):
                return int(json.loads(buffer)["child-pid"])

    async def _final_table(self, pid: int) -> list[MountLine] | str | None:
        """The sandbox's mounts once built; a problem; or ``None`` when it is gone."""
        loop = asyncio.get_running_loop()
        deadline = loop.time() + _BUILD_TIMEOUT_SECONDS
        while True:
            try:
                with open(f"/proc/{pid}/mountinfo", encoding="utf-8", errors="replace") as file:
                    table = parse_mountinfo(file.read())
            except OSError:
                return None
            if is_final(table):
                return table
            if loop.time() > deadline:
                return "the sandbox did not finish starting"
            await asyncio.sleep(_POLL_SECONDS)

    async def admit(
        self,
        argv: list[str],
        bwrap_path: str,
        workspace_source: str,
        exact_sources: Collection[str] = (),
    ) -> str | None:
        """Decide the launch: start the command, or stop the sandbox.

        Returns:
            ``None`` when the command may run (or bubblewrap already ended by
            itself), else the reason the sandbox was stopped.
        """
        problem: str | None = "the launch was interrupted"
        try:
            self._pid = await self._sandbox_pid()
            if self._pid is None:
                problem = None
                return None
            table = await self._final_table(self._pid)
            if table is None:
                problem = None
                return None
            if isinstance(table, str):
                problem = table
            else:
                with open("/proc/self/mountinfo", encoding="utf-8", errors="replace") as file:
                    host = parse_mountinfo(file.read())
                problem = problem_in(
                    table,
                    host,
                    requested_mounts(argv, bwrap_path),
                    workspace_source,
                    exact_sources,
                )
            if problem is None:
                os.write(self._block_write, b"1")
            return problem
        except ValueError as exc:
            problem = str(exc)
            return problem
        finally:
            # Kill before the gate closes: a closed gate reads as "go".
            if problem is not None and self._pid is not None:
                with contextlib.suppress(ProcessLookupError, PermissionError):
                    os.kill(self._pid, signal.SIGKILL)
            self._close()
