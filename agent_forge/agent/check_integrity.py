"""Did the agent change the files that decide whether its work passes?

A verified run applies the agent's whole patch before the check runs, test
files included, so an agent could pass by weakening a test. A run can name the
files its check relies on as *protected paths*; this module matches a change
against them and records what it touched.
"""

from __future__ import annotations

import re
from dataclasses import dataclass, field
from functools import lru_cache
from pathlib import PurePosixPath
from typing import TYPE_CHECKING, Any

if TYPE_CHECKING:
    from collections.abc import Iterable

CHECK_TAMPERED_REASON = "check_tampered"
"""``VerificationResult.reason`` of a run that changed its own check without permission."""


@dataclass
class CheckIntegrity:
    """What a run did to the files its check relies on."""

    protected_paths: list[str] = field(default_factory=list)
    """The patterns this run protects."""
    touched: list[str] = field(default_factory=list)
    """Protected files the change adds, edits or deletes, sorted."""
    allowed: bool = False
    """Whether the run may change them; they are listed either way."""

    @property
    def tampered(self) -> bool:
        """Whether the change touched its check without permission."""
        return bool(self.touched) and not self.allowed

    @classmethod
    def from_record(cls, record: Any) -> CheckIntegrity | None:
        """Read a saved record; ``None`` when a run has none, as older reports do."""
        if isinstance(record, cls):
            return record
        if not isinstance(record, dict):
            return None
        return cls(
            protected_paths=[str(item) for item in record.get("protected_paths") or []],
            touched=[str(item) for item in record.get("touched") or []],
            allowed=bool(record.get("allowed", False)),
        )

    def explain(self) -> str:
        """Say which protected files changed and what to do about it."""
        return (
            "The change touches files that decide whether it passes: "
            + ", ".join(self.touched)
            + ". Put them back as they were and fix the code instead. If the task needs "
            "these files to change, say so in your answer: only the person who started "
            "the run can allow it."
        )


def normalize_protected_paths(patterns: Iterable[str] | None) -> list[str]:
    """Validate protected path patterns and drop duplicates, keeping their order.

    Raises:
        ValueError: A pattern is empty, absolute, negated, or climbs out of the workspace.
    """
    out: list[str] = []
    for raw in patterns or ():
        pattern = raw.strip().replace("\\", "/").removeprefix("./").rstrip("/")
        if not pattern or pattern.startswith(("/", "!")) or ".." in PurePosixPath(pattern).parts:
            msg = f"Protected path must be a path or glob inside the repository: {raw!r}"
            raise ValueError(msg)
        if pattern not in out:
            out.append(pattern)
    return out


@lru_cache(maxsize=256)
def _pattern_regex(pattern: str) -> re.Pattern[str]:
    # As in .gitignore: a pattern without a slash matches at any depth, "*" stays
    # inside one folder, "**" crosses folders, and a folder covers what is in it.
    out = "" if "/" in pattern else "(?:.*/)?"
    index = 0
    while index < len(pattern):
        if pattern.startswith("**/", index):
            out += "(?:.*/)?"
            index += 3
        elif pattern.startswith("**", index):
            out += ".*"
            index += 2
        elif pattern[index] == "*":
            out += "[^/]*"
            index += 1
        elif pattern[index] == "?":
            out += "[^/]"
            index += 1
        else:
            out += re.escape(pattern[index])
            index += 1
    return re.compile(f"{out}(?:/.*)?", re.DOTALL)


def match_paths(paths: Iterable[str], patterns: Iterable[str]) -> list[str]:
    """Return the *paths* that any of *patterns* covers, sorted."""
    compiled = [_pattern_regex(pattern) for pattern in patterns]
    return sorted({path for path in paths if any(regex.fullmatch(path) for regex in compiled)})


def describe_protected_paths(patterns: Iterable[str], *, allowed: bool = False) -> str:
    """Task text telling the model which files it must leave alone; empty when none."""
    listed = "\n".join(f"- {pattern}" for pattern in patterns)
    if not listed or allowed:
        return ""
    return (
        "\n\nThese files decide whether your work passes, so do not add, edit or delete them:\n"
        f"{listed}\nA change to one of them fails the run, even when the check passes."
    )
