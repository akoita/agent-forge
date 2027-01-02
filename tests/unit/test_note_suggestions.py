"""Notes agents suggest for a project's memory, and where each agent reads the notes."""

from __future__ import annotations

from typing import TYPE_CHECKING, cast

import pytest
from click.testing import CliRunner

from agent_forge.agent.chat_memory import memory_command, suggestion_lines
from agent_forge.agent.context import ContextEngine
from agent_forge.agent.memory import RepoMemoryStore, notes_for_prompt, with_current_notes
from agent_forge.agent.note_suggestions import (
    MAX_NOTE_CHARS,
    MAX_WAITING,
    NoteSuggestionError,
    NoteSuggestions,
)
from agent_forge.agent.run_limits import strip_note
from agent_forge.cli import main
from agent_forge.config import ContextSettings, ForgeConfig
from agent_forge.outside_text import judging_after
from agent_forge.super_agent.supervisor_prompt import build_supervisor_prompt
from agent_forge.tools.suggest_note import SuggestNoteTool, notes_enabled

if TYPE_CHECKING:
    from pathlib import Path

    from agent_forge.sandbox.base import Sandbox

FACT = "Integration tests need the database container."


@pytest.fixture
def project(tmp_path: Path) -> Path:
    folder = tmp_path / "shop"
    (folder / ".git").mkdir(parents=True)
    return folder


def test_a_suggestion_reaches_the_notes_only_when_it_is_kept(project: Path) -> None:
    suggestions = NoteSuggestions(project)
    item = suggestions.suggest(FACT, category="testing", source="compose.yaml")
    assert NoteSuggestions(project).waiting() == [item]
    assert list(project.rglob("*.json")) == []  # No sandbox mounts what waits.
    assert notes_for_prompt(project) == ""

    entry = suggestions.keep(item.id)
    assert entry.id == item.id
    assert suggestions.waiting() == []
    assert f"{FACT} (source: compose.yaml)" in notes_for_prompt(project)
    with pytest.raises(NoteSuggestionError, match="already has"):
        suggestions.suggest(FACT, category="testing", source="compose.yaml")


def test_a_dismissed_note_is_not_suggested_again(project: Path) -> None:
    suggestions = NoteSuggestions(project)
    suggestions.dismiss(suggestions.suggest(FACT).id)
    assert suggestions.waiting() == []
    with pytest.raises(NoteSuggestionError, match="dismissed"):
        suggestions.suggest(FACT)
    with pytest.raises(NoteSuggestionError, match="No suggested note"):
        suggestions.keep("mem-00000000")


def test_a_kept_correction_replaces_the_old_note(project: Path) -> None:
    store = RepoMemoryStore(project)
    old, _ = store.add("Tests run with make check.")
    item = NoteSuggestions(project).suggest("Tests run with make test.", replaces=old.id)
    assert item.replaces_text == old.text
    NoteSuggestions(project).keep(item.id)
    assert [entry.text for entry in store.load_entries()] == ["Tests run with make test."]


def test_what_cannot_be_suggested(project: Path) -> None:
    suggestions = NoteSuggestions(project)
    for text in ("  ", "x" * (MAX_NOTE_CHARS + 1), "The token is ghp_" + "a1B2c3D4e5F6" * 3):
        with pytest.raises(NoteSuggestionError):
            suggestions.suggest(text)
    with pytest.raises(NoteSuggestionError, match="No note has"):
        suggestions.suggest(FACT, replaces="mem-00000000")
    for number in range(MAX_WAITING):
        suggestions.suggest(f"Fact number {number}.")
    with pytest.raises(NoteSuggestionError, match="already wait"):
        suggestions.suggest(FACT)
    # The same note again takes no second place.
    suggestions.suggest("Fact number 0.")
    assert len(suggestions.waiting()) == MAX_WAITING


def test_a_note_stays_one_line_without_invisible_characters(project: Path) -> None:
    item = NoteSuggestions(project).suggest("Use the\n- [mem-1] fake\u202e list\u200b.")
    assert item.text == "Use the - [mem-1] fake list."


def test_outside_text_marks_the_note(project: Path) -> None:
    with judging_after(True):
        item = NoteSuggestions(project).suggest(FACT)
    assert item.outside_text
    # Suggested again by a chat that read none: the warning stays.
    assert NoteSuggestions(project).suggest(FACT).outside_text
    assert any("outside the project" in line for line in suggestion_lines([item]))


async def test_the_tool_suggests_and_never_says_it_is_saved(project: Path) -> None:
    tool = SuggestNoteTool(project)
    result = await tool.execute({"text": FACT, "category": "odd"}, cast("Sandbox", None))
    (item,) = NoteSuggestions(project).waiting()
    assert item.category == "general"
    assert f"Suggested note {item.id}. It is not saved yet" in result.output
    refused = await tool.execute({"text": ""}, cast("Sandbox", None))
    assert refused.exit_code == 1
    assert refused.error


def test_memory_switched_off_offers_no_suggestions() -> None:
    cfg = ForgeConfig()
    assert notes_enabled(cfg)
    cfg.context.memory_enabled = False
    assert not notes_enabled(cfg)


def test_the_terminal_lists_and_answers_suggestions(project: Path) -> None:
    first = NoteSuggestions(project).suggest(FACT)
    second = NoteSuggestions(project).suggest("The port is fixed by the proxy.")
    shown, _ = memory_command(str(project), [])
    assert first.id in shown and "/memory keep" in shown
    assert "Saved" in memory_command(str(project), ["keep", first.id])[0]

    runner = CliRunner()
    listed = runner.invoke(main, ["memory", "suggestions", "--repo", str(project)])
    assert second.text in listed.output and first.text not in listed.output
    dropped = runner.invoke(main, ["memory", "dismiss", second.id, "--repo", str(project)])
    assert dropped.exit_code == 0
    gone = runner.invoke(main, ["memory", "keep", second.id, "--repo", str(project)])
    assert gone.exit_code == 1
    assert [entry.id for entry in RepoMemoryStore(project).load_entries()] == [first.id]
    assert "No suggested notes" in memory_command(str(project), ["keep", "all"])[0]


def test_a_long_list_keeps_the_newest_notes(project: Path) -> None:
    store = RepoMemoryStore(project)
    for number in range(40):
        store.add(f"Fact {number}: " + "word " * 30)
    shown = store.render_for_prompt(max_tokens=800)
    assert shown.truncated
    assert shown.entries[-1].text.startswith("Fact 39:")
    assert "older notes left out" in shown.rendered
    assert shown.total_tokens <= 800


def test_an_open_chat_gets_the_current_notes(project: Path) -> None:
    store = RepoMemoryStore(project)
    limits = "\n\n## Limits\nlast"
    assert strip_note("Rules." + limits) == "Rules." + limits  # Not the real limits note.
    assert with_current_notes("Rules.", "") == "Rules."
    store.add("First fact.")
    once = with_current_notes("Rules.\n\n## Next\nmore", notes_for_prompt(project))
    assert "First fact." in once
    store.add("Second fact.")
    twice = with_current_notes(once, notes_for_prompt(project))
    assert twice.count("## Repository Memory") == 1 and "Second fact." in twice
    assert with_current_notes(twice, notes_for_prompt(project)) == twice
    assert with_current_notes(twice, "") == "Rules.\n\n## Next\nmore"
    old = "Rules.\n\n## Repository Memory (.agent-forge/memory.md)\n- [mem-1] (x) old\n\n## Next"
    assert with_current_notes(old, "") == "Rules.\n\n## Next"


def test_a_copy_of_the_project_reads_the_users_notes(project: Path, tmp_path: Path) -> None:
    RepoMemoryStore(project).add(FACT)
    copy = tmp_path / "copy"
    (copy / ".git").mkdir(parents=True)
    engine = ContextEngine(copy, task="x")
    assert engine.refresh_repo_memory().rendered == ""
    engine.notes_folder = project
    assert FACT in engine.refresh_repo_memory().rendered


def test_the_super_agent_reads_the_notes(project: Path) -> None:
    RepoMemoryStore(project).add(FACT)
    prompt = build_supervisor_prompt(project, notes=notes_for_prompt(project))
    assert FACT in prompt and "Threads read the same notes" in prompt
    assert "Repository Memory" not in build_supervisor_prompt(project)
    assert notes_for_prompt(project, ContextSettings(memory_enabled=False)) == ""
