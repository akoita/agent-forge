"""What a ticket's change did to its own check, kept with the ticket (#843).

A passing check says little when the change also edited the tests. This record
names the files that decide the result and that the change touched, whether or
not the user protects any. The issue report and the pull request both read it.
"""

from __future__ import annotations

import re
from dataclasses import asdict, dataclass, field
from typing import TYPE_CHECKING, Any

from agent_forge.agent.check_integrity import match_paths
from agent_forge.agent.command_names import shown_path
from agent_forge.agent.original_tests import edited_tests

if TYPE_CHECKING:
    from collections.abc import Iterable, Mapping

    from agent_forge.config import VerifySettings

CHECK_RECORD_KEY = "check_integrity"
"""Ticket metadata: the saved :class:`CheckRecord` of the newest checked change."""

MAX_FILES = 200
"""At most this many changed files are kept with a ticket."""

_MAX_SHOWN = 10
_WORD = re.compile(r"[^\s;|&<>()\"'`=]+")


@dataclass(frozen=True)
class CheckRecord:
    """The files of a change that matter to whoever trusts its check."""

    protected: list[str] = field(default_factory=list)
    """Files the user protects that the change touches."""
    allowed: bool = False
    """Whether the user lets changes touch protected files."""
    edited: list[str] = field(default_factory=list)
    """Existing tests it edits or deletes, and files its check command names."""
    files: list[str] = field(default_factory=list)
    """Every file it touches, up to :data:`MAX_FILES`."""
    more: int = 0
    """How many further files are not in :attr:`files`."""
    unknown: bool = False
    """True when the files of the change could not be listed."""

    @classmethod
    def from_record(cls, record: Any) -> CheckRecord | None:
        """Read a saved record; ``None`` when there is none, as on older tickets."""
        if not isinstance(record, dict) or "files" not in record:
            return None
        more = record.get("more")
        return cls(
            protected=[str(item) for item in record.get("protected") or []],
            allowed=bool(record.get("allowed")),
            edited=[str(item) for item in record.get("edited") or []],
            files=[str(item) for item in record.get("files") or []],
            more=more if isinstance(more, int) else 0,
            unknown=bool(record.get("unknown")),
        )

    def to_metadata(self) -> dict[str, Any]:
        """Return the ticket metadata entry."""
        return asdict(self)

    @property
    def touched(self) -> list[str]:
        """Every file of the check that the change touches, protected ones first."""
        return [*self.protected, *(path for path in self.edited if path not in self.protected)]

    def summary(self) -> str:
        """One sentence or two for a person who decides whether to trust the check."""
        if self.unknown:
            return "Unknown: the files of this change could not be listed."
        parts = []
        if self.protected:
            how = "which your settings allow" if self.allowed else "which is not allowed"
            parts.append(f"Yes, protected files were changed, {how}: {shown(self.protected)}.")
        others = [path for path in self.edited if path not in self.protected]
        if others:
            lead = "Also existing tests" if parts else "Yes, existing tests"
            parts.append(f"{lead} or check scripts were changed: {shown(others)}.")
        return " ".join(parts) or "No existing test, check script or protected file was changed."


def shown(paths: list[str]) -> str:
    """The first *paths* in backticks, and how many more there are."""
    named = ", ".join(shown_path(path) for path in paths[:_MAX_SHOWN])
    rest = len(paths) - _MAX_SHOWN
    return f"{named} and {rest} more" if rest > 0 else named


def record_check(
    changed: Mapping[str, str],
    rules: VerifySettings | None,
    commands: Iterable[str],
    *,
    unknown: bool = False,
) -> CheckRecord:
    """Say what a change did to its own check.

    Args:
        changed: Each path the change touches, with its git status letter.
        rules: The user's ``[verify]`` settings, for protected paths and test names.
        commands: The commands that check the change. A file one names counts as
            part of the check.
        unknown: True when *changed* is empty because it could not be listed.
    """
    protected = match_paths(changed, rules.protected_paths) if rules is not None else []
    words = {word.removeprefix("./") for text in commands for word in _WORD.findall(text)}
    named = {path for path in changed if path in words}
    edited = {*edited_tests(dict(changed), rules.test_paths if rules is not None else []), *named}
    files = sorted(changed)
    return CheckRecord(
        protected=protected,
        allowed=rules.allow_check_changes if rules is not None else False,
        edited=sorted(edited),
        files=files[:MAX_FILES],
        more=max(0, len(files) - MAX_FILES),
        unknown=unknown,
    )


__all__ = ["CHECK_RECORD_KEY", "MAX_FILES", "CheckRecord", "record_check", "shown"]
