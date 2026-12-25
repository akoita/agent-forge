"""Private cache folders of sandboxes, and the ones a killed program left behind.

A sandbox with a setup step keeps its caches in a folder of the system's
temporary directory and removes it when it stops. A program that is killed
cannot, so each program marks its folders: their names carry its owner token,
and it holds a lock on ``agent-forge-cache-<token>.lock`` for as long as it
lives. The operating system frees that lock when the program ends, however it
ends. The next program to start removes the folders whose lock is free.

A folder is removed only when its owner's lock was taken, so a folder of a
living program is never touched. The lock file is outside the folder, where no
sandbox can reach it. Without ``fcntl`` (native Windows) there is no lock and
nothing is removed.
"""

from __future__ import annotations

import contextlib
import os
import re
import secrets
import shutil
import stat
import tempfile
import threading
from pathlib import Path

try:
    import fcntl
except ImportError:  # pragma: no cover - native Windows
    fcntl = None  # type: ignore[assignment]

_PREFIX = "agent-forge-cache-"
_LOCK_NAME = re.compile(rf"^{_PREFIX}([0-9a-f]{{16}})\.lock$")

_guard = threading.Lock()
#: This program's owner token and the descriptor that holds its lock.
_owner: tuple[str, int] | None = None
_cleared = False


def new_cache_folder() -> Path:
    """Create an empty private folder for one sandbox's caches, marked as this program's.

    The first call also removes, in the background, the folders that programs
    which no longer run left behind.
    """
    global _cleared
    with _guard:
        token = _owner_token()
        clear_now, _cleared = not _cleared, True
    if clear_now:
        threading.Thread(
            target=remove_leftover_folders, name="agent-forge-cache-cleanup", daemon=True
        ).start()
    return Path(tempfile.mkdtemp(prefix=f"{_PREFIX}{token}-"))


def remove_leftover_folders(temp_dir: str | Path | None = None) -> list[Path]:
    """Remove the cache folders of programs that no longer run.

    Args:
        temp_dir: Where to look. Defaults to the system's temporary directory.

    Returns:
        The folders that were removed.
    """
    removed: list[Path] = []
    if fcntl is None:
        return removed
    root = Path(temp_dir) if temp_dir is not None else Path(tempfile.gettempdir())
    try:
        names = sorted(os.listdir(root))
    except OSError:
        return removed
    for name in names:
        match = _LOCK_NAME.match(name)
        if match is None:
            continue
        fd = _take_if_free(root / name)
        if fd is None:
            continue
        try:
            token = match.group(1)
            for folder in names:
                if folder.startswith(f"{_PREFIX}{token}-") and _is_own_folder(root / folder):
                    shutil.rmtree(root / folder, ignore_errors=True)
                    removed.append(root / folder)
            with contextlib.suppress(OSError):
                (root / name).unlink()
        finally:
            os.close(fd)
    return removed


def _owner_token() -> str:
    """This program's token; the first call creates its lock file and takes the lock."""
    global _owner
    if _owner is not None:
        return _owner[0]
    while True:
        token = secrets.token_hex(8)
        path = Path(tempfile.gettempdir()) / f"{_PREFIX}{token}.lock"
        try:
            fd = os.open(path, os.O_RDWR | os.O_CREAT | os.O_EXCL | _NOFOLLOW, 0o600)
        except FileExistsError:
            continue
        if fcntl is not None:
            fcntl.flock(fd, fcntl.LOCK_EX)
            if not _still_names(path, fd):
                # A cleanup took the file between its creation and the lock: start again.
                os.close(fd)
                continue
        _owner = (token, fd)
        return token


def _take_if_free(lock_path: Path) -> int | None:
    """Lock *lock_path* when no living program holds it, and return its descriptor."""
    try:
        fd = os.open(lock_path, os.O_RDWR | _NOFOLLOW)
    except OSError:
        return None
    try:
        info = os.fstat(fd)
        if not stat.S_ISREG(info.st_mode) or info.st_uid != os.getuid():
            os.close(fd)
            return None
        fcntl.flock(fd, fcntl.LOCK_EX | fcntl.LOCK_NB)
    except OSError:
        # Held: its owner is alive.
        os.close(fd)
        return None
    if not _still_names(lock_path, fd):
        os.close(fd)
        return None
    return fd


def _still_names(path: Path, fd: int) -> bool:
    """Whether *path* is still the file open as *fd*."""
    try:
        there = os.lstat(path)
    except OSError:
        return False
    here = os.fstat(fd)
    return (there.st_dev, there.st_ino) == (here.st_dev, here.st_ino)


def _is_own_folder(path: Path) -> bool:
    """Whether *path* is a real folder of this user, not a link to one."""
    try:
        info = os.lstat(path)
    except OSError:
        return False
    return stat.S_ISDIR(info.st_mode) and info.st_uid == os.getuid()


_NOFOLLOW = getattr(os, "O_NOFOLLOW", 0)
