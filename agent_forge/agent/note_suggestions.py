"""Notes an agent suggests for a project's memory, waiting for the user's answer.

Later chats follow a project's notes, so text an agent wrote, which can come from a
web page or a file, reaches them only after a person read it. Until then it waits
here, outside the project: no agent reads it back and no sandbox mounts the file.
"""

from __future__ import annotations

import contextlib
import hashlib
import json
import os
import secrets
import tempfile
import threading
from dataclasses import asdict, dataclass, replace
from typing import TYPE_CHECKING, Any

from agent_forge import config as _config
from agent_forge.agent.memory import RepoMemoryStore, normalize_note
from agent_forge.agent.private_details import find_private_details
from agent_forge.outside_text import outside_text_was_read
from agent_forge.visible_text import is_invisible

if TYPE_CHECKING:
    from collections.abc import Iterator
    from pathlib import Path

    from agent_forge.agent.memory import MemoryEntry

#: The longest note an agent may suggest. Every chat reads each note.
MAX_NOTE_CHARS = 400
#: How many suggestions may wait in one project.
MAX_WAITING = 20
#: How many answers are remembered: a dismissed note is not suggested again, and a
#: chat can say what became of a note.
_MAX_ANSWERS = 200

_lock = threading.Lock()


class NoteSuggestionError(ValueError):
    """A note could not be suggested or found; the message says why."""


@dataclass(frozen=True)
class NoteSuggestion:
    """One note waiting for the user's answer.

    It never changes: a note that differs in anything gets its own id, so an
    answer always belongs to what the user saw.
    """

    id: str
    """A random id, not the one the note gets in the memory file."""
    category: str
    text: str
    replaces: str = ""
    """Id of the note this one would replace."""
    replaces_text: str = ""
    """What that note says, for the person who decides."""
    outside_text: bool = False
    """Whether the chat had read text from outside the project."""


@dataclass
class _Record:
    """The file of one project."""

    waiting: list[NoteSuggestion]
    kept: dict[str, str]
    """Id of a kept suggestion to the id of its note."""
    dismissed: list[str]
    """Digests of the notes the user does not want."""


def _digest(category: str, text: str) -> str:
    return hashlib.sha256(f"{category}\n{text}".encode()).hexdigest()


def _one_line(text: str) -> str:
    """*text* on one line, without characters that a person cannot see."""
    line = " ".join(str(text).split())
    return " ".join("".join(c for c in line if not is_invisible(c)).split())


def _checked(text: str, source: str) -> str:
    """The note as it is shown and saved.

    Raises:
        NoteSuggestionError: It is empty, too long, or holds a secret.
    """
    text, source = _one_line(text), _one_line(source)
    if not text:
        raise NoteSuggestionError("The note is empty.")
    if source:
        text = f"{text} (source: {source})"
    if len(text) > MAX_NOTE_CHARS:
        raise NoteSuggestionError(
            f"The note has {len(text)} characters; the limit is {MAX_NOTE_CHARS}. Shorten it."
        )
    secret = ("credential", "possible_secret")
    if any(item.kind in secret for item in find_private_details(text)):
        raise NoteSuggestionError(
            "The note holds what looks like a password, key or token. Say where it is kept instead."
        )
    return text


class NoteSuggestions:
    """The suggested notes of one project.

    The file is read on every call, so Studio, the terminal chat and the
    ``agent-forge memory`` commands see the same list.
    """

    def __init__(self, folder: str | Path) -> None:
        """Use the project that *folder* is in."""
        self.notes = RepoMemoryStore(folder)
        root = self.notes.repo_root
        digest = hashlib.sha256(str(root).encode()).hexdigest()[:12]
        self._path = (
            _config.USER_CONFIG_DIR / "suggested-notes" / f"{root.name or 'folder'}-{digest}.json"
        )

    def waiting(self) -> list[NoteSuggestion]:
        """The suggestions without an answer, oldest first."""
        return self._read().waiting

    def kept(self) -> dict[str, str]:
        """The ids of suggestions that were kept, each with the id of its note."""
        return self._read().kept

    def suggest(
        self, text: str, *, category: str = "general", source: str = "", replaces: str = ""
    ) -> NoteSuggestion:
        """Put a note in front of the user.

        Args:
            text: The note, in one or two sentences.
            category: Its label.
            source: Where the fact comes from, such as a file; shown in the note.
            replaces: Id of a note that is no longer right.

        Raises:
            NoteSuggestionError: The note is empty, too long, already known or
                dismissed, holds a secret, or too many suggestions wait.
        """
        category, text = normalize_note(category, _checked(text, source))
        saved = self.notes.load_entries()
        old = next((entry for entry in saved if entry.id == replaces.strip()), None)
        if replaces.strip() and old is None:
            raise NoteSuggestionError(f"No note has the id {replaces.strip()}.")
        if any((entry.category, entry.text) == (category, text) for entry in saved):
            raise NoteSuggestionError("The project's memory already has this note.")
        item = NoteSuggestion(
            id=f"sug-{secrets.token_hex(8)}",
            category=category,
            text=text,
            replaces=old.id if old else "",
            replaces_text=old.text if old else "",
            outside_text=outside_text_was_read(),
        )
        with self._changing() as record:
            if _digest(category, text) in record.dismissed:
                raise NoteSuggestionError("The user already dismissed this note. Leave it out.")
            for waiting in record.waiting:
                # The same note with a warning stands for one without, never the reverse.
                if waiting in (
                    replace(item, id=waiting.id),
                    replace(item, id=waiting.id, outside_text=True),
                ):
                    return waiting
            if len(record.waiting) >= MAX_WAITING:
                raise NoteSuggestionError(
                    f"{MAX_WAITING} suggested notes already wait for the user. Suggest no more."
                )
            record.waiting.append(item)
        return item

    def keep(self, suggestion_id: str) -> MemoryEntry:
        """Save a suggestion in the project's memory, exactly as it was shown.

        Raises:
            NoteSuggestionError: No such suggestion waits, or the note it replaces is
                no longer the one that was shown.
        """
        with self._changing() as record:
            item = self._take(record, suggestion_id)
            if item.replaces and not any(
                (entry.id, entry.text) == (item.replaces, item.replaces_text)
                for entry in self.notes.load_entries()
            ):
                raise NoteSuggestionError(
                    "The note it would replace has changed since. Dismiss it, or add the "
                    "note yourself."
                )
            # Saved first: when this fails, the suggestion still waits.
            entry, _ = self.notes.add(item.text, category=item.category)
            if (entry.category, entry.text) != (item.category, item.text):
                raise NoteSuggestionError("Another note has the same id. Add the note yourself.")
            if item.replaces and item.replaces != entry.id:
                self.notes.remove(item.replaces)
            record.kept[item.id] = entry.id
            return entry

    def dismiss(self, suggestion_id: str) -> NoteSuggestion:
        """Drop a suggestion, and refuse it when an agent suggests it again.

        Raises:
            NoteSuggestionError: No such suggestion waits.
        """
        with self._changing() as record:
            item = self._take(record, suggestion_id)
            record.dismissed.append(_digest(item.category, item.text))
            return item

    @staticmethod
    def _take(record: _Record, suggestion_id: str) -> NoteSuggestion:
        for index, item in enumerate(record.waiting):
            if item.id == suggestion_id.strip():
                return record.waiting.pop(index)
        raise NoteSuggestionError(f"No suggested note has the id {suggestion_id}.")

    @contextlib.contextmanager
    def _changing(self) -> Iterator[_Record]:
        """The record to change; written when the block ends without an error."""
        with _lock:
            record = self._read()
            yield record
            self._write(record)

    def _read(self) -> _Record:
        try:
            raw: Any = json.loads(self._path.read_text(encoding="utf-8"))
            return _Record(
                waiting=[NoteSuggestion(**item) for item in raw["waiting"]],
                kept={str(key): str(value) for key, value in raw["kept"].items()},
                dismissed=[str(item) for item in raw["dismissed"]],
            )
        except (OSError, ValueError, TypeError, KeyError, AttributeError):
            return _Record([], {}, [])

    def _write(self, record: _Record) -> None:
        folder = self._path.parent
        folder.mkdir(parents=True, exist_ok=True, mode=0o700)
        data = {
            "waiting": [asdict(item) for item in record.waiting],
            "kept": dict(list(record.kept.items())[-_MAX_ANSWERS:]),
            "dismissed": record.dismissed[-_MAX_ANSWERS:],
        }
        handle, name = tempfile.mkstemp(dir=folder)
        try:
            with os.fdopen(handle, "w", encoding="utf-8") as out:
                json.dump(data, out, indent=2)
            os.replace(name, self._path)
        except OSError:
            with contextlib.suppress(OSError):
                os.unlink(name)
            raise


__all__ = [
    "MAX_NOTE_CHARS",
    "MAX_WAITING",
    "NoteSuggestion",
    "NoteSuggestionError",
    "NoteSuggestions",
]
