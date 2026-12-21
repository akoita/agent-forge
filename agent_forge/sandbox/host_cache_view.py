"""Show the host's package caches at their usual place in the sandbox home.

The sandbox's ``HOME`` is a private, writable folder. The host's package
caches are mounted read-only at their host paths. A build tool that looks in
its usual home folder would find an empty cache there and, with the network
off, fail on artifacts the user already downloaded.

A cache *view* fixes that for every tool, without any tool-specific option:
the cache's folder tree is recreated under the sandbox home, and each file is
a symlink to the host's read-only copy. Tools read the host's files and write
new ones, such as fresh downloads, into the sandbox's own folders. Nothing in
the host cache can change, and the view only names files the sandbox already
mounts read-only.

Only caches that tools never rewrite in place belong in :data:`HOST_CACHE_VIEWS`;
a cache with lock or index files written in place, such as Gradle's, would hit
the read-only files and stays a plain read-only mount.
"""

from __future__ import annotations

import os
from pathlib import Path
from typing import Final

from agent_forge.observability import get_logger
from agent_forge.sandbox.jvm_env import MAVEN_HOST_REPOSITORY

logger = get_logger(__name__)

#: Host cache folders, relative to the home folder, shown in the sandbox home.
#: A data table: add a cache here only when tools add files to it but never
#: rewrite existing ones in place.
HOST_CACHE_VIEWS: Final[tuple[str, ...]] = (MAVEN_HOST_REPOSITORY,)

#: Past this many files a view takes too long to build; the cache stays read-only.
MAX_VIEW_FILES: Final[int] = 100_000


class _TooLargeError(Exception):
    """The cache holds more files than :data:`MAX_VIEW_FILES`."""


def _count_files(source: Path, limit: int) -> int:
    count = 0
    for _root, _dirs, files in os.walk(source):
        count += len(files)
        if count > limit:
            raise _TooLargeError
    return count


def build_cache_view(source: Path, target: Path, *, max_files: int = MAX_VIEW_FILES) -> bool:
    """Recreate *source*'s folders under *target*, with each file a symlink into *source*.

    Symlinked folders inside *source* are not followed. *target* must not exist yet.

    Returns:
        ``True`` when the view was built; ``False`` when *source* is missing,
        holds more than *max_files* files, or the view could not be written.
    """
    if not source.is_dir() or target.exists():
        return False
    try:
        _count_files(source, max_files)
        for root, dirs, files in os.walk(source):
            rel = Path(root).relative_to(source)
            out = target / rel
            out.mkdir(parents=True, exist_ok=True)
            for name in files:
                (out / name).symlink_to(Path(root) / name)
            for name in dirs:
                if (Path(root) / name).is_symlink():
                    (out / name).symlink_to(Path(root) / name)
    except _TooLargeError:
        logger.info("host_cache_view_skipped", path=str(source), reason="too_many_files")
        return False
    except OSError as exc:
        logger.warning("host_cache_view_failed", path=str(source), error=str(exc))
        return False
    return True


def link_host_caches(sandbox_home: Path, host_home: Path | None = None) -> frozenset[str]:
    """Build a view of each host cache in :data:`HOST_CACHE_VIEWS` under *sandbox_home*.

    Args:
        sandbox_home: Host path of the sandbox's writable home folder.
        host_home: The host user's home; defaults to the current user's.

    Returns:
        The entries of :data:`HOST_CACHE_VIEWS` that now have a view.
    """
    home = host_home or Path.home()
    linked: set[str] = set()
    for rel in HOST_CACHE_VIEWS:
        source = home / rel
        try:
            resolved = source.resolve() if source.is_dir() else None
        except OSError:
            resolved = None
        if resolved is not None and build_cache_view(resolved, sandbox_home / rel):
            linked.add(rel)
    return frozenset(linked)


__all__ = ["HOST_CACHE_VIEWS", "MAX_VIEW_FILES", "build_cache_view", "link_host_caches"]
