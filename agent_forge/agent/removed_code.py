"""What a change removed, to explain an original test that cannot run (#973).

When a change moves or renames code and updates the tests that use it, the
original tests fail on the changed code before they check anything. That says
nothing about the change. This module finds the evidence in the change itself:
a file it deleted, or a name it removed from the file that held it. It reads
no test runner's output format and knows no language.
"""

from __future__ import annotations

import re
from dataclasses import dataclass, field
from pathlib import Path, PurePosixPath
from typing import TYPE_CHECKING

if TYPE_CHECKING:
    from collections.abc import Callable, Iterable

READ_ERRORS = (ValueError, OSError)

MAX_FILES = 300
"""Changed files read for removed names; a larger change is only partly read."""
MAX_FILE_CHARS = 500_000
_SEPARATORS = ("/", ".", "::", "\\")
_NAME = re.compile(r"[A-Za-z_][A-Za-z0-9_]*")
_TWO_WORDS = re.compile(r"[A-Za-z0-9]_[A-Za-z0-9]|[a-z0-9][A-Z]")
_MIN_PLAIN_NAME_CHARS = 12


def _names(text: str) -> set[str]:
    return set(_NAME.findall(text))


def _specific(name: str) -> bool:
    """Whether *name* is made of several words or long, so unlikely to be a common word."""
    return bool(_TWO_WORDS.search(name)) or len(name) >= _MIN_PLAIN_NAME_CHARS


def _spellings(path: str) -> tuple[str, ...]:
    """Ways code or a tool's message may name the file at *path*.

    The extension is dropped, each usual separator is tried, and leading folders
    may be left out as long as two parts remain: ``src/shop/cart.py`` is also
    ``shop.cart`` and ``shop::cart``.
    """
    pure = PurePosixPath(path)
    return _joined([*pure.parts[:-1], pure.name.split(".")[0]])


def _joined(parts: list[str]) -> tuple[str, ...]:
    """Each run of two or more trailing *parts*, joined by each usual separator."""
    found: list[str] = []
    for start in range(len(parts) - 1):
        found.extend(separator.join(parts[start:]) for separator in _SEPARATORS)
    return tuple(found)


@dataclass(frozen=True)
class _ChangedFile:
    path: str
    spellings: tuple[str, ...]
    deleted: bool
    gone: frozenset[str]
    """Specific names the file held before the change and no longer holds."""

    def named_in(self, text: str) -> bool:
        return any(spelling in text for spelling in self.spellings)

    def named_in_parts(self, text: str, names: set[str]) -> bool:
        """Whether *text* names the file's folder and, apart from it, the file."""
        pure = PurePosixPath(self.path)
        folders = _joined(list(pure.parent.parts))
        return pure.name.split(".")[0] in names and any(folder in text for folder in folders)


@dataclass(frozen=True)
class RemovedCode:
    """The code a change removed, and the original text of the tests it edited."""

    files: tuple[_ChangedFile, ...] = ()
    tests: dict[str, str] = field(default_factory=dict)

    def explain(self, test: str, output: str) -> str:
        """Say why the original of *test* cannot run on the changed code, or ``""``.

        It cannot when it names a file the change deleted, or a file together with
        a name the change removed from it, and its failing *output* names the
        same thing. Anything less keeps the failure a failure.
        """
        text = self.tests.get(test, "")
        if not text:
            return ""
        in_test, in_output = _names(text), _names(output)
        for changed in self.files:
            if changed.deleted:
                whole = changed.named_in(text) and changed.named_in(output)
                # As in "take cart from shop.orders": the folder, then the file.
                apart = changed.named_in_parts(text, in_test) and changed.named_in_parts(
                    output, in_output
                )
                if whole or apart:
                    return f"{changed.path} was deleted or moved"
                continue
            removed = changed.gone & in_test & in_output
            if removed and changed.named_in(text):
                return f"{min(removed)} is no longer in {changed.path}"
        return ""


def find_removed_code(
    statuses: dict[str, str],
    tests: Iterable[str],
    before: Callable[[str], str],
    after: Callable[[str], str],
) -> RemovedCode:
    """Read what a change removed.

    Args:
        statuses: The git status letter of each changed path.
        tests: The edited tests whose originals are checked.
        before: Returns a file's text before the change, ``""`` when unreadable.
        after: Returns a file's text after the change, ``""`` when unreadable.
    """
    edited = list(tests)
    files: list[_ChangedFile] = []
    others = [path for path, status in statuses.items() if status != "A" and path not in edited]
    for path in sorted(others)[:MAX_FILES]:
        deleted = statuses[path] == "D"
        gone: set[str] = set()
        if not deleted:
            old = before(path)[:MAX_FILE_CHARS]
            gone = {name for name in _names(old) - _names(after(path)) if _specific(name)}
            if not gone:
                continue
        files.append(_ChangedFile(path, _spellings(path), deleted, frozenset(gone)))
    return RemovedCode(tuple(files), {path: before(path)[:MAX_FILE_CHARS] for path in edited})


def removed_code_in(
    checkout: Path,
    statuses: dict[str, str],
    tests: Iterable[str],
    show_before: Callable[[str], bytes],
) -> RemovedCode:
    """Read what the change applied in *checkout* removed.

    Args:
        checkout: A folder that holds the changed files.
        statuses: The git status letter of each changed path.
        tests: The edited tests whose originals are checked.
        show_before: Returns a file's content before the change, or raises
            ``ValueError`` or ``OSError``.
    """
    root = checkout.resolve()

    def _before(path: str) -> str:
        try:
            return show_before(path).decode(errors="replace")
        except READ_ERRORS:
            return ""

    def _after(path: str) -> str:
        target = root / path
        try:
            # The agent wrote these files: a link may point outside the checkout.
            if target.is_symlink() or not target.resolve().is_relative_to(root):
                return ""
            return target.read_text(errors="replace")[:MAX_FILE_CHARS]
        except READ_ERRORS:
            return ""

    return find_removed_code(statuses, tests, _before, _after)
