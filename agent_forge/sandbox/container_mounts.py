"""Check that a new container shows the folders it was asked to show.

The container runtime looks up each bind source by name when it creates the
container. Agent Forge looked the same names up a moment earlier. If a name
changes in between, the container can show another object than the one that
was checked. So before anything else runs in a new container, one probe reads
what is mounted there, and each bind is judged by two rules:

- **Table rule.** The container's mount table names, for every mount, the
  device and the path inside that device. A bind inside the workspace must
  have the workspace's device and the path ``<workspace path>/<name>``. A
  *foreign* bind, shown inside but with a source from outside, is compared
  with its own source's path instead, as every bind outside the workspace is.
- **Inode rule.** The inode of the mount point must be the inode the host
  finds at that name now, walking one folder at a time and following no link.
  It applies where host and container agree on the inode of the workspace
  itself, which holds for a daemon on this computer.

A bind is *right* when either rule accepts it and *wrong* when a rule that
applies rejects it. Otherwise it is *unknown*. :func:`refusal` then decides:

- A probe that printed no mount table is a failed check: refuse.
- A daemon on this computer can confirm every bind, so an unknown bind refuses.
- Docker Desktop and a daemon on another machine cannot confirm the workspace
  itself. The container starts only while no other sandbox could have changed
  the folders, and is reported as not confirmed.
- An image Agent Forge does not ship, or one a devcontainer configures, can
  answer the probe falsely. Its binds all
  count as unknown, and the same rule about other sandboxes decides.

```mermaid
flowchart TD
    A[Container created] --> B[Probe: mount table and mount point inodes]
    B --> C{Any bind wrong?}
    C -->|yes| R[Stop the container]
    C -->|no| D{Any bind unknown, or the image is the project's?}
    D -->|no| S[Start, confirmed]
    D -->|yes| L{Daemon on this computer and a stock image?}
    L -->|yes| R
    L -->|no| E{Another sandbox live on these folders?}
    E -->|yes| R
    E -->|no| U[Start, shown as not confirmed]
```
"""

from __future__ import annotations

import os
import posixpath
import shlex
import stat
from dataclasses import dataclass
from typing import Final

from agent_forge.sandbox.mount_check import MountLine, parse_mountinfo

#: Environment for the probe: nothing a project could have placed is consulted.
PROBE_ENVIRONMENT: Final[dict[str, str]] = {
    "PATH": "/usr/bin:/bin",
    "LD_PRELOAD": "",
    "LD_LIBRARY_PATH": "",
    "LD_AUDIT": "",  # boundary-ok: a dynamic linker variable
    "ENV": "",
    "BASH_ENV": "",
    "CDPATH": "",
}

USER_DATABASE: Final = "/etc/passwd"
"""Where a container shows the user database written for it."""

_TABLE_MARK: Final = "M "
_STAT_MARK: Final = "S "
_STAT_FIELDS: Final = 4  # index, mode (hex), device, inode

# Only shell built-ins and ``stat`` by its full path. ``printf``, not ``echo``:
# some shells' ``echo`` rewrites the table's ``\\040`` escapes. Each mount point is read
# from inside its parent folder, after ``pwd -P`` confirms where that is, so a
# link placed on the way cannot lead the lookup elsewhere.
_PROBE_HEAD: Final = """\
while IFS= read -r line; do printf '%s\\n' "M $line"; done < /proc/self/mountinfo
tool=
for candidate in /usr/bin/stat /bin/stat; do
  if [ -x "$candidate" ]; then tool=$candidate; break; fi
done
[ -n "$tool" ] || exit 0
look() {
  if cd "$2" 2>/dev/null && [ "$(pwd -P)" = "$2" ]; then
    printf '%s\\n' "S $1 $("$tool" -c '%f %d %i' "./$3" 2>/dev/null)"
  fi
  cd /
}
"""


@dataclass(frozen=True)
class Bind:
    """One bind mount of a container: a host path shown at a container path."""

    source: str
    target: str
    read_only: bool
    walk: str = ""
    """The source with every link resolved when the sandbox began to start.

    The check walks this path and follows no link, so a link that appears
    later is noticed. Empty: the host is not consulted for this bind.
    """
    foreign: bool = False
    """Shown inside the workspace, but the source lies outside it."""


@dataclass(frozen=True)
class Identity:
    """What a path names: the object's type, device and inode."""

    kind: int
    device: int
    inode: int


@dataclass(frozen=True)
class Verdict:
    """The outcome for the binds of one container, by container path."""

    wrong: tuple[str, ...]
    """Binds that show another object than requested, by container path."""
    unknown_inside: tuple[str, ...]
    """Unknown binds below the workspace: any sandbox on the folder could rename them."""
    unknown_outside: tuple[str, ...]
    """The workspace itself and binds from outside it: only a sandbox above them could."""
    table_read: bool = True
    """Whether the probe printed the container's mount table at all."""

    @property
    def confirmed(self) -> bool:
        """Whether every bind is known to be right."""
        return not (self.wrong or self.unknown_inside or self.unknown_outside)


def probe_command(binds: list[Bind]) -> list[str]:
    """Return the command that prints the mount table and each mount point's identity."""
    lines = [_PROBE_HEAD]
    for index, bind in enumerate(binds):
        parent, name = posixpath.split(posixpath.normpath(bind.target))
        lines.append(f"look {index} {shlex.quote(parent)} {shlex.quote(name)}\n")
    return ["/bin/sh", "-c", "".join(lines)]


#: What a walk reports when a folder on the way is a link, or the name is missing.
NOTHING: Final = Identity(0, 0, 0)


def host_identity(path: str) -> Identity | None:
    """Return what the absolute *path* names on this computer, following no link.

    Returns:
        :data:`NOTHING` when a folder on the way is a link or missing, or the
        last name is missing. None when this platform cannot walk by folder
        handle, so nothing can be said.
    """
    if os.open not in os.supports_dir_fd or os.stat not in os.supports_dir_fd:
        return None
    parts = [part for part in path.split(os.sep) if part and part != "."]
    if not os.path.isabs(path) or ".." in parts:
        return NOTHING
    plain = getattr(os, "O_PATH", os.O_RDONLY) | os.O_DIRECTORY
    try:
        handle = os.open(os.sep, plain)
    except OSError:
        return None
    try:
        for part in parts[:-1]:
            following = os.open(part, plain | os.O_NOFOLLOW, dir_fd=handle)
            os.close(handle)
            handle = following
        if parts:
            found = os.stat(parts[-1], dir_fd=handle, follow_symlinks=False)
        else:
            found = os.fstat(handle)
    except OSError:
        return NOTHING
    finally:
        os.close(handle)
    return Identity(stat.S_IFMT(found.st_mode), found.st_dev, found.st_ino)


def host_identities(binds: list[Bind]) -> dict[str, Identity | None]:
    """Return :func:`host_identity` of every bind's ``walk`` path, by container path."""
    return {bind.target: host_identity(bind.walk) if bind.walk else None for bind in binds}


def _parse(output: str) -> tuple[list[MountLine], dict[int, Identity]]:
    table: list[str] = []
    seen: dict[int, Identity] = {}
    for line in output.splitlines():
        if line.startswith(_TABLE_MARK):
            table.append(line[len(_TABLE_MARK) :])
        elif line.startswith(_STAT_MARK):
            fields = line[len(_STAT_MARK) :].split()
            if len(fields) != _STAT_FIELDS:
                continue
            try:
                index, mode = int(fields[0]), int(fields[1], 16)
                seen[index] = Identity(stat.S_IFMT(mode), int(fields[2]), int(fields[3]))
            except ValueError:
                continue
    return parse_mountinfo("\n".join(table)), seen


def _mount_at(table: list[MountLine], place: str) -> MountLine | None:
    """Return the mount visible at *place*: the last one mounted there."""
    found = None
    for line in table:
        if line.mount_point == place:
            found = line
    return found


def _same(seen: Identity, expected: Identity, *, devices_agree: bool) -> bool:
    if seen.inode != expected.inode or seen.kind != expected.kind:
        return False
    return seen.device == expected.device or not devices_agree


def _agreement(
    binds: list[Bind],
    seen: dict[int, Identity],
    host: dict[str, Identity | None],
    place: str,
) -> tuple[bool, bool]:
    """Return whether host and container agree on the workspace's inode, and on its device.

    They describe the same files only if they agree on the workspace itself.
    """
    for index, bind in enumerate(binds):
        root_seen, root_host = seen.get(index), host.get(bind.target)
        if posixpath.normpath(bind.target) != place or root_seen is None or root_host is None:
            continue
        comparable = _same(root_seen, root_host, devices_agree=False)
        return comparable, comparable and root_seen.device == root_host.device
    return False, False


def _table_rule(line: MountLine | None, root_line: MountLine | None, rel: str) -> bool | None:
    """Apply the table rule to a bind inside the workspace; None when it cannot decide."""
    if line is None or root_line is None or line.device != root_line.device:
        return None
    return line.root == posixpath.join(root_line.root, rel)


def _outside_by_table(
    line: MountLine | None, root_line: MountLine | None, binds: list[Bind], bind: Bind
) -> bool:
    """Whether the table shows a bind from outside the workspace as requested.

    The workspace line's path ends with the workspace's own host path. What
    comes before it is where that device is mounted on the host, so it gives
    the path to expect for another source on the same device. A match
    confirms the bind. Anything else says nothing.
    """
    workspace_walk = binds[0].walk if binds else ""
    if line is None or root_line is None or not workspace_walk or not bind.walk:
        return False
    if line.device != root_line.device or not root_line.root.endswith(workspace_walk):
        return False
    prefix = root_line.root[: -len(workspace_walk)]
    return line.root == prefix + bind.walk


def judge(
    output: str,
    binds: list[Bind],
    workspace: str,
    host: dict[str, Identity | None],
) -> Verdict:
    """Judge every bind of a container from the probe's *output*.

    Args:
        output: What :func:`probe_command` printed in the container.
        binds: The binds the container was asked for, the workspace first.
        workspace: The container path of the workspace bind.
        host: :func:`host_identities` for the same binds.
    """
    table, seen = _parse(output)
    place = posixpath.normpath(workspace)
    root_line = _mount_at(table, place)
    comparable, devices_agree = _agreement(binds, seen, host, place)

    wrong: list[str] = []
    unknown_inside: list[str] = []
    unknown_outside: list[str] = []
    for index, bind in enumerate(binds):
        target = posixpath.normpath(bind.target)
        inside = target.startswith(place.rstrip("/") + "/")
        line = _mount_at(table, target)
        answers: list[bool] = []
        if inside and not bind.foreign:
            by_table = _table_rule(line, root_line, target[len(place) :].lstrip("/"))
            if by_table is not None:
                answers.append(by_table)
        elif target != place and _outside_by_table(line, root_line, binds, bind):
            answers.append(True)
        here, expected = seen.get(index), host.get(bind.target)
        if comparable and here is not None and expected is not None:
            answers.append(_same(here, expected, devices_agree=devices_agree))
        if table and line is None:
            wrong.append(bind.target)  # the table was read and shows no mount there
        elif any(answers):
            continue
        elif answers:
            wrong.append(bind.target)
        elif inside:
            unknown_inside.append(bind.target)
        else:
            unknown_outside.append(bind.target)
    return Verdict(
        tuple(wrong), tuple(unknown_inside), tuple(unknown_outside), table_read=bool(table)
    )


def refusal(
    verdict: Verdict,
    *,
    local_daemon: bool,
    stock_image: bool,
    sharing: list[str],
    above: list[str],
) -> str | None:
    """Return why the container must not be used, or None when it may start.

    Args:
        verdict: The outcome of :func:`judge`.
        local_daemon: Whether the daemon runs on this computer, outside a
            virtual machine, so that every bind can be confirmed.
        stock_image: Whether the image is one Agent Forge ships. In any other
            image the probe's tools belong to the project.
        sharing: Folders of other running sandboxes that overlap the workspace.
        above: Folders of other running sandboxes that hold the workspace, or a
            bind source from outside it, strictly inside.
    """
    if not verdict.table_read:
        return (
            "The sandbox could not read what is mounted in its new container, so the "
            "container was stopped. Start it again."
        )
    if verdict.wrong == (USER_DATABASE,):
        return (
            f"The container image does not let the sandbox replace {USER_DATABASE}, so the "
            f"container was stopped. Use an image in which {USER_DATABASE} is a plain file, "
            "not a link."
        )
    if verdict.wrong:
        return (
            "The project folder changed while the sandbox was starting, so the sandbox "
            f"was stopped. Not as requested: {', '.join(verdict.wrong)}. Start it again."
        )
    if verdict.confirmed and stock_image:
        return None
    if local_daemon and stock_image:
        unknown = ", ".join((*verdict.unknown_inside, *verdict.unknown_outside))
        return (
            "The sandbox could not confirm the folders it mounted, so the container was "
            f"stopped. Not confirmed: {unknown}. Start it again."
        )
    inside_open = bool(verdict.unknown_inside) or not stock_image
    others = (sharing if inside_open else []) + above
    if others:
        reason = (
            "This container image is not one Agent Forge ships, so it cannot confirm the "
            "folders it mounts"
            if not stock_image
            else "This sandbox cannot confirm the folders it mounted"
        )
        return (
            f"{reason}, and another sandbox is running in "
            f"{', '.join(sorted(set(others)))}. Stop that sandbox, or wait until it has "
            "stopped, then start again."
        )
    return None
