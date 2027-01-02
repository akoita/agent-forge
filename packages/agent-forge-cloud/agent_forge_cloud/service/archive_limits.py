"""Limits on what a caller's source archive may become once it is unpacked.

The archive itself is checked against ``service.max_source_size_bytes`` before
it is opened. A small one can still hold a lot, so the same limit applies to
what comes out of it.
"""

from __future__ import annotations

import gzip
import os
from typing import IO, TYPE_CHECKING

if TYPE_CHECKING:
    from pathlib import Path

#: Most entries one archive may have.
MAX_ENTRIES = 50_000
#: What a tar file may use for its own headers, on top of the files in it.
_HEADER_BYTES = MAX_ENTRIES * 2048
_CHUNK = 1024 * 1024


class ArchiveTooLargeError(OSError):
    """An archive holds more than the service accepts."""


class UnpackBudget:
    """Counts what one archive unpacks to."""

    def __init__(self, max_bytes: int) -> None:
        self.max_bytes = max_bytes
        self._bytes = 0
        self._entries = 0

    def entry(self) -> None:
        """Count one entry."""
        self._entries += 1
        if self._entries > MAX_ENTRIES:
            msg = f"it has more than {MAX_ENTRIES} entries"
            raise ArchiveTooLargeError(msg)

    def copy(self, source: IO[bytes], target: Path) -> None:
        """Write *source* to *target*, and stop at the limit whatever the archive declares."""
        with target.open("wb") as handle:
            while chunk := source.read(_CHUNK):
                self._bytes += len(chunk)
                if self._bytes > self.max_bytes:
                    raise too_large(self.max_bytes)
                handle.write(chunk)


def too_large(max_bytes: int) -> ArchiveTooLargeError:
    """The error for an archive that unpacks to more than *max_bytes*."""
    return ArchiveTooLargeError(f"it unpacks to more than {max_bytes} bytes")


class BoundedGzip(gzip.GzipFile):
    """A gzip file that stops before it unpacks much more than *max_bytes*.

    Reading the list of a tar file already unpacks all of it, and a header can
    declare any size for itself.
    """

    def __init__(self, path: Path, max_bytes: int) -> None:
        super().__init__(path, "rb")
        self._max_bytes = max_bytes
        self._end = max_bytes + _HEADER_BYTES
        self._at = 0  # tell() asks seek(), so the place is kept here

    def read(self, size: int | None = -1) -> bytes:
        """Read like a gzip file, up to the limit."""
        left = self._end - self._at
        data = super().read(left + 1 if size is None or size < 0 else min(size, left + 1))
        if len(data) > left:
            raise too_large(self._max_bytes)
        self._at += len(data)
        return data

    def seek(self, offset: int, whence: int = os.SEEK_SET) -> int:
        """Move like a gzip file, up to the limit."""
        target = offset + (self._at if whence == os.SEEK_CUR else 0)
        if target > self._end:
            raise too_large(self._max_bytes)
        self._at = super().seek(offset, whence)
        return self._at


__all__ = ["MAX_ENTRIES", "ArchiveTooLargeError", "BoundedGzip", "UnpackBudget", "too_large"]
