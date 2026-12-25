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

A container gets a file made from fixed text instead
(:func:`write_container_passwd`): it must not learn the names of the host's
users, and the image's own file is not at hand before the container exists.
"""

from __future__ import annotations

import os
import pwd
import shutil
import tempfile
from pathlib import Path
from typing import TYPE_CHECKING

from agent_forge.llm.errors import SandboxStartupError
from agent_forge.observability import get_logger
from agent_forge.sandbox import live_workspaces

if TYPE_CHECKING:
    from collections.abc import Sequence

logger = get_logger(__name__)

_HOST_PASSWD = Path("/etc/passwd")


def _passwd_line(name: str, uid: int, gid: int, home: str, shell: str) -> str:
    return f"{name}:x:{uid}:{gid}::{home}:{shell}"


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
        lines.append(_passwd_line(name, uid, gid, home, shell))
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


def container_passwd(uid: int, gid: int, home: str) -> str:
    """Return the whole user database of a container that runs as *uid* in *home*.

    Raises:
        SandboxStartupError: *home* cannot stand in a passwd line.
    """
    if not home.startswith("/") or ":" in home or not home.isprintable():
        msg = (
            f"The sandbox cannot use {home!r} as HOME. Set HOME to an absolute path "
            "without ':' or control characters."
        )
        raise SandboxStartupError(msg)
    if uid == 0:
        return _passwd_line("root", uid, gid, home, "/bin/sh") + "\n"
    root = _passwd_line("root", 0, 0, "/root", "/bin/sh")
    return f"{root}\n{_passwd_line('sandbox', uid, gid, home, '/bin/sh')}\n"


def write_container_passwd(uid: int, gid: int, home: str, workspaces: Sequence[str]) -> str:
    """Write :func:`container_passwd` to a private folder of its own; return the file's path.

    The folder is outside every one of *workspaces*, real paths that sandboxes
    can write to. The caller removes the folder when the container is gone.

    Raises:
        SandboxStartupError: *home* is refused, or no such folder can be made.
    """
    text = container_passwd(uid, gid, home)
    problem = "every place for it is inside a project that a sandbox can write to"
    for parent in (Path(tempfile.gettempdir()), live_workspaces.records_dir().parent):
        real = os.path.realpath(parent)
        if real in workspaces or live_workspaces.above(list(workspaces), [real]):
            continue
        try:
            os.makedirs(real, exist_ok=True)
            folder = tempfile.mkdtemp(prefix="agent-forge-users-", dir=real)  # mode 0700
        except OSError as exc:
            problem = str(exc)
            continue
        path = os.path.join(folder, "passwd")
        try:
            with open(path, "x", encoding="utf-8") as handle:
                handle.write(text)
            os.chmod(path, 0o444)
        except OSError as exc:
            shutil.rmtree(folder, ignore_errors=True)
            problem = str(exc)
            continue
        return path
    msg = f"The sandbox could not write its user database: {problem}."
    raise SandboxStartupError(msg)


__all__ = [
    "container_passwd",
    "passwd_with_home",
    "write_container_passwd",
    "write_passwd_view",
]
