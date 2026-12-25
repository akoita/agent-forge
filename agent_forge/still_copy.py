"""Copy files out of a folder that commands may still be changing.

Programs such as git open files by path. While a sandbox runs, a path can lead
somewhere else from one moment to the next. Here each file is opened without
following links and put into a folder that no sandbox reaches, so a program can
read it there in peace.
"""

from __future__ import annotations

import errno
import os
import stat
import time
from typing import TYPE_CHECKING, Final

from agent_forge.contained_files import FILE_FLAGS, UnsafePathError, open_parent

if TYPE_CHECKING:
    from collections.abc import Sequence
    from pathlib import Path

MAX_FILES: Final = 50_000
MAX_BYTES: Final = 256 * 1024 * 1024
MAX_SECONDS: Final = 30.0
"""Most files, bytes and time that one copy may take."""

_CHUNK = 1 << 20
#: The entry was removed or replaced since it was listed.
_CHANGED_MEANWHILE = frozenset({errno.ENOENT, errno.ENOTDIR, errno.ELOOP, errno.ENXIO})


class CopyLimitError(ValueError):
    """The files are more than one copy may take."""

    def __init__(self) -> None:
        """Name the limits and say what to do."""
        super().__init__(
            f"The changes are too large to read safely: more than {MAX_FILES} files, "
            f"{MAX_BYTES // 1024**2} MB or {MAX_SECONDS:.0f} seconds. Delete what the change does "
            "not need, or add it to the project's ignore file."
        )


def copy_files(source: Path, target: Path, names: Sequence[str]) -> list[str]:
    """Copy the files and links *names* of *source* into the folder *target*.

    Links are copied as links. A file is copied up to the size it has when it is
    opened. Folders, sockets, pipes and devices are left out, and so is what was
    removed, or replaced by something else, since it was listed. Nothing is copied
    into a ``.git`` folder.

    Args:
        source: The folder to copy from. It is trusted itself, its content is not.
        target: A folder that only Agent Forge can write.
        names: Paths relative to *source*, with ``/`` between names.

    Returns:
        The names that were copied.

    Raises:
        CopyLimitError: They are too many, too large or take too long.
        OSError: A file could not be read or written.
    """
    if len(names) > MAX_FILES:
        raise CopyLimitError
    deadline = time.monotonic() + MAX_SECONDS
    left = MAX_BYTES
    copied = []
    for name in names:
        if ".git" in name.lower().split("/"):
            continue
        try:
            left -= _copy_entry(source, target, name, left, deadline)
        except UnsafePathError:
            continue
        except OSError as exc:
            if exc.errno in _CHANGED_MEANWHILE:
                continue
            raise
        copied.append(name)
    return copied


def _copy_entry(source: Path, target: Path, rel: str, left: int, deadline: float) -> int:
    """Copy one file or link; its size. At most *left* bytes, and not after *deadline*."""
    with open_parent(source, rel) as (folder, name):
        info = os.stat(name, dir_fd=folder, follow_symlinks=False)
        if stat.S_ISLNK(info.st_mode):
            link = os.readlink(name, dir_fd=folder)
            with open_parent(target, rel, create=True) as (copy_folder, copy_name):
                os.symlink(link, copy_name, dir_fd=copy_folder)
            return 0
        if not stat.S_ISREG(info.st_mode):
            msg = f"{rel} is not a regular file."
            raise UnsafePathError(msg)
        descriptor = os.open(name, FILE_FLAGS, dir_fd=folder)
    try:
        # Something else may have taken its place since.
        info = os.fstat(descriptor)
        if not stat.S_ISREG(info.st_mode):
            msg = f"{rel} is not a regular file."
            raise UnsafePathError(msg)
        if info.st_size > left:
            raise CopyLimitError
        with open_parent(target, rel, create=True) as (folder, name):
            flags = os.O_WRONLY | os.O_CREAT | os.O_EXCL
            copy = os.open(name, flags, 0o600, dir_fd=folder)
        try:
            _copy_bytes(descriptor, copy, info.st_size, deadline)
            os.fchmod(copy, stat.S_IMODE(info.st_mode) & 0o777)
        finally:
            os.close(copy)
    finally:
        os.close(descriptor)
    return info.st_size


def _copy_bytes(source: int, target: int, size: int, deadline: float) -> None:
    while True:
        if time.monotonic() > deadline:
            raise CopyLimitError
        chunk = os.read(source, min(size, _CHUNK))
        if not chunk:
            return
        size -= len(chunk)
        view = memoryview(chunk)
        while view:
            view = view[os.write(target, view) :]
