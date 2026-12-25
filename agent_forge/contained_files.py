"""Read and write files inside a folder that a sandbox can change at the same time.

Code in a sandbox can swap a file or a folder of the workspace for a symbolic
link while Agent Forge works on it from the host. Checking a path first and
using it afterwards leaves time for that. The functions here open every folder
on the way without following links, then act relative to the open folder, so
nothing outside *root* is read, written or removed.

*root* itself is trusted: a sandbox writes below it, never beside it.
"""

from __future__ import annotations

import contextlib
import errno
import os
import secrets
import stat
from pathlib import PurePosixPath
from typing import TYPE_CHECKING

if TYPE_CHECKING:
    from collections.abc import Iterator

# Missing on native Windows, where these functions are not used but are imported.
_O_DIRECTORY = getattr(os, "O_DIRECTORY", 0)
_O_NOFOLLOW = getattr(os, "O_NOFOLLOW", 0)
_O_NONBLOCK = getattr(os, "O_NONBLOCK", 0)
_O_CLOEXEC = getattr(os, "O_CLOEXEC", 0)
_O_PATH = getattr(os, "O_PATH", 0)
_ROOT_FLAGS = os.O_RDONLY | _O_DIRECTORY | _O_CLOEXEC
_FOLDER_FLAGS = _ROOT_FLAGS | _O_NOFOLLOW
#: Open a file to read it. Non-blocking, so a pipe in its place cannot hang the host.
FILE_FLAGS = os.O_RDONLY | _O_NOFOLLOW | _O_NONBLOCK | _O_CLOEXEC


class UnsafePathError(PermissionError):
    """The path leaves the folder, passes through a link, or is not a regular file."""


def _parts(rel: str) -> tuple[str, ...]:
    path = PurePosixPath(rel)
    if path.is_absolute() or not path.parts or ".." in path.parts or "\0" in rel:
        msg = f"{rel} is outside the folder."
        raise UnsafePathError(msg)
    return path.parts


def _is_link(name: str, folder: int) -> bool:
    try:
        return stat.S_ISLNK(os.stat(name, dir_fd=folder, follow_symlinks=False).st_mode)
    except OSError:
        return False


def _enter(name: str, folder: int, rel: str, *, create: bool) -> int:
    if create:
        with contextlib.suppress(FileExistsError):
            os.mkdir(name, dir_fd=folder)
    try:
        return os.open(name, _FOLDER_FLAGS, dir_fd=folder)
    except OSError as exc:
        # Linux says ENOTDIR for a link here, other systems ELOOP.
        if exc.errno in (errno.ELOOP, errno.ENOTDIR) and _is_link(name, folder):
            msg = f"{rel} passes through a link."
            raise UnsafePathError(msg) from exc
        raise


@contextlib.contextmanager
def open_parent(
    root: str | os.PathLike[str], rel: str, *, create: bool = False
) -> Iterator[tuple[int, str]]:
    """Open the folder that holds *rel*; yields its descriptor and the last name."""
    *folders, name = _parts(rel)
    current = os.open(root, _ROOT_FLAGS)
    try:
        for folder in folders:
            entered = _enter(folder, current, rel, create=create)
            os.close(current)
            current = entered
        yield current, name
    finally:
        os.close(current)


def _enter_with_rights(name: str, folder: int | None, rights: int) -> tuple[int, int | None]:
    """Open the folder *name*, giving its owner *rights* first.

    Returns its descriptor, and its earlier mode when that was changed.
    """
    found = os.stat(name, dir_fd=folder, follow_symlinks=folder is None)
    flags = _ROOT_FLAGS if folder is None else _FOLDER_FLAGS
    if found.st_mode & rights == rights or found.st_uid != os.geteuid():
        return os.open(name, flags, dir_fd=folder), None
    if not stat.S_ISDIR(found.st_mode):
        raise NotADirectoryError(errno.ENOTDIR, os.strerror(errno.ENOTDIR), name)
    if not _O_PATH:
        earlier = stat.S_IMODE(found.st_mode)
        os.chmod(name, earlier | rights, dir_fd=folder, follow_symlinks=folder is None)
        try:
            return os.open(name, flags, dir_fd=folder), earlier
        except OSError:
            os.chmod(name, earlier, dir_fd=folder, follow_symlinks=folder is None)
            raise
    # Linux changes a mode by path only, so name the open folder instead.
    follow = 0 if folder is None else _O_NOFOLLOW
    handle = os.open(name, _O_PATH | _O_DIRECTORY | _O_CLOEXEC | follow, dir_fd=folder)
    try:
        earlier = stat.S_IMODE(os.fstat(handle).st_mode)
        os.chmod(f"/proc/self/fd/{handle}", earlier | rights)
        try:
            return os.open(".", _FOLDER_FLAGS, dir_fd=handle), earlier
        except OSError:
            os.chmod(f"/proc/self/fd/{handle}", earlier)
            raise
    finally:
        os.close(handle)


@contextlib.contextmanager
def owner_rights(
    root: str | os.PathLike[str], rel: str = "_", *, rights: int = 0o700
) -> Iterator[None]:
    """For a moment, give the owner *rights* on *root* and on each folder down to *rel*.

    A command can take them away, so that Agent Forge could not move a file
    out. No link is followed. Afterwards each folder has its earlier mode again,
    unless something else changed it meanwhile. A folder whose mode cannot be
    changed is left alone, and what is tried inside then fails as it would have.
    """
    opened: list[tuple[int, int | None]] = []
    try:
        with contextlib.suppress(OSError):
            for name in (os.fspath(root), *_parts(rel)[:-1]):
                parent = opened[-1][0] if opened else None
                opened.append(_enter_with_rights(name, parent, rights))
        yield
    finally:
        for folder, earlier in reversed(opened):
            if earlier is not None:
                with contextlib.suppress(OSError):
                    if stat.S_IMODE(os.fstat(folder).st_mode) == earlier | rights:
                        os.fchmod(folder, earlier)
            os.close(folder)


def _regular_mode(name: str, folder: int) -> int | None:
    try:
        mode = os.stat(name, dir_fd=folder, follow_symlinks=False).st_mode
    except FileNotFoundError:
        return None
    return stat.S_IMODE(mode) if stat.S_ISREG(mode) else None


def file_mode(root: str | os.PathLike[str], rel: str) -> int | None:
    """Permissions of the regular file *rel* under *root*; ``None`` when there is none."""
    try:
        with open_parent(root, rel) as (folder, name):
            return _regular_mode(name, folder)
    except (FileNotFoundError, NotADirectoryError):
        return None


def write_file(
    root: str | os.PathLike[str], rel: str, data: bytes, *, mode: int | None = None
) -> None:
    """Write *data* to *rel* under *root* in one step, creating folders as needed.

    A link at *rel* is replaced, never followed.

    Args:
        root: The folder to stay in.
        rel: Path relative to *root*.
        data: The whole content.
        mode: Permissions; by default those of the file replaced, else ``0o644``.

    Raises:
        UnsafePathError: *rel* leaves *root* or passes through a link.
        OSError: The file cannot be written.
    """
    with open_parent(root, rel, create=True) as (folder, name):
        if mode is None:
            kept = _regular_mode(name, folder)
            mode = 0o644 if kept is None else kept
        temporary = f".af-{secrets.token_hex(8)}.tmp"
        flags = os.O_WRONLY | os.O_CREAT | os.O_EXCL | _O_NOFOLLOW | _O_CLOEXEC
        handle = os.fdopen(os.open(temporary, flags, 0o600, dir_fd=folder), "wb")
        try:
            with handle:
                handle.write(data)
                handle.flush()
                os.fchmod(handle.fileno(), mode)
            os.replace(temporary, name, src_dir_fd=folder, dst_dir_fd=folder)
        except BaseException:
            with contextlib.suppress(OSError):
                os.unlink(temporary, dir_fd=folder)
            raise


def write_link(root: str | os.PathLike[str], rel: str, target: str) -> None:
    """Make *rel* under *root* a symbolic link to *target*, replacing a file there."""
    with open_parent(root, rel, create=True) as (folder, name):
        with contextlib.suppress(FileNotFoundError):
            os.unlink(name, dir_fd=folder)
        os.symlink(target, name, dir_fd=folder)


def read_file(root: str | os.PathLike[str], rel: str, *, max_bytes: int | None = None) -> bytes:
    """The content of the regular file *rel* under *root*.

    Raises:
        UnsafePathError: *rel* leaves *root*, passes through or is a link, or is
            not a regular file.
        FileNotFoundError: There is no such file.
        ValueError: It is larger than *max_bytes*.
    """
    with open_parent(root, rel) as (folder, name):
        return read_entry(folder, name, rel, max_bytes=max_bytes)


def read_entry(folder: int, name: str, rel: str, *, max_bytes: int | None = None) -> bytes:
    """The content of the regular file *name* in the open *folder*.

    *rel* is its name for messages. Raises like :func:`read_file`.
    """
    try:
        descriptor = os.open(name, FILE_FLAGS, dir_fd=folder)
    except OSError as exc:
        if exc.errno in (errno.ELOOP, errno.ENXIO):
            msg = f"{rel} is not a regular file."
            raise UnsafePathError(msg) from exc
        raise
    if not stat.S_ISREG(os.fstat(descriptor).st_mode):
        os.close(descriptor)
        msg = f"{rel} is not a regular file."
        raise UnsafePathError(msg)
    with os.fdopen(descriptor, "rb") as handle:
        data = handle.read() if max_bytes is None else handle.read(max_bytes + 1)
    if max_bytes is not None and len(data) > max_bytes:
        msg = f"{rel} is larger than {max_bytes} bytes."
        raise ValueError(msg)
    return data


def make_folder(root: str | os.PathLike[str], rel: str) -> None:
    """Make the folder *rel* under *root*, and those above it; an existing one is fine."""
    with open_parent(root, f"{rel}/_", create=True):
        pass


def remove_file(root: str | os.PathLike[str], rel: str) -> None:
    """Remove the file or link *rel* under *root*; a missing one is fine."""
    with (
        contextlib.suppress(FileNotFoundError, NotADirectoryError),
        open_parent(root, rel) as (folder, name),
    ):
        os.unlink(name, dir_fd=folder)


def remove_empty_parents(root: str | os.PathLike[str], rel: str) -> None:
    """Remove the folders above *rel* that are empty, up to *root*."""
    for parent in PurePosixPath(rel).parents:
        if not parent.parts:
            return
        try:
            with open_parent(root, str(parent)) as (folder, name):
                os.rmdir(name, dir_fd=folder)
        except OSError:
            return


__all__ = [
    "FILE_FLAGS",
    "UnsafePathError",
    "file_mode",
    "make_folder",
    "open_parent",
    "owner_rights",
    "read_file",
    "remove_empty_parents",
    "remove_file",
    "write_file",
    "write_link",
]
