"""Prompt history of the interactive chat."""

from __future__ import annotations

from contextlib import suppress
from typing import TYPE_CHECKING

if TYPE_CHECKING:
    from pathlib import Path


class PromptHistory:
    """Manage persistent line-based REPL prompt history with optional readline integration."""

    def __init__(
        self,
        history_path: Path | None,
        *,
        use_readline: bool,
        max_entries: int = 1000,
    ) -> None:
        self._path = history_path
        self._use_readline = use_readline
        self._max_entries = max_entries
        self._entries: list[str] = []

    def load(self) -> None:
        """Read the saved prompts, and offer them to readline."""
        if self._path is not None and self._path.is_file():
            with suppress(OSError):
                raw_lines = self._path.read_text(encoding="utf-8").splitlines()
                self._entries = [line for line in raw_lines if line.strip()][-self._max_entries :]
        if self._use_readline:
            try:
                import readline

                readline.set_history_length(self._max_entries)
                for item in self._entries:
                    readline.add_history(item)
            except Exception:  # noqa: BLE001
                self._use_readline = False

    def record(self, entry: str) -> None:
        """Remember one prompt."""
        cleaned = entry.strip()
        if not cleaned:
            return
        single_line = " ".join(cleaned.splitlines())
        if not self._entries or self._entries[-1] != single_line:
            self._entries.append(single_line)
            if len(self._entries) > self._max_entries:
                self._entries = self._entries[-self._max_entries :]
        if self._use_readline:
            with suppress(Exception):
                import readline

                readline.add_history(single_line)

    def save(self) -> None:
        """Write the prompts back to the history file."""
        if self._path is None:
            return
        with suppress(OSError):
            self._path.parent.mkdir(parents=True, exist_ok=True)
            content = "\n".join(self._entries) + ("\n" if self._entries else "")
            self._path.write_text(content, encoding="utf-8")
