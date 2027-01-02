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
import tempfile
import threading
import unicodedata
from dataclasses import asdict, dataclass, replace
from typing import TYPE_CHECKING, Any

from agent_forge import config as _config
from agent_forge.agent.memory import RepoMemoryStore, normalize_note, note_id
from agent_forge.agent.private_details import find_private_details
from agent_forge.outside_text import outside_text_was_read

if TYPE_CHECKING:
    from collections.abc import Iterator
    from pathlib import Path

    from agent_forge.agent.memory import MemoryEntry

#: The longest note an agent may suggest. Every chat reads each note.
MAX_NOTE_CHARS = 400
#: How many suggestions may wait in one project.
MAX_WAITING = 20
#: How many dismissed notes are remembered, so that they are not suggested again.
_MAX_DISMISSED = 200

_lock = threading.Lock()


class NoteSuggestionError(ValueError):
    """A note could not be suggested or found; the message says why."""


@dataclass(frozen=True)
class NoteSuggestion:
    """One note waiting for the user's answer."""

    id: str
    """The id the note gets in the memory file when it is kept."""
    category: str
    text: str
    replaces: str = ""
    """Id of the note this one would replace."""
    replaces_text: str = ""
    """What that note says, for the person who decides."""
    outside_text: bool = False
    """Whether the chat had read text from outside the project."""


def _one_line(text: str) -> str:
    """*text* on one line, without characters that a person cannot see."""
    line = " ".join(str(text).split())
    return "".join(c for c in line if unicodedata.category(c) not in ("Cc", "Cf", "Cs"))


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
        saved = {entry.id for entry in self.notes.load_entries()}
        return [item for item in self._read()[0] if item.id not in saved]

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
                "The note holds what looks like a password, key or token. Say where it is "
                "kept instead."
            )
        category, text = normalize_note(category, text)
        saved = {entry.id: entry for entry in self.notes.load_entries()}
        old = saved.get(replaces.strip())
        if replaces.strip() and old is None:
            raise NoteSuggestionError(f"No note has the id {replaces.strip()}.")
        item = NoteSuggestion(
            id=note_id(category, text),
            category=category,
            text=text,
            replaces=old.id if old else "",
            replaces_text=old.text if old else "",
            outside_text=outside_text_was_read(),
        )
        if item.id in saved:
            raise NoteSuggestionError("The project's memory already has this note.")
        with self._changing() as (waiting, dismissed):
            if item.id in dismissed:
                raise NoteSuggestionError("The user already dismissed this note. Leave it out.")
            same = next((i for i, kept in enumerate(waiting) if kept.id == item.id), None)
            if same is not None:
                # A chat that read outside text marks the note, whoever suggested it first.
                item = replace(item, outside_text=item.outside_text or waiting[same].outside_text)
                waiting[same] = item
            elif len(waiting) >= MAX_WAITING:
                raise NoteSuggestionError(
                    f"{MAX_WAITING} suggested notes already wait for the user. Suggest no more."
                )
            else:
                waiting.append(item)
        return item

    def keep(self, suggestion_id: str) -> MemoryEntry:
        """Save a suggestion in the project's memory.

        Raises:
            NoteSuggestionError: No such suggestion waits.
        """
        with self._changing() as (waiting, _dismissed):
            item = self._take(waiting, suggestion_id)
            # Saved first: when this fails, the suggestion still waits.
            return self.notes.replace(item.replaces, item.text, category=item.category)

    def dismiss(self, suggestion_id: str) -> NoteSuggestion:
        """Drop a suggestion, and refuse it when an agent suggests it again.

        Raises:
            NoteSuggestionError: No such suggestion waits.
        """
        with self._changing() as (waiting, dismissed):
            item = self._take(waiting, suggestion_id)
            dismissed.append(item.id)
            return item

    @staticmethod
    def _take(waiting: list[NoteSuggestion], suggestion_id: str) -> NoteSuggestion:
        for index, item in enumerate(waiting):
            if item.id == suggestion_id.strip():
                return waiting.pop(index)
        raise NoteSuggestionError(f"No suggested note has the id {suggestion_id}.")

    @contextlib.contextmanager
    def _changing(self) -> Iterator[tuple[list[NoteSuggestion], list[str]]]:
        """The lists to change; written when the block ends without an error."""
        with _lock:
            waiting, dismissed = self._read()
            yield waiting, dismissed
            self._write(waiting, dismissed[-_MAX_DISMISSED:])

    def _read(self) -> tuple[list[NoteSuggestion], list[str]]:
        try:
            raw: Any = json.loads(self._path.read_text(encoding="utf-8"))
            waiting = [NoteSuggestion(**item) for item in raw["waiting"]]
            return waiting, [str(item) for item in raw["dismissed"]]
        except (OSError, ValueError, TypeError, KeyError):
            return [], []

    def _write(self, waiting: list[NoteSuggestion], dismissed: list[str]) -> None:
        folder = self._path.parent
        folder.mkdir(parents=True, exist_ok=True, mode=0o700)
        data = {"waiting": [asdict(item) for item in waiting], "dismissed": dismissed}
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
