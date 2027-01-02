"""Stop sandbox containers left running by an agent-forge process that died.

A sandbox container stays up with a keep-alive loop until its owner stops it.
When the owner is killed (crash, ``kill -9``, a closed laptop lid that ends the
process), nothing stops it: it keeps running, with the workspace mounted
writable, and any background command the agent started keeps going.

Each container is labelled with its owner: host name, process id, and when that
process started. A service restarted in a container gets the same process id
again, and only the start tells it from the one that died. The first
sandbox a process starts stops every container whose owner is gone.
"""

from __future__ import annotations

import os
import socket
import threading
from pathlib import Path
from typing import Any

from agent_forge.observability import get_logger

logger = get_logger("sandbox")

#: Container label naming the process that owns the sandbox: ``<host>:<pid>``,
#: then ``:<start>`` where the system tells when a process started (Linux).
OWNER_LABEL = "agent-forge.owner"

_reaped = False
_reap_lock = threading.Lock()


def owner_label() -> str:
    """Return this process's owner value for :data:`OWNER_LABEL`."""
    pid = os.getpid()
    start = _started(pid)
    return f"{socket.gethostname()}:{pid}" + (f":{start}" if start else "")


def _started(pid: int) -> str:
    """When process *pid* started, in clock ticks since boot; ``""`` when unknown."""
    try:
        stat = Path(f"/proc/{pid}/stat").read_text(encoding="utf-8", errors="replace")
    except OSError:
        return ""
    # The command name, in brackets, can hold spaces and brackets itself.
    fields = stat.rpartition(")")[2].split()
    return fields[19] if len(fields) > 19 else ""


def owner_is_gone(value: str) -> bool:
    """Return True only when ``value`` names a process on this host that no longer exists.

    An owner on another host, an unreadable value, or a process this user may
    not signal counts as alive: the container is left alone.
    """
    host, *process = value.split(":")
    if host != socket.gethostname() or not process or not all(p.isdigit() for p in process):
        return False
    pid = int(process[0])
    start = _started(pid)
    if len(process) > 1 and start and start != process[1]:
        return True  # the number now belongs to a later process
    if pid == os.getpid():
        return False
    try:
        os.kill(pid, 0)
    except ProcessLookupError:
        return True
    except OSError:
        return False
    return False


def reap_orphaned_sandboxes(client: Any) -> int:
    """Stop sandbox containers whose owner process is gone; return how many.

    Args:
        client: A ``docker.DockerClient``.
    """
    stopped = 0
    for container in client.containers.list(filters={"label": OWNER_LABEL}):
        owner = str((container.labels or {}).get(OWNER_LABEL, ""))
        if not owner_is_gone(owner):
            continue
        try:
            container.stop(timeout=2)
        except Exception as exc:  # noqa: BLE001 - best effort; never block a new sandbox
            logger.warning(
                "orphan_sandbox_stop_failed", container=container.short_id, error=str(exc)
            )
            continue
        stopped += 1
        logger.info("orphan_sandbox_stopped", container=container.short_id, owner=owner)
    return stopped


def reap_orphaned_sandboxes_once(client: Any) -> int:
    """Run :func:`reap_orphaned_sandboxes` the first time a process calls it."""
    global _reaped
    with _reap_lock:
        if _reaped:
            return 0
        _reaped = True
    try:
        return reap_orphaned_sandboxes(client)
    except Exception as exc:  # noqa: BLE001 - Docker trouble surfaces when the sandbox starts
        logger.warning("orphan_sandbox_scan_failed", error=str(exc))
        return 0
