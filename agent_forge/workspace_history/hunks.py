"""Hunks between two versions of a file, and applying a chosen subset (ADR-034, #340).

Contents are compared as bytes, line by line, with line endings kept, so
accepting or rejecting a hunk never changes the bytes around it. A file that
is binary, added or deleted is one hunk for the whole file.
"""

from __future__ import annotations

import difflib
import hashlib
from dataclasses import dataclass, field
from typing import Any

#: Lines of unchanged text shown around each hunk.
CONTEXT_LINES = 3
#: Bytes inspected to tell binary from text.
_SNIFF_BYTES = 8192


@dataclass(frozen=True)
class HunkLine:
    """One displayed line of a hunk."""

    #: `` `` (context), ``-`` (removed) or ``+`` (added).
    kind: str
    text: str


@dataclass(frozen=True)
class Hunk:
    """One change between the old and the new version of a file."""

    id: str
    #: 0-based line ranges of the change, as ``[start, end)``.
    old_start: int
    old_end: int
    new_start: int
    new_end: int
    lines: list[HunkLine] = field(default_factory=list)

    def to_json(self) -> dict[str, Any]:
        """Camel-case form for Studio; line numbers are 1-based there."""
        return {
            "id": self.id,
            "oldStart": self.old_start + 1,
            "oldLines": self.old_end - self.old_start,
            "newStart": self.new_start + 1,
            "newLines": self.new_end - self.new_start,
            "lines": [{"kind": line.kind, "text": line.text} for line in self.lines],
        }


def is_binary(data: bytes | None) -> bool:
    """Whether *data* should be reviewed as one opaque blob."""
    if not data:
        return False
    if b"\0" in data[:_SNIFF_BYTES]:
        return True
    try:
        data.decode("utf-8")
    except UnicodeDecodeError:
        return True
    return False


def _display(line: bytes) -> str:
    return line.rstrip(b"\r\n").decode("utf-8", errors="replace")


def _hunk_id(path: str, old_start: int, old: list[bytes], new: list[bytes]) -> str:
    digest = hashlib.sha256()
    for part in (path.encode(), str(old_start).encode(), b"".join(old), b"\0", b"".join(new)):
        digest.update(part)
        digest.update(b"\0")
    return digest.hexdigest()[:16]


def whole_file_hunk(path: str, old: bytes | None, new: bytes | None) -> Hunk:
    """One hunk that replaces the whole file (binary, added or deleted)."""
    old_lines = [] if old is None or is_binary(old) else old.splitlines(keepends=True)
    new_lines = [] if new is None or is_binary(new) else new.splitlines(keepends=True)
    lines = [HunkLine("-", _display(x)) for x in old_lines]
    lines += [HunkLine("+", _display(x)) for x in new_lines]
    digest = hashlib.sha256((old or b"") + b"\0" + (new or b"")).hexdigest()
    return Hunk(
        id=_hunk_id(path, -1, [digest.encode()], [str(new is None).encode()]),
        old_start=0,
        old_end=len(old_lines),
        new_start=0,
        new_end=len(new_lines),
        lines=lines,
    )


_Opcode = tuple[str, int, int, int, int]


def _opcodes(old_lines: list[bytes], new_lines: list[bytes]) -> list[_Opcode]:
    matcher = difflib.SequenceMatcher(a=old_lines, b=new_lines, autojunk=False)
    return [(tag, i1, i2, j1, j2) for tag, i1, i2, j1, j2 in matcher.get_opcodes()]


def line_hunks(path: str, old: bytes, new: bytes) -> list[Hunk]:
    """Line hunks of a text file that exists on both sides."""
    old_lines = old.splitlines(keepends=True)
    new_lines = new.splitlines(keepends=True)
    hunks: list[Hunk] = []
    for tag, i1, i2, j1, j2 in _opcodes(old_lines, new_lines):
        if tag == "equal":
            continue
        before = old_lines[max(i1 - CONTEXT_LINES, 0) : i1]
        after = old_lines[i2 : i2 + CONTEXT_LINES]
        lines = [HunkLine(" ", _display(x)) for x in before]
        lines += [HunkLine("-", _display(x)) for x in old_lines[i1:i2]]
        lines += [HunkLine("+", _display(x)) for x in new_lines[j1:j2]]
        lines += [HunkLine(" ", _display(x)) for x in after]
        hunks.append(
            Hunk(
                id=_hunk_id(path, i1, old_lines[i1:i2], new_lines[j1:j2]),
                old_start=i1,
                old_end=i2,
                new_start=j1,
                new_end=j2,
                lines=lines,
            )
        )
    return hunks


def file_hunks(path: str, old: bytes | None, new: bytes | None) -> list[Hunk]:
    """Every hunk between *old* and *new*; ``None`` means the file is absent."""
    if old == new:
        return []
    if old is None or new is None or is_binary(old) or is_binary(new):
        return [whole_file_hunk(path, old, new)]
    return line_hunks(path, old, new)


def merge(
    path: str, old: bytes | None, new: bytes | None, take_new: set[str]
) -> tuple[bytes | None, set[str]]:
    """The file with only the hunks in *take_new* taken from *new*.

    Every other hunk keeps its *old* text. Returns the merged content
    (``None`` when the file should not exist) and the hunk ids that matched.
    """
    hunks = file_hunks(path, old, new)
    matched = {h.id for h in hunks} & take_new
    if not matched:
        return old, matched
    if old is None or new is None or is_binary(old) or is_binary(new):
        return new, matched
    old_lines = old.splitlines(keepends=True)
    new_lines = new.splitlines(keepends=True)
    out: list[bytes] = []
    by_start = {(h.old_start, h.new_start): h for h in hunks}
    for tag, i1, i2, j1, j2 in _opcodes(old_lines, new_lines):
        if tag == "equal":
            out.extend(old_lines[i1:i2])
            continue
        hunk = by_start[(i1, j1)]
        out.extend(new_lines[j1:j2] if hunk.id in matched else old_lines[i1:i2])
    return b"".join(out), matched
