"""Find the folders of a project that hold another repository on record.

Git starts itself inside such a folder (a submodule) and follows its ``.git``,
which is a file or a folder in the work tree. The user's own git and editor do
the same. So a sandbox keeps each of these entries as it was, like the
project's own ``.git``.

The folders come from two records: the settings in ``.git/modules``, which no
sandbox can write, and the links in the index. They are read when a sandbox
starts on the project, before a command of it runs, and stay known until this
process ends, because a command can change the index.
"""

from __future__ import annotations

import os
import stat
import threading
from pathlib import Path, PurePosixPath

from agent_forge import contained_files
from agent_forge.host_git import (
    UnsafeGitDirError,
    check_git_dir,
    git_file_settings,
    linked_repositories,
    names_git_dir,
)
from agent_forge.host_programs import work_tree_top
from agent_forge.observability import get_logger

logger = get_logger("linked_folders")

#: More folders than this on record are not all covered; a warning is logged.
MAX_FOLDERS = 500
_MAX_SETTINGS_BYTES = 1024 * 1024
_MODULES = ".git/modules"

_lock = threading.Lock()
_known: dict[str, dict[str, None]] = {}


def _below(root: Path, place: str) -> str | None:
    """*place* relative to *root*, or ``None`` when it is not below it. Links are not followed."""
    rel = os.path.relpath(os.path.normpath(place), root)
    parts = PurePosixPath(rel).parts
    if not parts or parts[0] in ("..", "/") or any(names_git_dir(part) for part in parts):
        return None
    return str(PurePosixPath(*parts))


def _from_modules(root: Path) -> list[str]:
    """Folders that the settings of each repository in ``.git/modules`` name."""
    found: list[str] = []
    looked_at = 0
    for folder, names, files in os.walk(root / _MODULES):
        if "config" not in files or "HEAD" not in files:
            continue  # a name with a slash, such as modules/vendor/lib
        # Inside a repository only its own submodules are of interest.
        names[:] = [name for name in names if name == "modules"]
        looked_at += 1
        if looked_at > MAX_FOLDERS:
            break
        rel = os.path.relpath(os.path.join(folder, "config"), root)
        try:
            text = contained_files.read_file(root, rel, max_bytes=_MAX_SETTINGS_BYTES)
        except (OSError, ValueError):
            continue
        for value in (git_file_settings(text) or {}).get("core.worktree", ()):
            place = _below(root, os.path.join(folder, value))
            if place is not None:
                found.append(place)
    return found


def _from_index(root: Path) -> list[str]:
    """Folders that the index records as links."""
    top = work_tree_top(root)
    if not os.path.lexists(top / ".git"):
        return []
    try:
        check_git_dir(root)
        links = linked_repositories(root)
    except UnsafeGitDirError as exc:
        logger.warning("linked_folders_unknown", project=str(root), error=str(exc))
        return []
    places = (_below(root, os.path.join(top, link)) for link in links)
    return [place for place in places if place is not None]


def remember_linked_folders(project: str | os.PathLike[str]) -> None:
    """Read the records of *project* now. Call it when a sandbox starts on the folder."""
    root = Path(os.path.realpath(project))
    found = dict.fromkeys((*_from_modules(root), *_from_index(root)))
    with _lock:
        known = _known.setdefault(str(root), {})
        known.update(found)
        if len(known) > MAX_FOLDERS:
            logger.warning("linked_folders_over_limit", project=str(root), count=len(known))
            for extra in list(known)[MAX_FOLDERS:]:
                del known[extra]


def linked_folders(project: str | os.PathLike[str]) -> tuple[str, ...]:
    """The folders known for *project*, relative to it; reads the records the first time."""
    root = os.path.realpath(project)
    with _lock:
        known = _known.get(root)
    if known is None:
        remember_linked_folders(root)
        with _lock:
            known = _known.get(root, {})
    return tuple(known)


def _kind(root: str, rel: str) -> int | None:
    """The type of *rel*, without following a link on the way; ``None`` when missing."""
    try:
        with contained_files.open_parent(root, rel) as (folder, name):
            return stat.S_IFMT(os.stat(name, dir_fd=folder, follow_symlinks=False).st_mode)
    except OSError:
        return None


def linked_git_entries(project: str | os.PathLike[str]) -> list[str]:
    """The ``.git`` of each known folder that exists, a plain file or a folder."""
    root = os.path.realpath(project)
    entries = (f"{folder}/.git" for folder in linked_folders(root))
    return [rel for rel in entries if _kind(root, rel) in (stat.S_IFREG, stat.S_IFDIR)]


def linked_git_places(project: str | os.PathLike[str]) -> list[str]:
    """The ``.git`` of each known folder that is missing, a file or a link.

    One that is missing cannot be mounted, so it is compared after each command.
    """
    root = os.path.realpath(project)
    entries = (f"{folder}/.git" for folder in linked_folders(root))
    return [rel for rel in entries if _kind(root, rel) != stat.S_IFDIR]


def forget_linked_folders() -> None:
    """Forget every project. For tests."""
    with _lock:
        _known.clear()


__all__ = [
    "MAX_FOLDERS",
    "forget_linked_folders",
    "linked_folders",
    "linked_git_entries",
    "linked_git_places",
    "remember_linked_folders",
]
