"""Deterministic, file-backed persistent repository memory (``.agent-forge/memory.md``)."""

from __future__ import annotations

import hashlib
import re
from dataclasses import dataclass
from datetime import UTC, datetime
from pathlib import Path
from typing import TYPE_CHECKING

from agent_forge.agent.instructions import find_repo_boundary
from agent_forge.agent.run_limits import strip_note
from agent_forge.contained_files import UnsafePathError, read_file, remove_file, write_file

if TYPE_CHECKING:
    from collections.abc import Sequence

    from agent_forge.config import ContextSettings

DEFAULT_MEMORY_PATH = ".agent-forge/memory.md"

_CATEGORY_CLEAN_RE = re.compile(r"[^a-z0-9_-]+")
_STRUCTURED_LINE_RE = re.compile(
    r"^-\s+\[(mem-[0-9a-f]{8})\]\s+\(([^)]*)\)\s+\[category=([a-z0-9_-]+)\]\s+(.+)$"
)
_TRUNCATION_NOTE = "- [... older notes left out to fit ...]"
_HEADING = "## Repository Memory"
_INTRO = (
    "Notes kept for this project. Follow them unless the user says otherwise. A note can be "
    "out of date: when the code contradicts one, trust the code and tell the user."
)
#: The notes inside a system prompt: the heading, the introduction (chats
#: started before it existed have none) and the list.
_PROMPT_BLOCK_RE = re.compile(
    rf"\n\n{re.escape(_HEADING)} \([^\n]*\)(?:\n{re.escape(_INTRO)})?(?:\n- [^\n]*)+"
)


def _estimate_tokens(text: str) -> int:
    return (len(text) + 3) // 4 if text else 0


@dataclass(frozen=True)
class MemoryEntry:
    """Single deterministic learning persisted across runs for a repository."""

    id: str
    category: str
    text: str
    created_at: str = ""


@dataclass(frozen=True)
class RenderedMemory:
    """Rendered repository memory block bounded for prompt-prefix injection."""

    path: Path
    entries: tuple[MemoryEntry, ...]
    rendered: str
    total_tokens: int
    truncated: bool


def _normalize_category(raw: str) -> str:
    cleaned = _CATEGORY_CLEAN_RE.sub("-", raw.strip().lower()).strip("-_")
    return cleaned or "general"


def _normalize_text(raw: str) -> str:
    collapsed = " ".join(raw.strip().split())
    if not collapsed:
        msg = "Memory entry text cannot be empty."
        raise ValueError(msg)
    return collapsed


def _compute_entry_id(category: str, text: str) -> str:
    digest = hashlib.sha256(f"{category}:{text.lower()}".encode()).hexdigest()
    return f"mem-{digest[:8]}"


def normalize_note(category: str, text: str) -> tuple[str, str]:
    """The category and the text as they are saved.

    Raises:
        ValueError: *text* is empty.
    """
    return _normalize_category(category), _normalize_text(text)


def note_id(category: str, text: str) -> str:
    """The id a normalized note has in the memory file."""
    return _compute_entry_id(category, text)


def _resolve_memory_path(repo_path: Path, relative_path: str) -> Path:
    cleaned = relative_path.strip()
    if not cleaned:
        msg = "Memory path cannot be empty."
        raise ValueError(msg)
    if Path(cleaned).is_absolute():
        msg = f"Memory path must be repository-relative: '{relative_path}'"
        raise ValueError(msg)
    root = find_repo_boundary(repo_path).resolve()
    resolved = (root / cleaned).resolve()
    if not resolved.is_relative_to(root):
        msg = f"Memory path escapes repository root: '{relative_path}'"
        raise ValueError(msg)
    return resolved


def _parse_memory_line(raw_line: str) -> MemoryEntry | None:
    line = raw_line.strip()
    if not line:
        return None
    structured = _STRUCTURED_LINE_RE.fullmatch(line)
    if structured is not None:
        return MemoryEntry(
            id=structured.group(1),
            created_at=structured.group(2).strip(),
            category=_normalize_category(structured.group(3)),
            text=structured.group(4).strip(),
        )
    if line.startswith(("- ", "* ")):
        body = " ".join(line[2:].strip().split())
        if not body:
            return None
        return MemoryEntry(
            id=_compute_entry_id("general", body),
            category="general",
            text=body,
            created_at="",
        )
    return None


def _format_memory_markdown(entries: Sequence[MemoryEntry]) -> str:
    lines = ["# Repository Memory", ""]
    for entry in entries:
        date_str = entry.created_at or "undated"
        lines.append(f"- [{entry.id}] ({date_str}) [category={entry.category}] {entry.text}")
    return "\n".join(lines) + "\n"


def _format_prompt_bullet(entry: MemoryEntry) -> str:
    date_part = f" ({entry.created_at})" if entry.created_at else ""
    return f"- [{entry.id}]{date_part} [{entry.category}] {entry.text}"


class RepoMemoryStore:
    """Manage durable, human-editable Markdown repository memory."""

    def __init__(
        self,
        repo_path: str | Path,
        *,
        relative_path: str = DEFAULT_MEMORY_PATH,
    ) -> None:
        raw_root = Path(repo_path)
        self.repo_root = find_repo_boundary(raw_root).resolve()
        self.relative_path = relative_path.strip() or DEFAULT_MEMORY_PATH
        self.path = _resolve_memory_path(self.repo_root, self.relative_path)
        # Agents can change the repository: from here on, follow no link in it.
        self._file = self.path.relative_to(self.repo_root).as_posix()

    def raw_text(self) -> str:
        """The memory file's text; empty when it is missing or not a plain file."""
        try:
            return read_file(self.repo_root, self._file).decode("utf-8")
        except (FileNotFoundError, NotADirectoryError, UnsafePathError):
            return ""

    def load_entries(self) -> list[MemoryEntry]:
        """Load and deduplicate persisted entries from disk in file order."""
        entries: list[MemoryEntry] = []
        seen_ids: set[str] = set()
        for raw_line in self.raw_text().splitlines():
            parsed = _parse_memory_line(raw_line)
            if parsed is None or parsed.id in seen_ids:
                continue
            seen_ids.add(parsed.id)
            entries.append(parsed)
        return entries

    def _write_entries(self, entries: Sequence[MemoryEntry]) -> None:
        if not entries:
            remove_file(self.repo_root, self._file)
            return
        write_file(self.repo_root, self._file, _format_memory_markdown(entries).encode())

    def add(
        self,
        text: str,
        *,
        category: str = "general",
        created_at: str | None = None,
    ) -> tuple[MemoryEntry, bool]:
        """Persist *text* under *category* unless an identical entry already exists."""
        norm_cat = _normalize_category(category)
        norm_text = _normalize_text(text)
        entry_id = _compute_entry_id(norm_cat, norm_text)
        existing = self.load_entries()
        for item in existing:
            if item.id == entry_id:
                return item, False
        date_val = (created_at or datetime.now(UTC).strftime("%Y-%m-%d")).strip()
        entry = MemoryEntry(id=entry_id, category=norm_cat, text=norm_text, created_at=date_val)
        existing.append(entry)
        self._write_entries(existing)
        return entry, True

    def replace(self, entry_id: str, text: str, *, category: str = "general") -> MemoryEntry:
        """Save *text* and drop the entry *entry_id*, when it is still there."""
        entry, _ = self.add(text, category=category)
        if entry.id != entry_id:
            self.remove(entry_id)
        return entry

    def remove(self, entry_id: str) -> bool:
        """Delete an entry by exact ID or unambiguous ID prefix."""
        target = entry_id.strip().lower()
        if not target:
            return False
        entries = self.load_entries()
        exact = [item for item in entries if item.id == target]
        if exact:
            remaining = [item for item in entries if item.id != target]
            self._write_entries(remaining)
            return True
        matches = [item for item in entries if item.id.startswith(target)]
        if len(matches) != 1:
            return False
        matched_id = matches[0].id
        remaining = [item for item in entries if item.id != matched_id]
        self._write_entries(remaining)
        return True

    def clear(self) -> int:
        """Remove all persisted memory entries and return how many were cleared."""
        entries = self.load_entries()
        if not entries:
            return 0
        self._write_entries([])
        return len(entries)

    def search(self, query: str) -> list[MemoryEntry]:
        """Return entries whose category, text, or ID matches *query*."""
        terms = [tok for tok in query.strip().lower().split() if tok]
        entries = self.load_entries()
        if not terms:
            return entries
        return [
            item
            for item in entries
            if all(term in f"{item.id} {item.category} {item.text}".lower() for term in terms)
        ]

    def render_for_prompt(
        self,
        *,
        max_tokens: int = 800,
        max_entries: int = 30,
    ) -> RenderedMemory:
        """Render the newest entries that fit in *max_tokens*, oldest of them first."""
        entries = self.load_entries()
        if not entries or max_tokens <= 0 or max_entries <= 0:
            return RenderedMemory(self.path, (), "", 0, False)

        selected = entries[-max_entries:]
        truncated = len(entries) > max_entries
        try:
            rel_display = self.path.relative_to(self.repo_root).as_posix()
        except ValueError:
            rel_display = self.relative_path

        header = f"{_HEADING} ({rel_display})\n{_INTRO}"
        bullets: list[str] = []
        kept: list[MemoryEntry] = []
        # Newest first, so that what does not fit is the oldest.
        for item in reversed(selected):
            bullet = _format_prompt_bullet(item)
            if _estimate_tokens("\n".join([header, bullet, *bullets])) > max_tokens:
                truncated = True
                if not kept:
                    room = max(32, max_tokens * 4 - len(header) - 8)
                    bullets.append(bullet[:room].rstrip() + "...")
                    kept.append(item)
                break
            bullets.insert(0, bullet)
            kept.insert(0, item)

        if truncated:
            # Make room to say that notes are missing, unless one note is all that fits.
            noted = [_TRUNCATION_NOTE, *bullets]
            while len(kept) > 1 and _estimate_tokens("\n".join([header, *noted])) > max_tokens:
                del noted[1], kept[0]
            if _estimate_tokens("\n".join([header, *noted])) <= max_tokens:
                bullets = noted
        rendered = "\n".join([header, *bullets])
        return RenderedMemory(
            path=self.path,
            entries=tuple(kept),
            rendered=rendered,
            total_tokens=_estimate_tokens(rendered),
            truncated=truncated,
        )


def notes_for_prompt(folder: str | Path, settings: ContextSettings | None = None) -> str:
    """The notes of the project at *folder* as a system prompt section, or ``""``.

    Args:
        folder: The user's own folder, not a thread's or a session's copy of it: a
            copy made from a commit lacks notes that are not committed.
        settings: The ``[context]`` settings; the defaults when ``None``.
    """
    from agent_forge.config import ContextSettings

    settings = settings or ContextSettings()
    if not settings.enabled or not settings.memory_enabled:
        return ""
    try:
        store = RepoMemoryStore(folder, relative_path=settings.memory_path)
        return store.render_for_prompt(max_tokens=settings.max_memory_tokens).rendered
    except (ValueError, OSError):
        return ""


def with_current_notes(system_prompt: str, rendered: str) -> str:
    """Return *system_prompt* with its notes section replaced by *rendered*.

    A conversation keeps the system prompt it started with, so notes added or
    removed since then are put in here. Without a change the text stays the same
    and providers can keep it in their prompt cache.
    """
    section = f"\n\n{rendered}" if rendered else ""
    if _PROMPT_BLOCK_RE.search(system_prompt):
        return _PROMPT_BLOCK_RE.sub(lambda _: section, system_prompt, count=1)
    if not section:
        return system_prompt
    # Before the run's limits, which stay last.
    base = strip_note(system_prompt)
    return base + section + system_prompt[len(base) :]
