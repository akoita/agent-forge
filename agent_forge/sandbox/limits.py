"""CPU, memory and process limits for bubblewrap sandbox commands.

Docker enforces limits with cgroups. bubblewrap does not, so each command is
started in a transient cgroup v2 scope through the user's systemd manager
(``systemd-run --user --scope``), with the same CPU, memory and process caps
as the Docker backend. Where no user systemd manager is available (some WSL
and container setups), ``prlimit`` caps each process's writable memory
(``RLIMIT_DATA``), the user's process count and core dumps, and the sandbox
reports that the memory cap is per process and CPU is not limited.
"""

from __future__ import annotations

import functools
import os
import re
import subprocess
from dataclasses import dataclass
from typing import Final

from agent_forge.host_programs import find_program, program_path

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
        processes = "process limit, " if self.processes else ""
        return f"rlimit: {processes}memory per process; CPU not limited"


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
    systemd_run = find_program("systemd-run")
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


@functools.cache
def _systemd_run_expands_environment() -> bool:
    """Whether ``systemd-run`` takes ``--expand-environment`` (systemd 254+).

    Since systemd 258 a scope expands ``${NAME}`` and turns ``$$`` into ``$``
    in its command line by default, so the sandbox command would change before
    bash sees it (#947). Versions without the option never expand.
    """
    systemd_run = find_program("systemd-run")
    if systemd_run is None:
        return False
    try:
        result = subprocess.run(  # noqa: S603 - fixed argv
            [systemd_run, "--help"],
            capture_output=True,
            text=True,
            timeout=_PROBE_TIMEOUT_SECONDS,
            check=False,
        )
    except (OSError, subprocess.TimeoutExpired):
        return False
    return "--expand-environment" in result.stdout


def limit_plan() -> LimitPlan:
    """Return how this machine can limit sandbox commands."""
    if _systemd_scope_works():
        return LimitPlan("cgroup", memory=True, cpu=True, processes=True)
    return LimitPlan("rlimit", memory=True, cpu=False, processes=os.geteuid() != 0)


_BUS_VARS: Final = ("XDG_RUNTIME_DIR", "DBUS_SESSION_BUS_ADDRESS")


def launch_env() -> dict[str, str]:
    """Environment the limit wrapper itself needs.

    ``systemd-run --user`` finds the user's manager through these variables.
    They reach only the wrapper: bubblewrap clears the environment before the
    sandboxed command starts.
    """
    if not _systemd_scope_works():
        return {}
    return {name: os.environ[name] for name in _BUS_VARS if os.environ.get(name)}


def resolve_cpu_limit(setting: float | str, *, backend: str = "") -> float:
    """CPUs a sandbox may use: the setting, or half of this computer's for ``auto``.

    The other half keeps the computer usable. A remote machine is not this
    computer, and the user may pay for its size, so ``auto`` asks for one there.
    """
    if not isinstance(setting, str):
        return setting
    if backend == "remote":
        return 1.0
    return max(1.0, usable_cpus() / 2)


def usable_cpus() -> int:
    """CPUs this process may run on."""
    if hasattr(os, "sched_getaffinity"):
        return len(os.sched_getaffinity(0)) or 1
    return os.cpu_count() or 1


def limit_prefix(*, cpu_limit: float, memory_limit: str) -> list[str]:
    """Argv prefix that starts a command under this sandbox's limits."""
    memory = parse_memory(memory_limit)
    if _systemd_scope_works():
        systemd_run = program_path("systemd-run")
        quota = max(1, round(cpu_limit * 100))
        return [
            systemd_run,
            "--user",
            "--scope",
            "--quiet",
            "--collect",
            *(["--expand-environment=no"] if _systemd_run_expands_environment() else []),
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
    prlimit = find_program("prlimit")
    if prlimit is None:
        return []
    args = [prlimit, "--core=0", f"--data={memory}"]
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
