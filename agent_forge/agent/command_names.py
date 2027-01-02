"""New files named like a word of the check command.

A check command names the programs, scripts and folders it runs. Files and
folders a change adds under one of those names are listed apart, so a person
can look at them before trusting the result. Only the command's text, the
scripts it names and the list of added paths are read: nothing here knows a
language or a tool.
"""

from __future__ import annotations

import re
import subprocess
from dataclasses import dataclass, field
from typing import TYPE_CHECKING, Any

from agent_forge import contained_files
from agent_forge.visible_text import one_line

if TYPE_CHECKING:
    from collections.abc import Callable, Mapping
    from pathlib import Path

NAMED_LIKE_COMMAND_KEY = "named_like_command"
"""Ticket metadata: the saved :class:`NamedLikeCommand` of a checked change."""

MAX_SCRIPT_BYTES = 64 * 1024
"""A script the command names is read for its words up to this size."""

MAX_SCRIPTS = 40
"""At most this many places are tried for the scripts a command names."""

MAX_LISTED = 20
"""At most this many paths are named; the rest are counted."""

_EXTENSION_LETTERS = 3
"""A last dotted part this short is a file extension, not a name."""

_TOKEN = re.compile(r"[^\s;|&<>()\"'`=$,:{}\[\]]+")


class UnreadableError(Exception):
    """A script is there but cannot be read for its names."""


@dataclass
class NamedLikeCommand:
    """What a change adds under a name its check command uses."""

    paths: list[str] = field(default_factory=list)
    """The added files and folders, the shallowest first."""
    more: int = 0
    """How many further paths are not named in :attr:`paths`."""
    unread: list[str] = field(default_factory=list)
    """Scripts the command names whose words could not be read."""
    unknown: bool = False
    """True when the added files could not be listed at all."""
    hidden: bool = False
    """True when the change itself made one of the :attr:`unread` scripts unreadable."""

    @classmethod
    def from_record(cls, record: Any) -> NamedLikeCommand | None:
        """Read a saved record; ``None`` when there is none, as in older reports."""
        if isinstance(record, cls):
            return record
        if not isinstance(record, dict):
            return None
        more = record.get("more")
        return cls(
            paths=[str(item) for item in record.get("paths") or []],
            more=more if isinstance(more, int) else 0,
            unread=[str(item) for item in record.get("unread") or []],
            unknown=bool(record.get("unknown")),
            hidden=bool(record.get("hidden")),
        )

    @property
    def waits_for_person(self) -> bool:
        """True when a person should look before the change lands."""
        return bool(self.paths or self.unknown or self.hidden)

    def adds_to(self, record: Any) -> bool:
        """True when a person should look and the saved *record* does not already say so."""
        known = NamedLikeCommand.from_record(record or None) or NamedLikeCommand()
        return self.waits_for_person and not (
            set(self.paths) <= set(known.paths)
            and self.more <= known.more
            and (known.unknown or not self.unknown)
            and (known.hidden or not self.hidden)
        )

    def __bool__(self) -> bool:
        """True when there is something to tell the reader."""
        return bool(self.paths or self.unread or self.unknown)

    def shown(self) -> str:
        """The paths on one line, each safe to print."""
        text = ", ".join(shown_path(path) for path in self.paths)
        return f"{text} and {self.more} more" if self.more else text

    def summary(self) -> str:
        """Say in a sentence or two what a reader should look at; ``""`` when nothing."""
        parts: list[str] = []
        if self.unknown:
            parts.append("Could not list the files the change adds")
        if self.paths:
            parts.append(
                f"New and named like a word of the check command: {self.shown()}. "
                "Look at them before you trust the check"
            )
        if self.unread:
            scripts = ", ".join(shown_path(path) for path in self.unread)
            parts.append(f"Could not read the names in {scripts}")
        return ". ".join(parts)


def shown_path(path: str) -> str:
    """*path* on one line, in backticks, with nothing that could end them."""
    return "`" + one_line(path).replace("`", "'") + "`"


def _stem(segment: str) -> str:
    """The name of one path segment without its extensions, in lower case."""
    return segment.lstrip(".").split(".", 1)[0].lower()


def _dotted(segment: str) -> list[str]:
    """Every dotted part of *segment* in lower case, without a file extension."""
    parts = [part.lower() for part in segment.split(".") if part]
    if len(parts) > 1 and len(parts[-1]) <= _EXTENSION_LETTERS:
        parts.pop()
    return parts


def _names(text: str) -> tuple[set[str], list[str]]:
    """Return the names *text* uses, and the paths it spells, in order."""
    names: set[str] = set()
    paths: list[str] = []
    for found in _TOKEN.findall(text):
        token = found
        if token.startswith("-"):
            # An option can carry a name in the same word.
            token = token.lstrip("-")[1:]
        else:
            paths.append(token.replace("\\", "/").removeprefix("./"))
        for segment in re.split(r"[/\\]", token):
            names.update(p for p in _dotted(segment) if len(p) > 1 and not p.isdigit())
    return names, list(dict.fromkeys(paths))


def _places(paths: list[str]) -> list[str]:
    """Where to look for the scripts: each path, then each under the others."""
    safe = [p for p in paths if p and not p.startswith("/") and ".." not in p.split("/")]
    under = [f"{folder.rstrip('/')}/{path}" for folder in safe for path in safe if folder != path]
    return list(dict.fromkeys([*safe, *under]))[:MAX_SCRIPTS]


def command_names(
    command: str, *readers: Callable[[str], bytes | None]
) -> tuple[set[str], list[str]]:
    """Return the names *command* uses, and the scripts that could not be read.

    Each of *readers* gives one version of a repository file. The scripts the
    command names are read in every version, one level deep, and all their
    names count, so a change to a script cannot take a name away.
    """
    names, paths = _names(command)
    unread: list[str] = []
    for path in _places(paths):
        for read in readers:
            try:
                content = read(path)
            except UnreadableError:
                unread.append(path)
                continue
            if content is None:
                continue
            if len(content) > MAX_SCRIPT_BYTES or b"\0" in content:
                unread.append(path)
                continue
            names |= _names(content.decode("utf-8", errors="replace"))[0]
    return names, list(dict.fromkeys(unread))


def added_like_command(
    names: set[str], statuses: Mapping[str, str], had_folder: Callable[[str], bool]
) -> NamedLikeCommand:
    """Return the added paths whose own name is one of *names*.

    A path is an added file, or a folder that *had_folder* says the base
    revision did not have. A file added inside a folder that was already there
    under that name is not listed: the command already meant that folder.
    """
    found: set[str] = set()
    for path, status in statuses.items():
        if not status.startswith("A"):
            continue
        parts = path.split("/")
        for depth, part in enumerate(parts, start=1):
            if _stem(part) not in names:
                continue
            prefix = "/".join(parts[:depth])
            if depth == len(parts) or not had_folder(prefix):
                found.add(prefix)
                break
    ordered = sorted(found, key=lambda item: (item.count("/"), item))
    return NamedLikeCommand(ordered[:MAX_LISTED], max(0, len(ordered) - MAX_LISTED))


def read_in(checkout: Path) -> Callable[[str], bytes | None]:
    """Return a reader of the files in *checkout* as they are now, links refused."""

    def _read(path: str) -> bytes | None:
        try:
            if contained_files.file_mode(checkout, path) is None:
                try:
                    is_link = (checkout / path).is_symlink()
                except OSError:
                    return None
                if is_link:
                    raise UnreadableError(path)
                return None
            return contained_files.read_file(checkout, path, max_bytes=MAX_SCRIPT_BYTES)
        except (PermissionError, ValueError) as exc:
            raise UnreadableError(path) from exc
        except OSError:
            return None

    return _read


class _Base:
    """The base revision of a checkout, read through *git*, which raises on failure."""

    def __init__(self, git: Callable[..., bytes], revision: str) -> None:
        self._git = git
        self._revision = revision

    def _entry(self, path: str) -> tuple[str, str, str] | None:
        """Return the mode, type and id of *path*, or ``None`` when it is not there."""
        try:
            listed = self._git("--literal-pathspecs", "ls-tree", "-z", self._revision, "--", path)
        except (ValueError, OSError, subprocess.TimeoutExpired) as exc:
            raise UnreadableError(path) from exc
        head = listed.decode(errors="replace").split("\0")[0].split("\t")[0].split()
        return (head[0], head[1], head[2]) if len(head) == 3 else None

    def had_folder(self, path: str) -> bool:
        """Return True when *path* was a folder."""
        try:
            entry = self._entry(path.rstrip("/"))
        except UnreadableError:
            return False  # not known to be there, so the path is listed
        return entry is not None and entry[1] == "tree"

    def read(self, path: str) -> bytes | None:
        """Return the content of the file *path*, or ``None`` when there was none."""
        entry = self._entry(path.rstrip("/"))
        if entry is None or entry[1] != "blob":
            return None
        if entry[0] == "120000":
            raise UnreadableError(path)
        try:
            if int(self._git("cat-file", "-s", entry[2])) > MAX_SCRIPT_BYTES:
                raise UnreadableError(path)
            return self._git("cat-file", "blob", entry[2])
        except (ValueError, OSError, subprocess.TimeoutExpired) as exc:
            raise UnreadableError(path) from exc


def named_like_command_in(
    checkout: Path,
    commands: list[str],
    statuses: Mapping[str, str],
    git: Callable[..., bytes],
    base_revision: str,
) -> NamedLikeCommand | None:
    """List what the change in *checkout* adds under a name its *commands* use.

    Call it before a check runs there, since a check can alter the files.
    *git* runs a git command in the checkout and raises when it fails; the
    scripts are read as they were at *base_revision* and as they are now.
    Returns ``None`` when there is nothing to say.
    """
    command = "\n".join(item for item in commands if item)
    if not statuses or not command:
        return None
    base = _Base(git, base_revision)
    names, unread = command_names(command, base.read, read_in(checkout))
    listed = added_like_command(names, statuses, base.had_folder)
    listed.unread = unread
    listed.hidden = any(path in statuses for path in unread)
    return listed or None
