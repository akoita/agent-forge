"""Let one program at a time run a folder's threads (RFC-013).

Running workers are known only to the program that started them. The lock tells
every other program that they are alive, so none marks them as stopped or starts
them again. The operating system releases it when the program ends, even after a
crash. Without ``fcntl`` (native Windows) there is no lock.
"""

from __future__ import annotations

import os
import sys
import threading
import time
from contextlib import contextmanager
from pathlib import Path
from typing import TYPE_CHECKING

try:
    import fcntl
except ImportError:  # pragma: no cover - native Windows
    fcntl = None  # type: ignore[assignment]

if TYPE_CHECKING:
    from collections.abc import Iterator

_LOCK_NAME = "threads.lock"
#: A reader's check holds the file for an instant, so a writer tries again briefly.
_TRIES = 10
_PAUSE_SECONDS = 0.02

_guard = threading.Lock()
#: This process's locks: lock file to its descriptor and number of holders.
_held: dict[Path, tuple[int, int]] = {}


class FolderBusyError(RuntimeError):
    """Another program runs this folder's threads."""


class FolderHold:
    """One holder's share of the folder; :meth:`release` gives it back once."""

    def __init__(self, path: Path) -> None:
        self._path: Path | None = path

    def release(self) -> None:
        """Give the share back. The last one frees the folder for other programs."""
        with _guard:
            path, self._path = self._path, None
            if path is None:
                return
            fd, holders = _held[path]
            if holders > 1:
                _held[path] = (fd, holders - 1)
                return
            del _held[path]
            os.close(fd)


def hold_folder(ledger_dir: str | Path) -> FolderHold:
    """Take the folder whose ledger is in *ledger_dir* for this program.

    Holds nest: the folder is free again once every one is released.

    Raises:
        FolderBusyError: Another program holds it.
    """
    path = Path(ledger_dir).resolve() / _LOCK_NAME
    with _guard:
        if path in _held:
            fd, holders = _held[path]
            _held[path] = (fd, holders + 1)
            return FolderHold(path)
        path.parent.mkdir(parents=True, exist_ok=True)
        fd = os.open(path, os.O_RDWR | os.O_CREAT, 0o600)
        try:
            _lock(fd, path)
            os.ftruncate(fd, 0)
            os.pwrite(fd, f"{os.getpid()} {_program()}".encode(), 0)
        except BaseException:
            os.close(fd)
            raise
        _held[path] = (fd, 1)
        return FolderHold(path)


@contextmanager
def holding_folder(ledger_dir: str | Path) -> Iterator[None]:
    """Hold the folder for the length of a ``with`` block (see :func:`hold_folder`)."""
    hold = hold_folder(ledger_dir)
    try:
        yield
    finally:
        hold.release()


def is_held(ledger_dir: str | Path) -> bool:
    """Whether any living program holds the folder, this one included."""
    path = Path(ledger_dir).resolve() / _LOCK_NAME
    with _guard:
        if path in _held:
            return True
    return held_elsewhere(ledger_dir)


def held_elsewhere(ledger_dir: str | Path) -> bool:
    """Whether another program runs this folder's threads now."""
    path = Path(ledger_dir).resolve() / _LOCK_NAME
    with _guard:
        if fcntl is None or path in _held:
            return False
        try:
            fd = os.open(path, os.O_RDONLY)
        except OSError:
            return False
        try:
            fcntl.flock(fd, fcntl.LOCK_SH | fcntl.LOCK_NB)
        except BlockingIOError:
            return True
        finally:
            os.close(fd)
        return False


def _lock(fd: int, path: Path) -> None:
    if fcntl is None:
        return
    for attempt in range(_TRIES):
        try:
            fcntl.flock(fd, fcntl.LOCK_EX | fcntl.LOCK_NB)
        except BlockingIOError:
            if attempt < _TRIES - 1:
                time.sleep(_PAUSE_SECONDS)
        else:
            return
    msg = (
        f"This folder's threads are run by {_holder(path)}. Use them there, "
        "or try again when they are done."
    )
    raise FolderBusyError(msg)


def _program() -> str:
    return Path(sys.argv[0]).name or "python"


def _holder(path: Path) -> str:
    try:
        pid, _, program = path.read_text(encoding="utf-8").partition(" ")
    except OSError:
        pid, program = "", ""
    return f"another program ({program}, process {pid})" if pid else "another program"
