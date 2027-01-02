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
from agent_forge.visible_text import visible_text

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
    assert suggestions.kept() == {item.id: entry.id}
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
        suggestions.keep("sug-00000000")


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


def test_a_waiting_note_never_changes(project: Path) -> None:
    store = RepoMemoryStore(project)
    first, _ = store.add("Use port 80.")
    second, _ = store.add("Use port 81.")
    suggestions = NoteSuggestions(project)
    plain = suggestions.suggest(FACT)
    assert suggestions.suggest(FACT) == plain
    other = suggestions.suggest(FACT, replaces=first.id)
    another = suggestions.suggest(FACT, replaces=second.id)
    with judging_after(True):
        warned = suggestions.suggest(FACT)
    assert suggestions.waiting() == [plain, other, another, warned]
    assert len({item.id for item in suggestions.waiting()}) == 4
    suggestions.keep(other.id)
    assert [entry.text for entry in store.load_entries()] == ["Use port 81.", FACT]


def test_keep_refuses_when_the_replaced_note_changed(project: Path) -> None:
    store = RepoMemoryStore(project)
    old, _ = store.add("Use port 80.")
    suggestions = NoteSuggestions(project)
    item = suggestions.suggest("Use port 82.", replaces=old.id)
    store.path.write_text(store.path.read_text().replace("port 80", "port 90"))
    with pytest.raises(NoteSuggestionError, match="changed since"):
        suggestions.keep(item.id)
    assert suggestions.waiting() == [item]
    assert [entry.text for entry in store.load_entries()] == ["Use port 90."]


def test_two_notes_with_one_note_id_are_not_mixed_up(
    project: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr("agent_forge.agent.memory._compute_entry_id", lambda *_: "mem-00000001")
    suggestions = NoteSuggestions(project)
    first, second = suggestions.suggest("First."), suggestions.suggest("Second.")
    suggestions.keep(first.id)
    with pytest.raises(NoteSuggestionError, match="same id"):
        suggestions.keep(second.id)
    assert [entry.text for entry in RepoMemoryStore(project).load_entries()] == ["First."]
    assert suggestions.waiting() == [second]


@pytest.mark.parametrize(
    "code",
    [
        0xAD,
        0x34F,
        0x115F,
        0x1160,
        0x17B4,
        0x17B5,
        0x180B,
        0x180F,
        0x200B,
        0x202E,
        0x2060,
        0x3164,
        0xFE00,
        0xFE0F,
        0xFEFF,
        0xFFA0,
        0xFFF0,
        0x1D173,
        0xE0001,
        0xE0100,
        0xE01EF,
    ],
)
def test_what_a_screen_leaves_out_is_removed_and_shown(project: Path, code: int) -> None:
    hidden = chr(code)
    item = NoteSuggestions(project).suggest(f"Use{hidden} make.", source=f"a{hidden}.md")
    assert item.text == "Use make. (source: a.md)"
    assert visible_text(f"a{hidden}b") == f"a\\u{code:04x}b"


def test_outside_text_marks_the_note(project: Path) -> None:
    with judging_after(True):
        item = NoteSuggestions(project).suggest(FACT)
    assert item.outside_text
    # Suggested again by a chat that read none: the one with the warning stands.
    assert NoteSuggestions(project).suggest(FACT) == item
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
    shown_ids: set[str] = set()
    second = NoteSuggestions(project).suggest("The port is fixed by the proxy.")
    shown, _ = memory_command(str(project), [], shown_ids)
    late = NoteSuggestions(project).suggest("Suggested by another chat.")
    assert first.id in shown and "/memory keep" in shown
    assert "Saved" in memory_command(str(project), ["keep", first.id], shown_ids)[0]

    runner = CliRunner()
    listed = runner.invoke(main, ["memory", "suggestions", "--repo", str(project)])
    assert second.text in listed.output and first.text not in listed.output
    dropped = runner.invoke(main, ["memory", "dismiss", second.id, "--repo", str(project)])
    assert dropped.exit_code == 0
    gone = runner.invoke(main, ["memory", "keep", second.id, "--repo", str(project)])
    assert gone.exit_code == 1
    assert [entry.text for entry in RepoMemoryStore(project).load_entries()] == [first.text]
    # "all" covers only what this chat showed.
    assert "No notes to answer" in memory_command(str(project), ["keep", "all"], shown_ids)[0]
    assert NoteSuggestions(project).waiting() == [late]
    memory_command(str(project), [], shown_ids)
    assert "Saved" in memory_command(str(project), ["keep", "all"], shown_ids)[0]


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


def test_the_memory_command_shows_brackets_as_they_are(project: Path) -> None:
    store = RepoMemoryStore(project)
    entry, _ = store.add("Use [bold]make[/bold] and [link=x]this[/link].", category="testing")
    shown = CliRunner().invoke(main, ["memory", "list", "--repo", str(project)]).output
    assert f"[{entry.id}]" in shown and "[testing] " + entry.text in shown
