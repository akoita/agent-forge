"""Protected paths that are links, or that cannot be looked at."""

from __future__ import annotations

from typing import TYPE_CHECKING

import pytest

from agent_forge.llm.errors import SandboxStartupError
from agent_forge.protected_files import ProjectWatch
from agent_forge.sandbox import base, protected_links
from agent_forge.sandbox.base import (
    pinned_parents,
    protected_workspace_path,
    protected_workspace_paths,
)
from agent_forge.sandbox.protected_links import follow, linked_places

if TYPE_CHECKING:
    from pathlib import Path


@pytest.fixture
def project(tmp_path: Path) -> Path:
    root = tmp_path / "project"
    (root / "tools" / "editor").mkdir(parents=True)
    (root / "tools" / "editor" / "tasks.json").write_text("{}")
    return root


def _mounted(project: Path) -> list[str]:
    return [rel for _, rel in protected_workspace_paths(str(project))]


def test_the_target_of_a_link_is_mounted_and_its_folder_pinned(project: Path) -> None:
    (project / ".vscode").symlink_to("tools/editor")
    protected = protected_workspace_paths(str(project))
    assert protected == [(str(project / "tools" / "editor"), "tools/editor")]
    assert pinned_parents(str(project), protected) == [(str(project / "tools"), "tools")]


def test_a_linked_parent_folder_inside_the_project_is_followed(project: Path) -> None:
    (project / "shared" / "plugins").mkdir(parents=True)
    (project / ".agents").symlink_to("shared")
    assert _mounted(project) == ["shared/plugins"]


def test_linked_git_hooks_are_followed(project: Path) -> None:
    (project / ".git").mkdir()
    (project / "githooks").mkdir()
    (project / ".git" / "hooks").symlink_to("../githooks")
    mounted = _mounted(project)
    assert "githooks" in mounted
    assert ".git/hooks" not in mounted


def test_two_links_to_one_folder_give_one_mount(project: Path) -> None:
    (project / ".vscode").symlink_to("tools/editor")
    (project / ".idea").symlink_to(project / "tools" / "editor")
    assert _mounted(project) == ["tools/editor"]


@pytest.mark.parametrize("target", [".", "../outside", "missing", ".vscode"])
def test_a_link_to_the_project_outside_nowhere_or_itself_is_not_mounted(
    target: str, project: Path
) -> None:
    (project.parent / "outside").mkdir()
    (project / ".vscode").symlink_to(target)
    assert _mounted(project) == []


def test_links_on_the_way_and_a_missing_end_are_compared(project: Path) -> None:
    (project / "middle").symlink_to("tools/not-yet")
    (project / ".vscode").symlink_to("middle")
    assert linked_places(project, [".vscode"]) == ["middle", "tools/not-yet"]
    assert follow(project, ".vscode").exists is False


def test_a_file_made_where_a_link_leads_is_noticed(project: Path) -> None:
    (project / ".vscode").symlink_to("tools/not-yet")
    watch = ProjectWatch(project)
    watch.begin((), hold=True)
    (project / "tools" / "not-yet").mkdir()
    (project / "tools" / "not-yet" / "tasks.json").write_text("{}")
    found = watch.check(hold=True)
    assert found.held is not None
    assert not (project / "tools" / "not-yet" / "tasks.json").exists()


def test_a_path_that_cannot_be_looked_at_stops_the_start(
    project: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    def closed(_path: str) -> None:
        raise PermissionError(13, "Permission denied")

    monkeypatch.setattr(protected_links.os, "lstat", closed)
    with pytest.raises(SandboxStartupError, match=r"cannot look at \.git/hooks"):
        protected_workspace_paths(str(project))


def test_huge_git_settings_count_as_reading_the_other_file(
    project: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    (project / ".git").mkdir()
    (project / ".git" / "config").write_text("# a comment\n" * 10)
    monkeypatch.setattr(base, "_MAX_GIT_SETTINGS_BYTES", 20)
    protected_workspace_paths(str(project))
    assert (project / ".git" / "config.worktree").exists()


@pytest.mark.parametrize(
    ("name", "entry"),
    [
        ("VSCODE~1/tasks.json", ".vscode"),
        ("IDEA~2", ".idea"),
        ("AGENT-~1/HOOKS~1.JSO", ".agent-forge/hooks.json"),
        ("agent-~1/plugins/x", ".agent-forge/plugins"),
        ("AGENTS~1/plugins", ".agents/plugins"),
        ("VS1A2B~1/x", ".vscode"),
        ("GIT~1/hooks/pre-commit", ".git/hooks"),
        (".vscode. /x", ".vscode"),
        ("vscode~x/tasks.json", ""),
        ("src/VSCODE~1/x", ""),
        ("plugins~1", ""),
        (".agent-forge", ""),
    ],
)
def test_short_names_of_protected_paths_are_known(name: str, entry: str) -> None:
    assert protected_workspace_path(name) == entry
