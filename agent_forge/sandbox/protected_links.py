"""Follow a protected path of a project to the place its links lead to.

A project can keep its editor settings or hooks in another folder and link to
them from the usual place. Tools on the host then run what that other folder
holds, so a sandbox protects it like the usual place.
"""

from __future__ import annotations

import os
import stat
from dataclasses import dataclass
from typing import TYPE_CHECKING

from agent_forge.llm.errors import SandboxStartupError

if TYPE_CHECKING:
    from collections.abc import Iterable

_MAX_LINKS = 40


@dataclass(frozen=True)
class ProtectedPlace:
    """Where a protected path really is."""

    place: str | None
    """Relative to the project; ``None`` when it is outside, or the project itself."""
    exists: bool
    links: tuple[str, ...] = ()
    """The links on the way that lie in the project, relative to it."""
    linked: bool = False
    """Whether a link is on the way."""


def _mode(path: str, rel: str) -> int | None:
    """The type of *path* itself, ``None`` when it is missing."""
    try:
        return stat.S_IFMT(os.lstat(path).st_mode)
    except (FileNotFoundError, NotADirectoryError):
        return None
    except OSError as exc:
        msg = (
            f"The sandbox cannot start, because agent-forge cannot look at {rel} in the "
            f"project to protect it ({exc.strerror}). Give your user access to that "
            "folder, then try again."
        )
        raise SandboxStartupError(msg) from exc


def _below(root: str, path: str) -> str | None:
    inside = root.rstrip(os.sep) + os.sep
    return path[len(inside) :] if path.startswith(inside) else None


def follow(root: str | os.PathLike[str], rel: str) -> ProtectedPlace:
    """Follow *rel* in the project *root*, one step at a time.

    Raises:
        SandboxStartupError: A folder on the way cannot be looked at, so nobody
            can tell whether there is something to protect.
    """
    top = os.path.realpath(root)
    pending = [part for part in rel.split("/") if part]
    current, exists, followed = top, True, 0
    links: list[str] = []
    while pending:
        part = pending.pop(0)
        if part in (os.curdir, os.pardir):
            current = os.path.dirname(current) if part == os.pardir else current
            continue
        step = os.path.join(current, part)
        mode = _mode(step, rel)
        if mode is None or not stat.S_ISLNK(mode):
            current, exists = step, mode is not None
            continue
        followed += 1
        inside = _below(top, step)
        if inside is not None:
            links.append(inside)
        if followed > _MAX_LINKS:
            return ProtectedPlace(None, False, tuple(links), linked=True)
        target = os.readlink(step)
        current = os.sep if os.path.isabs(target) else current
        pending = [piece for piece in target.split(os.sep) if piece] + pending
    return ProtectedPlace(_below(top, current), exists, tuple(links), linked=followed > 0)


def linked_places(root: str | os.PathLike[str], paths: Iterable[str]) -> list[str]:
    """What the links at *paths* lead to in the project, to compare after each command.

    Each further link on the way is included: whoever replaces it chooses what
    is at the end.
    """
    found: dict[str, None] = {}
    for rel in paths:
        try:
            place = follow(root, rel)
        except SandboxStartupError:
            continue  # closed to this user; a sandbox does not start on it
        if not place.linked:
            continue
        on_the_way = (link for link in place.links if not f"{rel}/".startswith(f"{link}/"))
        found.update(dict.fromkeys(on_the_way))
        if place.place is not None:
            found[place.place] = None
    return list(found)


def _loose(path: str) -> list[str]:
    from agent_forge.host_git import loose_name

    return [loose_name(part) for part in path.split("/")]


def lies_in(rel: str, places: Iterable[str]) -> bool:
    """Whether *rel* is one of *places* or in one, as the least strict disk reads names."""
    parts = _loose(rel)
    return any(parts[: len(place)] == place for place in map(_loose, places))


def holds(rel: str, places: Iterable[str]) -> bool:
    """Whether one of *places* lies below *rel*."""
    parts = _loose(rel)
    return any(
        len(place) > len(parts) and place[: len(parts)] == parts for place in map(_loose, places)
    )


__all__ = ["ProtectedPlace", "follow", "holds", "lies_in", "linked_places"]
