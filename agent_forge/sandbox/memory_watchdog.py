"""Memory cap for the macOS sandbox, enforced by sampling (#499).

macOS has no supported way to cap the memory of a process tree: it ignores
``RLIMIT_AS`` and ``RLIMIT_DATA``, and Apple's developer support confirms the
system "manages memory in terms of processes (not groups)" with no mechanism to
aggregate or enforce usage across them. Anthropic's open-source
sandbox-runtime documents no memory cap on macOS either.

So the Seatbelt sandbox watches each command instead. Every
:data:`SAMPLE_INTERVAL_SECONDS` it sums the physical footprint (the figure
Activity Monitor shows as "Memory") of the command's process tree and, over the
limit, kills the whole tree.

What this guards against, and what it does not:

- It stops runaway commands: a leaking test, an unbounded build, a script
  that allocates gigabytes.
- Memory can pass the limit for up to one sample interval before the kill.
- A process that deliberately leaves the tree (double fork plus ``setsid``)
  is no longer counted. Use the Docker backend when a hard cap is required.
"""

from __future__ import annotations

import asyncio
import contextlib
import ctypes
import os
import platform
import signal
from dataclasses import dataclass
from typing import TYPE_CHECKING, Final, Protocol

from agent_forge.observability import get_logger

if TYPE_CHECKING:
    from collections.abc import Callable

logger = get_logger("sandbox")

#: Seconds between two samples of a command's memory.
SAMPLE_INTERVAL_SECONDS: Final[float] = 0.05
_MAX_PIDS: Final[int] = 4096
_MAX_TREE: Final[int] = 4096
_RUSAGE_INFO_V0: Final[int] = 0


class MemorySampler(Protocol):
    """Reads a process tree and its memory. The macOS one uses ``libproc``."""

    def children(self, pid: int) -> list[int]:
        """Direct children of *pid*."""
        ...

    def group_members(self, pgid: int) -> list[int]:
        """Processes in process group *pgid*."""
        ...

    def footprint(self, pid: int) -> int:
        """Physical footprint of *pid* in bytes, or 0 if it is gone."""
        ...


class _RusageInfoV0(ctypes.Structure):
    _fields_ = [
        ("ri_uuid", ctypes.c_uint8 * 16),
        ("ri_user_time", ctypes.c_uint64),
        ("ri_system_time", ctypes.c_uint64),
        ("ri_pkg_idle_wkups", ctypes.c_uint64),
        ("ri_interrupt_wkups", ctypes.c_uint64),
        ("ri_pageins", ctypes.c_uint64),
        ("ri_wired_size", ctypes.c_uint64),
        ("ri_resident_size", ctypes.c_uint64),
        ("ri_phys_footprint", ctypes.c_uint64),
        ("ri_proc_start_abstime", ctypes.c_uint64),
        ("ri_proc_exit_abstime", ctypes.c_uint64),
    ]


class DarwinSampler:
    """:class:`MemorySampler` on ``libproc``, part of macOS's libSystem."""

    def __init__(self) -> None:
        lib = ctypes.CDLL("/usr/lib/libSystem.B.dylib", use_errno=True)
        self._list_children = lib.proc_listchildpids
        self._list_children.argtypes = [ctypes.c_int, ctypes.c_void_p, ctypes.c_int]
        self._list_children.restype = ctypes.c_int
        self._list_group = lib.proc_listpgrppids
        self._list_group.argtypes = [ctypes.c_int, ctypes.c_void_p, ctypes.c_int]
        self._list_group.restype = ctypes.c_int
        self._rusage = lib.proc_pid_rusage
        self._rusage.argtypes = [ctypes.c_int, ctypes.c_int, ctypes.c_void_p]
        self._rusage.restype = ctypes.c_int

    @staticmethod
    def _pids(fn: Callable[..., int], key: int) -> list[int]:
        buf = (ctypes.c_int * _MAX_PIDS)()
        if fn(key, buf, ctypes.sizeof(buf)) < 0:
            return []
        # The return value is a byte count on some releases and a pid count on
        # others; the zeroed buffer holds exactly the pids either way.
        return [pid for pid in buf if pid > 0]

    def children(self, pid: int) -> list[int]:
        """Direct children of *pid*."""
        return self._pids(self._list_children, pid)

    def group_members(self, pgid: int) -> list[int]:
        """Processes in process group *pgid*."""
        return self._pids(self._list_group, pgid)

    def footprint(self, pid: int) -> int:
        """Physical footprint of *pid* in bytes, or 0 if it is gone."""
        info = _RusageInfoV0()
        if self._rusage(pid, _RUSAGE_INFO_V0, ctypes.byref(info)) != 0:
            return 0
        return int(info.ri_phys_footprint)


def default_sampler() -> MemorySampler | None:
    """The sampler for this machine, or ``None`` off macOS or if libproc is missing."""
    if platform.system() != "Darwin":
        return None
    try:
        return DarwinSampler()
    except (OSError, AttributeError) as exc:
        logger.warning("memory_watchdog_unavailable", error=str(exc))
        return None


@dataclass(frozen=True)
class MemoryTrip:
    """A command the watchdog killed for using too much memory."""

    used_bytes: int
    limit_bytes: int

    def message(self) -> str:
        """One line for the agent, in the style of a shell error."""
        used = self.used_bytes // (1024 * 1024)
        limit = self.limit_bytes // (1024 * 1024)
        return (
            f"Killed: the command used {used} MiB of memory, over the sandbox's "
            f"{limit} MiB limit (sandbox.memory_limit)."
        )


def process_tree(sampler: MemorySampler, root: int) -> list[int]:
    """*root*, its descendants, and the members of its process group."""
    seen: set[int] = set()
    queue = [root, *sampler.group_members(root)]
    while queue and len(seen) < _MAX_TREE:
        pid = queue.pop()
        if pid in seen:
            continue
        seen.add(pid)
        queue.extend(sampler.children(pid))
    return sorted(seen)


def _kill(root: int, pids: list[int]) -> None:
    with contextlib.suppress(ProcessLookupError, PermissionError):
        os.killpg(root, signal.SIGKILL)
    for pid in pids:
        with contextlib.suppress(ProcessLookupError, PermissionError):
            os.kill(pid, signal.SIGKILL)


async def watch_memory(
    root: int,
    limit_bytes: int,
    sampler: MemorySampler,
    *,
    interval: float = SAMPLE_INTERVAL_SECONDS,
) -> MemoryTrip:
    """Sample *root*'s tree until it passes *limit_bytes*, then kill it.

    *root* must lead its own process group (``start_new_session=True``). The
    coroutine returns only after a kill; cancel it when the command ends.
    """
    while True:
        pids = process_tree(sampler, root)
        used = sum(sampler.footprint(pid) for pid in pids)
        if used > limit_bytes:
            _kill(root, pids)
            logger.warning(
                "sandbox_memory_limit_kill", pid=root, used_bytes=used, limit_bytes=limit_bytes
            )
            return MemoryTrip(used_bytes=used, limit_bytes=limit_bytes)
        await asyncio.sleep(interval)
