"""Writes into .git, .vscode and .idea ask, and existing ones are mounted read-only."""

from __future__ import annotations

import os
from typing import TYPE_CHECKING, Any

import pytest

from agent_forge.agent.approvals import (
    PROTECTED_WRITE_CATEGORY,
    classify_destructive_tool_call,
    protected_workspace_dir,
)
from agent_forge.agent.permission_levels import decide_by_level
from agent_forge.tools.sandbox_permission import is_session_grantable

if TYPE_CHECKING:
    from pathlib import Path


@pytest.mark.parametrize(
    ("tool", "arguments"),
    [
        ("write_file", {"path": ".vscode/tasks.json", "content": "{}"}),
        ("write_file", {"path": "/workspace/.git/hooks/pre-commit", "content": ""}),
        ("edit_file", {"path": "./.idea/workspace.xml", "old_text": "a", "new_text": "b"}),
        ("write_file", {"path": "src/../.vscode/settings.json", "content": "{}"}),
        ("apply_patch", {"operations": [{"action": "add", "path": ".vscode/launch.json"}]}),
        ("run_shell", {"command": "mkdir -p .vscode && echo {} > .vscode/tasks.json"}),
        ("run_shell", {"command": "cp tasks.json .idea/"}),
        ("write_file", {"path": ".agent-forge/hooks.json", "content": "{}"}),
        ("write_file", {"path": ".VSCode/tasks.json", "content": "{}"}),
        ("edit_file", {"path": ".agents/plugins/x/plugin.json", "old_text": "", "new_text": ""}),
        ("run_shell", {"command": "mkdir -p .agent-forge/plugins/x"}),
    ],
)
def test_writes_into_protected_folders_ask(tool: str, arguments: dict[str, object]) -> None:
    request = classify_destructive_tool_call(tool, dict(arguments))
    assert request is not None
    assert request.category == PROTECTED_WRITE_CATEGORY


@pytest.mark.parametrize(
    ("tool", "arguments"),
    [
        ("write_file", {"path": "src/vscode_helper.py", "content": ""}),
        ("write_file", {"path": ".github/workflows/ci.yml", "content": ""}),
        ("run_shell", {"command": "cat .git/config"}),
        ("run_shell", {"command": "cat .agent-forge/memory.md"}),
        ("write_file", {"path": "docs/memory.md", "content": ""}),
        ("run_shell", {"command": "ls .agent-forge .agents/skills"}),
        ("run_shell", {"command": "python -m pytest -q"}),
    ],
)
def test_ordinary_work_does_not_ask(tool: str, arguments: dict[str, object]) -> None:
    assert classify_destructive_tool_call(tool, dict(arguments)) is None


@pytest.mark.parametrize("path", [".agent-forge/memory.md", "./src/../.agent-forge/memory.md"])
def test_changing_the_notes_later_chats_follow_asks(path: str) -> None:
    request = classify_destructive_tool_call("write_file", {"path": path, "content": "- x"})
    assert request is not None
    assert "later chat" in request.reason


def test_protected_dir_ignores_nested_folders() -> None:
    assert protected_workspace_dir("packages/app/.vscode/x") == ""
    assert protected_workspace_dir("/workspace/.idea") == ".idea"


def test_no_level_allows_it_by_rule_and_it_is_never_remembered() -> None:
    for level in ("review", "boundary", "auto"):
        assert decide_by_level(level, PROTECTED_WRITE_CATEGORY, None, reversible=True) is None
    assert not is_session_grantable(PROTECTED_WRITE_CATEGORY)


def test_git_metadata_exists_before_a_sandbox_mounts_it(tmp_path: Path) -> None:
    from agent_forge.sandbox.base import protected_workspace_paths

    git_dir = tmp_path / ".git"
    git_dir.mkdir()
    (git_dir / "config").write_text("[extensions]\n\tworktreeConfig = true\n")
    protected = {rel for _host, rel in protected_workspace_paths(str(tmp_path))}
    assert {".git/hooks", ".git/config", ".git/worktrees", ".git/config.worktree"} <= protected


def test_a_folder_without_git_is_left_as_it_is(tmp_path: Path) -> None:
    from agent_forge.sandbox.base import protected_workspace_paths

    assert protected_workspace_paths(str(tmp_path)) == []
    assert list(tmp_path.iterdir()) == []


def test_git_metadata_is_never_made_behind_a_link(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    from agent_forge.sandbox.base import protected_workspace_paths

    project, outside = tmp_path / "project", tmp_path / "outside"
    git_dir = project / ".git"
    git_dir.mkdir(parents=True)
    (git_dir / "config").write_text("[extensions]\n\tworktreeConfig = true\n", encoding="utf-8")
    outside.mkdir()
    (outside / "config").write_text("[extensions]\n\tworktreeConfig = true\n", encoding="utf-8")
    make = os.mkdir

    def _swap_then_make(*args: Any, **kwargs: Any) -> None:
        if not git_dir.is_symlink():
            git_dir.rename(project / "before")
            git_dir.symlink_to(outside)
        make(*args, **kwargs)

    monkeypatch.setattr(os, "mkdir", _swap_then_make)
    protected_workspace_paths(str(project))

    assert git_dir.is_symlink()
    assert [path.name for path in outside.iterdir()] == ["config"]


@pytest.mark.parametrize("mode", [0o300, 0o500, 0o100])
def test_git_metadata_is_made_when_the_folder_lacks_rights(tmp_path: Path, mode: int) -> None:
    from agent_forge.sandbox.base import protected_workspace_paths

    git_dir = tmp_path / ".git"
    git_dir.mkdir()
    (git_dir / "config").write_text("[extensions]\n\tworktreeConfig = true\n", encoding="utf-8")
    git_dir.chmod(mode)
    try:
        protected = {rel for _, rel in protected_workspace_paths(str(tmp_path))}
        assert git_dir.stat().st_mode & 0o777 == mode
    finally:
        git_dir.chmod(0o700)

    assert {".git/hooks", ".git/worktrees", ".git/modules", ".git/config.worktree"} <= protected


@pytest.mark.parametrize("kind", ["link", "folder"])
def test_the_worktree_settings_are_covered_when_git_config_cannot_be_read(
    tmp_path: Path, kind: str
) -> None:
    from agent_forge.sandbox.base import protected_workspace_paths

    git_dir = tmp_path / ".git"
    git_dir.mkdir()
    if kind == "link":
        (tmp_path / "mine").write_text("[extensions]\n\tworktreeConfig = true\n", encoding="utf-8")
        (git_dir / "config").symlink_to(tmp_path / "mine")
    else:
        (git_dir / "config").mkdir()

    assert ".git/config.worktree" in {rel for _, rel in protected_workspace_paths(str(tmp_path))}
    assert (git_dir / "config.worktree").read_bytes() == b""


def test_links_in_the_git_folder_are_left_alone(tmp_path: Path) -> None:
    from agent_forge.sandbox.base import protected_workspace_paths

    git_dir = tmp_path / ".git"
    git_dir.mkdir()
    (git_dir / "config").write_text("[core]\n", encoding="utf-8")
    (git_dir / "hooks").symlink_to(tmp_path / "missing")

    protected = {rel for _, rel in protected_workspace_paths(str(tmp_path))}

    assert ".git/hooks" not in protected
    assert {".git/worktrees", ".git/modules"} <= protected
    assert not (tmp_path / "missing").exists()
    assert not (git_dir / "config.worktree").exists()


def test_the_folders_of_protected_paths_are_kept_in_place(tmp_path: Path) -> None:
    from agent_forge.sandbox.base import pinned_parents, protected_workspace_paths

    for name in (".git", ".vscode", ".agents/plugins", ".agent-forge"):
        (tmp_path / name).mkdir(parents=True)

    protected = protected_workspace_paths(str(tmp_path))
    # .git has its own mount, .vscode is read-only itself, .agent-forge holds nothing.
    assert pinned_parents(str(tmp_path), protected) == [(str(tmp_path / ".agents"), ".agents")]


def test_a_linked_parent_folder_is_not_mounted(tmp_path: Path) -> None:
    from agent_forge.sandbox.base import pinned_parents, protected_workspace_paths

    project = tmp_path / "project"
    (tmp_path / "shared" / "plugins").mkdir(parents=True)
    project.mkdir()
    (project / ".agents").symlink_to(tmp_path / "shared")

    assert pinned_parents(str(project), protected_workspace_paths(str(project))) == []
