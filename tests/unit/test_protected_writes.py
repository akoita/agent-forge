"""Writes into .git, .vscode and .idea ask, and the turn reports what changed there."""

from __future__ import annotations

from typing import TYPE_CHECKING

import pytest

from agent_forge.agent.approvals import (
    PROTECTED_WRITE_CATEGORY,
    classify_destructive_tool_call,
    protected_workspace_dir,
)
from agent_forge.agent.permission_levels import decide_by_level
from agent_forge.sandbox.base import changed_protected_paths, snapshot_protected_paths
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
        ("write_file", {"path": ".agent-forge/memory.md", "content": ""}),
        ("run_shell", {"command": "ls .agent-forge .agents/skills"}),
        ("run_shell", {"command": "python -m pytest -q"}),
    ],
)
def test_ordinary_work_does_not_ask(tool: str, arguments: dict[str, object]) -> None:
    assert classify_destructive_tool_call(tool, dict(arguments)) is None


def test_protected_dir_ignores_nested_folders() -> None:
    assert protected_workspace_dir("packages/app/.vscode/x") == ""
    assert protected_workspace_dir("/workspace/.idea") == ".idea"


def test_no_level_allows_it_by_rule_and_it_is_never_remembered() -> None:
    for level in ("review", "boundary", "auto"):
        assert decide_by_level(level, PROTECTED_WRITE_CATEGORY, None, reversible=True) is None
    assert not is_session_grantable(PROTECTED_WRITE_CATEGORY)


def test_snapshot_reports_created_and_changed_files(tmp_path: Path) -> None:
    (tmp_path / ".git" / "hooks").mkdir(parents=True)
    (tmp_path / ".git" / "config").write_text("[core]\n")
    before = snapshot_protected_paths(str(tmp_path))

    (tmp_path / ".vscode").mkdir()
    (tmp_path / ".vscode" / "tasks.json").write_text("{}")
    (tmp_path / ".git" / "config").write_text("[core]\n\thooksPath = .githooks\n")
    (tmp_path / "app.py").write_text("print(1)\n")

    after = snapshot_protected_paths(str(tmp_path))
    assert changed_protected_paths(before, after) == [".git/config", ".vscode/tasks.json"]
    assert snapshot_protected_paths(None) == {}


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
