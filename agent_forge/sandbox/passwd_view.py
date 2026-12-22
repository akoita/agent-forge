"""Give the sandbox user its sandbox home in the user database.

The sandbox sets ``HOME`` to a private, writable folder, but programs that
ask the user database instead of the environment still get the host home,
which is read-only in the sandbox or not mounted. The JVM is one: its
``user.home`` comes from ``getpwuid``, so a process a build tool starts
without the tool's own options looks for its caches and settings in the host
home and misses what the sandbox prepared, such as the proxy settings.

A copy of ``/etc/passwd`` in which the current user's home is the sandbox
``HOME`` is mounted read-only over ``/etc/passwd`` in the sandbox, so both
answers agree for every program. Nothing on the host changes.
"""

from __future__ import annotations

import os
import pwd
import tempfile
from pathlib import Path

from agent_forge.observability import get_logger

logger = get_logger(__name__)

_HOST_PASSWD = Path("/etc/passwd")


def passwd_with_home(text: str, uid: int, home: str) -> str:
    """Return *text*, a passwd file, with *uid*'s home set to *home*.

    A user missing from *text*, such as one from a network directory, gets a
    line of its own, so a lookup inside the sandbox still finds it.
    """
    lines: list[str] = []
    found = False
    for line in text.splitlines():
        fields = line.split(":")
        if len(fields) == 7 and fields[2] == str(uid):
            fields[5] = home
            line = ":".join(fields)
            found = True
        lines.append(line)
    if not found:
        try:
            entry = pwd.getpwuid(uid)
            name, gid, shell = entry.pw_name, entry.pw_gid, entry.pw_shell
        except KeyError:
            name, gid, shell = "sandbox", os.getgid(), "/bin/sh"
        lines.append(f"{name}:x:{uid}:{gid}::{home}:{shell}")
    return "\n".join(lines) + "\n"


def write_passwd_view(home: str) -> str | None:
    """Write a passwd copy whose current user lives in *home*; return its path.

    Returns ``None`` when the host file cannot be read or the copy cannot be
    written; the sandbox then keeps the host's ``/etc/passwd``.
    """
    try:
        text = _HOST_PASSWD.read_text(encoding="utf-8")
        fd, path = tempfile.mkstemp(prefix="agent-forge-passwd-")
        with os.fdopen(fd, "w", encoding="utf-8") as handle:
            handle.write(passwd_with_home(text, os.getuid(), home))
        os.chmod(path, 0o644)
    except OSError as exc:
        logger.warning("sandbox_passwd_view_failed", error=str(exc))
        return None
    return path


__all__ = ["passwd_with_home", "write_passwd_view"]
