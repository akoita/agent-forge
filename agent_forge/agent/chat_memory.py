"""The terminal chat's ``/memory`` command and the notes an agent suggested."""

from __future__ import annotations

from typing import TYPE_CHECKING, Any

from agent_forge.agent.memory import RepoMemoryStore
from agent_forge.agent.note_suggestions import NoteSuggestionError, NoteSuggestions
from agent_forge.visible_text import visible_text

if TYPE_CHECKING:
    from agent_forge.agent.note_suggestions import NoteSuggestion

_USAGE = (
    "Usage: /memory [list | add <text> | remove <id> | clear | keep <id|all> | dismiss <id|all>]"
)


def suggestion_lines(items: list[NoteSuggestion], command: str = "/memory") -> list[str]:
    """Show suggested notes in full, and how to answer with *command*."""
    if not items:
        return []
    one = len(items) == 1
    lines = ["Suggested note, not saved yet:" if one else "Suggested notes, not saved yet:"]
    for item in items:
        lines.append(f"  * [{item.id}] [{item.category}] {visible_text(item.text)}")
        if item.replaces:
            lines.append(f"      replaces [{item.replaces}] {visible_text(item.replaces_text)}")
        if item.outside_text:
            lines.append(
                "      The chat had read text from outside the project. Check that this is "
                "what you want later chats to follow."
            )
    target = items[0].id if one else "<id>"
    lines.append(f"Save with {command} keep {target}, or drop with {command} dismiss {target}.")
    return lines


def _answer(
    suggestions: NoteSuggestions, verb: str, target: str, shown: set[str]
) -> tuple[str, dict[str, Any]]:
    # Another chat can suggest notes meanwhile: "all" is what this one showed.
    waiting = [item.id for item in suggestions.waiting() if item.id in shown]
    ids = waiting if target == "all" else [target]
    lines = []
    for item_id in ids:
        try:
            if verb == "keep":
                entry = suggestions.keep(item_id)
                lines.append(f"Saved [{entry.id}] {visible_text(entry.text)}")
            else:
                lines.append(f"Dismissed {suggestions.dismiss(item_id).id}.")
        except NoteSuggestionError as exc:
            lines.append(str(exc))
    return "\n".join(lines) or "No notes to answer here. /memory shows the ones that wait.", {}


def memory_command(repo_path: str, args: list[str], shown: set[str]) -> tuple[str, dict[str, Any]]:
    """Run ``/memory`` with *args*; returns the text to show and its data.

    *shown* holds the ids of the suggested notes this chat showed, and is updated.
    """
    store = RepoMemoryStore(repo_path)
    suggestions = NoteSuggestions(repo_path)
    sub = args[0].lower() if args else "list"
    if sub == "list":
        entries = store.load_entries()
        lines = [f"Repository memory ({store.relative_path}):"] if entries else []
        lines += [f"  * [{e.id}] [{e.category}] {visible_text(e.text)}" for e in entries]
        lines = lines or [f"No repository memory entries in {store.relative_path}."]
        waiting = suggestions.waiting()
        shown.update(item.id for item in waiting)
        lines += suggestion_lines(waiting)
        return "\n".join(lines), {
            "entries": [{"id": e.id, "category": e.category, "text": e.text} for e in entries]
        }
    if sub == "add":
        text = " ".join(args[1:]).strip()
        if not text:
            return "Usage: /memory add <learning>", {}
        entry, added = store.add(text)
        verb = "Saved" if added else "Already recorded"
        return f"{verb} [{entry.id}] [{entry.category}] {visible_text(entry.text)}", {
            "id": entry.id,
            "added": added,
        }
    if sub == "remove" and len(args) >= 2:
        removed = store.remove(args[1])
        text = f"Removed memory entry {args[1]}." if removed else f"Entry not found: {args[1]}"
        return text, {"removed": removed}
    if sub == "clear":
        count = store.clear()
        return f"Cleared {count} repository memory entries.", {"cleared": count}
    if sub in ("keep", "dismiss") and len(args) == 2:
        return _answer(suggestions, sub, args[1], shown)
    return _USAGE, {}
