"""CPU, memory and process limits for bubblewrap sandbox commands.

Docker enforces limits with cgroups. bubblewrap does not, so each command is
started in a transient cgroup v2 scope through the user's systemd manager
(``systemd-run --user --scope``), with the same CPU, memory and process caps
as the Docker backend. Where no user systemd manager is available (some WSL
and container setups), commands get process and core-dump limits through
``prlimit`` and the sandbox reports that memory and CPU are not limited.
"""

from __future__ import annotations

import functools
import os
import re
import shutil
import subprocess
from dataclasses import dataclass
from typing import Final

PIDS_LIMIT: Final = 256
"""Process cap per command, matching the Docker backend's ``pids_limit``."""

_PROBE_TIMEOUT_SECONDS: Final = 10
_MEMORY_RE: Final = re.compile(r"^\s*(\d+(?:\.\d+)?)\s*([kmgt]?)b?\s*$", re.IGNORECASE)
_UNITS: Final = {"": 1, "k": 1024, "m": 1024**2, "g": 1024**3, "t": 1024**4}


@dataclass(frozen=True)
class LimitPlan:
    """How limits are applied on this machine."""

    method: str  # "cgroup" or "rlimit"
    memory: bool
    cpu: bool
    processes: bool

    def describe(self) -> str:
        """One line for status output."""
        if self.method == "cgroup":
            return "cgroup v2 scope: CPU, memory and process limits"
        return "rlimit only: process limit; memory and CPU are not limited"


def parse_memory(value: str) -> int:
    """Return bytes for a Docker-style size such as ``512m`` or ``2g``.

    Raises:
        ValueError: For an unparsable size.
    """
    match = _MEMORY_RE.match(value or "")
    if match is None:
        msg = f"Invalid memory limit {value!r}: use a size such as 512m or 2g"
        raise ValueError(msg)
    return int(float(match.group(1)) * _UNITS[match.group(2).lower()])


@functools.cache
def _systemd_scope_works() -> bool:
    systemd_run = shutil.which("systemd-run")
    if systemd_run is None:
        return False
    try:
        result = subprocess.run(  # noqa: S603 - fixed argv
            [systemd_run, "--user", "--scope", "--quiet", "--collect", "-p", "TasksMax=16", "true"],
            capture_output=True,
            timeout=_PROBE_TIMEOUT_SECONDS,
            check=False,
        )
    except (OSError, subprocess.TimeoutExpired):
        return False
    return result.returncode == 0


def limit_plan() -> LimitPlan:
    """Return how this machine can limit sandbox commands."""
    if _systemd_scope_works():
        return LimitPlan("cgroup", memory=True, cpu=True, processes=True)
    return LimitPlan("rlimit", memory=False, cpu=False, processes=os.geteuid() != 0)


def limit_prefix(*, cpu_limit: float, memory_limit: str) -> list[str]:
    """Argv prefix that starts a command under this sandbox's limits."""
    memory = parse_memory(memory_limit)
    if _systemd_scope_works():
        systemd_run = shutil.which("systemd-run") or "systemd-run"
        quota = max(1, round(cpu_limit * 100))
        return [
            systemd_run,
            "--user",
            "--scope",
            "--quiet",
            "--collect",
            "-p",
            f"MemoryMax={memory}",
            "-p",
            "MemorySwapMax=0",
            "-p",
            f"TasksMax={PIDS_LIMIT}",
            "-p",
            f"CPUQuota={quota}%",
            "--",
        ]
    prlimit = shutil.which("prlimit")
    if prlimit is None:
        return []
    args = [prlimit, "--core=0"]
    if os.geteuid() != 0:
        # RLIMIT_NPROC counts every process of the user, so leave room for theirs.
        args.append(f"--nproc={_user_process_count() + PIDS_LIMIT}")
    return [*args, "--"]


def _user_process_count() -> int:
    uid = os.getuid()
    count = 0
    try:
        entries = os.listdir("/proc")
    except OSError:
        return 0
    for entry in entries:
        if not entry.isdigit():
            continue
        try:
            if os.stat(f"/proc/{entry}").st_uid == uid:
                count += 1
        except OSError:
            continue
    return count
