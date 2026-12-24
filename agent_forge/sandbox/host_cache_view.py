"""Show the host's package caches at their usual place in the sandbox home.

The sandbox's ``HOME`` is a private, writable folder. The host's package
caches are mounted read-only at their host paths. A build tool that looks in
its usual home folder would find an empty cache there and, with the network
off, fail on artifacts the user already downloaded.

A cache *view* fixes that for every tool, without any tool-specific option:
the cache's folder tree is recreated under the sandbox home. Large files,
such as packages, are symlinks to the host's read-only copy. Small files are
private copies, because tools rewrite small status, index and metadata files
in place, and a write through a symlink would hit the read-only host file.
New files, such as fresh downloads, land in the sandbox's own folders. Nothing
in the host cache can change, and the view only names files the sandbox
already mounts read-only.

Only caches that tools never rewrite large files of in place belong in
:data:`HOST_CACHE_VIEWS`; a cache whose big lock or index files are written in
place, such as Gradle's, stays a plain read-only mount.

Tool folders need the same help (#903). A version manager's launcher is on the
``PATH``, but it looks up the installed versions in the user's home folder. In
an empty home it finds none and refuses to run. :func:`link_tool_folders` shows
each folder of :data:`TOOL_FOLDER_VIEWS` in the sandbox home, down to
:data:`TOOL_VIEW_DEPTH`: the upper folders are the sandbox's own, so a tool can
still add a version, and what lies deeper is a symlink to the read-only copy.
"""

from __future__ import annotations

import os
import shutil
import stat
from pathlib import Path
from typing import TYPE_CHECKING, Final

from agent_forge.observability import get_logger
from agent_forge.sandbox.jvm_env import MAVEN_HOST_REPOSITORY
from agent_forge.sandbox.private_files import private_files

if TYPE_CHECKING:
    from collections.abc import Iterable, Iterator

logger = get_logger(__name__)

#: Host cache folders, relative to the home folder, shown in the sandbox home.
#: A data table: add a cache here only when tools add files to it but never
#: rewrite existing ones in place.
HOST_CACHE_VIEWS: Final[tuple[str, ...]] = (MAVEN_HOST_REPOSITORY,)

#: Past this many files a view takes too long to build; the cache stays read-only.
MAX_VIEW_FILES: Final[int] = 100_000

#: Files up to this size are copied rather than linked, so a tool can rewrite them.
COPY_MAX_BYTES: Final[int] = 16 * 1024

#: At most this many bytes are copied into one view; past it, small files are linked too.
COPY_BUDGET_BYTES: Final[int] = 256 * 1024 * 1024


#: Folders, relative to the home folder, where launchers on the ``PATH`` look up
#: the versions a user installed. A data table: a folder that also holds the
#: tool's package cache does not belong here, because its tool must write there.
TOOL_FOLDER_VIEWS: Final[tuple[str, ...]] = (
    ".asdf",
    ".fnm",
    ".ghcup",
    ".jenv",
    ".juliaup",
    ".nvm",
    ".phpenv",
    ".pyenv",
    ".rbenv",
    ".rustup",
    ".sdkman",
    ".swiftly",
    ".volta",
)

#: Folder levels of a tool folder that the sandbox gets as its own.
TOOL_VIEW_DEPTH: Final[int] = 3

#: Past this many files in those levels, the tool folder gets no view.
MAX_TOOL_VIEW_FILES: Final[int] = 20_000


class _TooLargeError(Exception):
    """The cache holds more files than :data:`MAX_VIEW_FILES`."""


def _walk(source: Path, max_depth: int | None) -> Iterator[tuple[Path, list[str], list[str]]]:
    """``os.walk`` with each folder relative to *source*, not entered past *max_depth* levels."""
    for root, dirs, files in os.walk(source):
        rel = Path(root).relative_to(source)
        yield rel, dirs, files
        if max_depth is not None and len(rel.parts) + 1 >= max_depth:
            dirs.clear()


def _count_files(source: Path, limit: int, max_depth: int | None) -> int:
    count = 0
    for _rel, _dirs, files in _walk(source, max_depth):
        count += len(files)
        if count > limit:
            raise _TooLargeError
    return count


def build_cache_view(
    source: Path,
    target: Path,
    *,
    max_files: int = MAX_VIEW_FILES,
    copy_max_bytes: int = COPY_MAX_BYTES,
    copy_budget: int = COPY_BUDGET_BYTES,
    max_depth: int | None = None,
    leave_out: frozenset[Path] = frozenset(),
) -> bool:
    """Recreate *source*'s folders under *target*, linking large files and copying small ones.

    A file of at most *copy_max_bytes* is copied, while the copies total at most
    *copy_budget* bytes, so tools can rewrite it in place. Every other file is a
    symlink into *source*. Symlinked folders inside *source* are not followed.
    With *max_depth*, a folder that many levels down is a symlink too. The files
    of *leave_out* are not shown. *target*
    must not exist yet.

    Returns:
        ``True`` when the view was built; ``False`` when *source* is missing,
        holds more than *max_files* files, or the view could not be written.
    """
    if not source.is_dir() or target.exists():
        return False
    try:
        _count_files(source, max_files, max_depth)
        for rel, dirs, files in _walk(source, max_depth):
            folder, out = source / rel, target / rel
            leaf = max_depth is not None and len(rel.parts) + 1 >= max_depth
            out.mkdir(parents=True, exist_ok=True)
            for name in files:
                if folder / name in leave_out:
                    continue
                copy_budget -= _place_file(folder / name, out / name, copy_max_bytes, copy_budget)
            for name in dirs:
                if leaf or (folder / name).is_symlink():
                    (out / name).symlink_to(folder / name)
    except _TooLargeError:
        logger.info("host_cache_view_skipped", path=str(source), reason="too_many_files")
        return False
    except OSError as exc:
        logger.warning("host_cache_view_failed", path=str(source), error=str(exc))
        return False
    return True


def _place_file(src: Path, dest: Path, copy_max_bytes: int, budget: int) -> int:
    """Copy *src* to *dest* when it is small and the budget allows, else symlink it.

    Returns:
        The bytes copied: the file's size, or 0 when it was linked.
    """
    try:
        info = src.lstat()
    except OSError:
        info = None
    if (
        info is not None
        and stat.S_ISREG(info.st_mode)
        and info.st_size <= min(copy_max_bytes, budget)
    ):
        shutil.copyfile(src, dest)
        # A small file can be a launcher script; the copy is the sandbox's to rewrite.
        dest.chmod(stat.S_IMODE(info.st_mode) & 0o777 | stat.S_IWUSR)
        return info.st_size
    dest.symlink_to(src)
    return 0


def link_host_caches(sandbox_home: Path, host_home: Path | None = None) -> frozenset[str]:
    """Build a view of each host cache in :data:`HOST_CACHE_VIEWS` under *sandbox_home*.

    Args:
        sandbox_home: Host path of the sandbox's writable home folder.
        host_home: The host user's home; defaults to the current user's.

    Returns:
        The entries of :data:`HOST_CACHE_VIEWS` that now have a view.
    """
    return _link(HOST_CACHE_VIEWS, sandbox_home, host_home, MAX_VIEW_FILES, None)


def link_tool_folders(sandbox_home: Path, host_home: Path | None = None) -> frozenset[str]:
    """Show each tool folder of :data:`TOOL_FOLDER_VIEWS` under *sandbox_home*.

    Args:
        sandbox_home: Host path of the sandbox's writable home folder.
        host_home: The host user's home; defaults to the current user's.

    Returns:
        The entries of :data:`TOOL_FOLDER_VIEWS` that now have a view.
    """
    return _link(TOOL_FOLDER_VIEWS, sandbox_home, host_home, MAX_TOOL_VIEW_FILES, TOOL_VIEW_DEPTH)


def _link(
    entries: Iterable[str],
    sandbox_home: Path,
    host_home: Path | None,
    max_files: int,
    max_depth: int | None,
) -> frozenset[str]:
    home = host_home or Path.home()
    linked: set[str] = set()
    private = private_files(home)
    for rel in entries:
        source = home / rel
        try:
            resolved = source.resolve() if source.is_dir() else None
        except OSError:
            resolved = None
        if resolved is not None and build_cache_view(
            resolved,
            sandbox_home / rel,
            max_files=max_files,
            max_depth=max_depth,
            leave_out=private,
        ):
            linked.add(rel)
    return frozenset(linked)


__all__ = [
    "COPY_BUDGET_BYTES",
    "COPY_MAX_BYTES",
    "HOST_CACHE_VIEWS",
    "MAX_TOOL_VIEW_FILES",
    "MAX_VIEW_FILES",
    "TOOL_FOLDER_VIEWS",
    "TOOL_VIEW_DEPTH",
    "build_cache_view",
    "link_host_caches",
    "link_tool_folders",
]
