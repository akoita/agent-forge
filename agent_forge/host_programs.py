"""Find the programs the harness runs on the host, away from folders an agent can write.

The harness starts ``git``, the sandbox tools and a few others by name. A
folder on ``PATH`` that lies inside an open project can be written from a
sandbox, so a file placed there under one of those names would run on the
host. Three rules keep that from happening:

- :func:`find_program` is the only way host code looks a program up. It
  returns an absolute path, and never one inside a folder a sandbox can write.
- Once a sandbox can write a folder, this process's own ``PATH`` loses the
  entries inside it, so programs that host tools start by name follow the
  same rule.
- Commands inside a sandbox still get the ``PATH`` the user started with
  (:func:`sandbox_path`), so a project's own tools keep working there.
"""

from __future__ import annotations

import os
import shutil
import sys
import threading
from pathlib import Path

from agent_forge.observability import get_logger

logger = get_logger("host_programs")

_lock = threading.RLock()
_writable: dict[str, tuple[int, int] | None] = {}
_warned: set[str] = set()
_original: str | None = None
_cleaned: str | None = None

#: Where a program that was not found is said to be. Nothing exists there, so
#: starting it fails with an error that names the reason.
NOT_FOUND = os.path.join(os.sep, "not-found-on-the-path")
INSIDE_PROJECT = os.path.join(os.sep, "found-only-inside-the-project")


_Identity = tuple[int, int]
_MAX_LINKS = 40


def _real(path: str | os.PathLike[str]) -> str:
    return os.path.realpath(os.fspath(path))


def _identity(path: str) -> _Identity | None:
    try:
        found = os.stat(path)
    except OSError:
        return None
    return (found.st_dev, found.st_ino)


def _within(resolved: str, roots: dict[str, _Identity | None]) -> bool:
    return any(
        resolved == root or resolved.startswith(root.rstrip(os.sep) + os.sep) for root in roots
    )


def _touches(path: str | os.PathLike[str], roots: dict[str, _Identity | None]) -> bool:
    """Whether any step on the way to *path*, links included, is in one of *roots*.

    The end of the links is not enough: a link inside a project that leads
    out can be replaced from a sandbox afterwards. A folder is also matched by
    what it is on disk, so another spelling of its name on a disk that ignores
    case is caught.
    """
    if not roots:
        return False
    identities = {identity for identity in roots.values() if identity is not None}
    pending = [part for part in os.path.abspath(os.fspath(path)).split(os.sep) if part]
    current = os.sep
    links = 0
    while pending:
        part = pending.pop(0)
        if part == os.curdir:
            continue
        if part == os.pardir:
            current = os.path.dirname(current)
            continue
        step = os.path.join(current, part)
        if _within(step, roots) or (identities and _identity(step) in identities):
            return True
        if os.path.islink(step):
            links += 1
            if links > _MAX_LINKS:
                return True
            try:
                target = os.readlink(step)
            except OSError:
                return True
            if os.path.isabs(target):
                current = os.sep
            pending = [piece for piece in target.split(os.sep) if piece] + pending
            continue
        current = step
    return False


def sandbox_can_write(folder: str | os.PathLike[str], *, warn: bool = True) -> None:
    """Record that a sandbox can write *folder*, and clean this process's ``PATH``.

    Call it as soon as the folder is known, before any host program is looked
    up for it: when a project opens or reopens, for a thread's worktree and a
    session's worktree alike. A file an earlier run left in the project is
    still there after a restart.

    Args:
        folder: The folder.
        warn: Log once when Agent Forge's own code lies inside it. Pass
            ``False`` where the folder is recorded as a precaution and no
            agent may ever run on it, such as for a command that only reads.
    """
    resolved = _real(folder)
    with _lock:
        if resolved in (os.sep, ""):
            return
        if resolved not in _writable:
            _writable[resolved] = _identity(resolved)
            _clean_process_path()
        if not warn or resolved in _warned:
            return
        _warned.add(resolved)
    own = harness_code_inside(resolved)
    if own is not None:
        logger.warning("harness_code_inside_project", project=resolved, code=own)


def harness_code_inside(folder: str | os.PathLike[str]) -> str | None:
    """Where Agent Forge's own code or Python lies inside *folder*, or ``None``.

    An agent that can write the project could then change the harness itself.
    Nothing here prevents that: the caller warns the user.
    """
    root: dict[str, _Identity | None] = {_real(folder): None}
    for place in (Path(__file__).parent, sys.prefix, sys.executable):
        resolved = _real(place)
        if _within(resolved, root):
            return resolved
    return None


def _home_or_above(folder: str) -> bool:
    home = _real(Path.home())
    return folder == home or home.startswith(folder.rstrip(os.sep) + os.sep)


def work_tree_top(folder: str | os.PathLike[str]) -> Path:
    """The folder at or above *folder* that holds ``.git``, or *folder* itself.

    The climb stops before the home folder and anything above it: a
    repository kept in the home folder itself does not make the whole home
    folder a project.
    """
    here = Path(_real(folder))
    for top in (here, *here.parents):
        if top != here and _home_or_above(str(top)):
            break
        if os.path.lexists(top / ".git"):
            return top
    return here


def record_current_folder() -> None:
    """Record the project around the current folder, for a command that opens none.

    Nothing is recorded from the home folder or above it, where the desktop
    app and many terminals start.
    """
    try:
        here = _real(Path.cwd())
    except OSError:
        return
    if not _home_or_above(here):
        sandbox_can_write(work_tree_top(here), warn=False)


def writable_folders() -> frozenset[str]:
    """The folders recorded so far, with links resolved."""
    with _lock:
        return frozenset(_writable)


def forget_writable_folders() -> None:
    """Forget every folder and give ``PATH`` back. For tests."""
    global _original, _cleaned
    with _lock:
        _writable.clear()
        _warned.clear()
        if _original is not None and os.environ.get("PATH") == _cleaned:
            os.environ["PATH"] = _original
        _original = _cleaned = None


def _current_original() -> str:
    """The ``PATH`` the user started with, or the one set since by other code."""
    global _original
    now = os.environ.get("PATH", os.defpath)
    if _original is None or now != _cleaned:
        _original = now
    return _original


def _clean_process_path() -> None:
    global _cleaned
    original = _current_original()
    _cleaned = clean_path(original)
    os.environ["PATH"] = _cleaned


def clean_path(path: str | None = None) -> str:
    """*path* without the entries a sandbox could put a program in.

    Dropped: an empty or relative entry, which means the current folder, and
    an entry whose path passes through a recorded folder at any step, links
    included.

    Args:
        path: A ``PATH`` value. Defaults to the one the user started with.
    """
    with _lock:
        source = _current_original() if path is None else path
        roots = dict(_writable)
    kept = [
        entry
        for entry in source.split(os.pathsep)
        if entry and os.path.isabs(entry) and not _touches(entry, roots)
    ]
    # An empty PATH would mean the current folder.
    return os.pathsep.join(dict.fromkeys(kept)) or NOT_FOUND


def sandbox_path(default: str = os.defpath) -> str:
    """The ``PATH`` for commands inside a sandbox: the one the user started with."""
    with _lock:
        if _original is not None and os.environ.get("PATH") == _cleaned:
            return _original
    return os.environ.get("PATH", default)


def find_program(name: str) -> str | None:
    """The absolute path of host program *name*, or ``None``.

    Only folders of :func:`clean_path` are searched, and a program whose path
    passes through a recorded folder at any step, links included, is not
    returned.
    *name* can also be an absolute path, held to the same rule.
    """
    if not name:
        return None
    if os.sep in name or (os.altsep and os.altsep in name):
        # A full path the user gave: taken as it is, never from the current folder.
        found = shutil.which(name) if os.path.isabs(name) else None
    else:
        found = shutil.which(name, path=clean_path())
    if found is None:
        return None
    found = os.path.abspath(found)
    with _lock:
        roots = dict(_writable)
    if _touches(found, roots):
        return None
    return found


def why_missing(name: str) -> str:
    """One sentence on why :func:`find_program` has no *name*, for a message."""
    with _lock:
        original = _current_original()
    if shutil.which(name, path=original) is not None:
        return (
            f"`{name}` was found only inside the project, where the agent can write, "
            "so it is not used. Install it outside the project, or start Agent Forge "
            "from a terminal where the project's own environment is not active."
        )
    return f"`{name}` is not installed, or not on PATH."


def program_path(name: str) -> str:
    """Like :func:`find_program`, but always a path to start.

    A missing program gets a path where nothing exists and whose name says
    why, so the caller's handling of a missing program is unchanged and the
    bare name is never looked up again on another ``PATH``.
    """
    found = find_program(name)
    if found is not None:
        return found
    with _lock:
        original = _current_original()
    place = INSIDE_PROJECT if shutil.which(name, path=original) is not None else NOT_FOUND
    return str(Path(place) / name)
