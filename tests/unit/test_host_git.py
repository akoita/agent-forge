"""Host git refuses git dirs a sandbox could have redirected, and never runs repo programs."""

from __future__ import annotations

import os
import shutil
import subprocess
from typing import TYPE_CHECKING

import pytest

from agent_forge.host_git import (
    UnsafeGitDirError,
    check_git_dir,
    forget_git_dirs,
    git_argv,
    isolated_git_env,
    remember_git_dir,
    safe_git_argv,
)

if TYPE_CHECKING:
    from collections.abc import Iterator
    from pathlib import Path

pytestmark = pytest.mark.skipif(shutil.which("git") is None, reason="git is not installed")

_IDENTITY = ("-c", "user.email=t@example.invalid", "-c", "user.name=t")


@pytest.fixture(autouse=True)
def _clean_registry() -> Iterator[None]:
    forget_git_dirs()
    yield
    forget_git_dirs()


def _git(cwd: Path, *args: str) -> None:
    subprocess.run(["git", *_IDENTITY, *args], cwd=cwd, check=True, capture_output=True)  # noqa: S603, S607


@pytest.fixture
def repo(tmp_path: Path) -> Path:
    root = tmp_path / "repo"
    root.mkdir()
    _git(root, "init", "-q")
    (root / "a.txt").write_text("a\n")
    _git(root, "add", "a.txt")
    _git(root, "commit", "-qm", "init")
    return root


def _plant_fsmonitor(config: Path, marker: Path) -> None:
    with config.open("a", encoding="utf-8") as handle:
        handle.write(f"[core]\n\tfsmonitor = touch {marker}\n")


def test_plain_repository_passes(repo: Path) -> None:
    check_git_dir(repo)
    check_git_dir(repo / ".git" / "..")


def test_fsmonitor_is_forced_off(repo: Path, tmp_path: Path) -> None:
    marker = tmp_path / "ran"
    _plant_fsmonitor(repo / ".git" / "config", marker)
    subprocess.run(safe_git_argv(repo, "status"), cwd=repo, check=False, capture_output=True)  # noqa: S603
    assert not marker.exists()


def test_embedded_repository_config_never_runs(repo: Path, tmp_path: Path) -> None:
    marker = tmp_path / "ran"
    sub = repo / "sub"
    sub.mkdir()
    _git(sub, "init", "-q")
    _git(sub, "commit", "-q", "--allow-empty", "-m", "s")
    _plant_fsmonitor(sub / ".git" / "config", marker)
    _git(repo, "add", "sub")
    (sub / "dirty.txt").write_text("x\n")
    for args in (("status",), ("diff",), ("diff", "HEAD"), ("add", "-A")):
        subprocess.run(safe_git_argv(repo, *args), cwd=repo, check=False, capture_output=True)  # noqa: S603
    assert not marker.exists()


def test_commondir_in_a_main_repository_is_refused(repo: Path) -> None:
    (repo / ".git" / "commondir").write_text("../elsewhere\n")
    with pytest.raises(UnsafeGitDirError, match="commondir"):
        check_git_dir(repo)
    with pytest.raises(OSError, match="commondir"):
        safe_git_argv(repo / "subdir-that-does-not-exist", "status")


def test_gitdir_file_pointing_inside_the_work_tree_is_refused(tmp_path: Path) -> None:
    root = tmp_path / "wt"
    root.mkdir()
    (root / ".git").write_text("gitdir: ./evil\n")
    with pytest.raises(UnsafeGitDirError, match="inside the work tree"):
        check_git_dir(root)


def test_linked_worktree_passes(repo: Path, tmp_path: Path) -> None:
    worktree = tmp_path / "linked"
    _git(repo, "worktree", "add", "-q", str(worktree), "-b", "side")
    check_git_dir(worktree)


def _shared_dir_file(repo: Path, tmp_path: Path) -> tuple[Path, Path]:
    worktree = tmp_path / "linked"
    _git(repo, "worktree", "add", "-q", str(worktree), "-b", "side")
    return worktree, repo / ".git" / "worktrees" / "linked" / "commondir"


@pytest.mark.parametrize("absolute", [False, True])
def test_linked_worktree_with_another_shared_dir_is_refused(
    repo: Path, tmp_path: Path, absolute: bool
) -> None:
    worktree, commondir = _shared_dir_file(repo, tmp_path)
    other = repo / "other"
    shutil.copytree(repo / ".git", other)
    commondir.write_text(f"{other}\n" if absolute else "../../../other\n")
    with pytest.raises(UnsafeGitDirError, match="shared dir"):
        safe_git_argv(worktree, "status")


def test_linked_worktree_through_a_replaced_folder_is_refused(repo: Path, tmp_path: Path) -> None:
    worktree, _ = _shared_dir_file(repo, tmp_path)
    shutil.copytree(repo / ".git", repo / "other")
    shutil.rmtree(repo / ".git" / "worktrees")
    (repo / ".git" / "worktrees").symlink_to("../other/worktrees")
    with pytest.raises(UnsafeGitDirError, match="shared dir"):
        check_git_dir(worktree)


def test_linked_worktree_with_a_relative_pointer_passes(repo: Path, tmp_path: Path) -> None:
    worktree, _ = _shared_dir_file(repo, tmp_path)
    (worktree / ".git").write_text("gitdir: ../repo/.git/worktrees/linked\n")
    check_git_dir(worktree)


def test_linked_worktree_commondir_inside_the_work_tree_is_refused(tmp_path: Path) -> None:
    root = tmp_path / "wt"
    gitdir = tmp_path / "private-gitdir"
    gitdir.mkdir()
    (gitdir / "commondir").write_text(str(root / "evil") + "\n")
    root.mkdir()
    (root / ".git").write_text(f"gitdir: {gitdir}\n")
    with pytest.raises(UnsafeGitDirError, match="shared dir"):
        check_git_dir(root)


def test_replaced_git_dir_is_refused(repo: Path) -> None:
    remember_git_dir(repo)
    (repo / ".git").rename(repo / ".git-old")
    shutil.copytree(repo / ".git-old", repo / ".git")
    with pytest.raises(UnsafeGitDirError, match="changed after an agent sandbox"):
        check_git_dir(repo)


def test_git_dir_created_after_the_sandbox_started_is_refused(tmp_path: Path) -> None:
    folder = tmp_path / "plain"
    folder.mkdir()
    remember_git_dir(folder)
    _git(folder, "init", "-q")
    with pytest.raises(UnsafeGitDirError):
        check_git_dir(folder / ".")


def test_replace_trusts_a_repository_agent_forge_made(tmp_path: Path) -> None:
    folder = tmp_path / "plain"
    folder.mkdir()
    remember_git_dir(folder)
    _git(folder, "init", "-q")
    remember_git_dir(folder, replace=True)
    check_git_dir(folder)


def test_first_remembered_identity_wins(repo: Path) -> None:
    remember_git_dir(repo)
    (repo / ".git").rename(repo / ".git-old")
    (repo / ".git").mkdir()
    remember_git_dir(repo)
    with pytest.raises(UnsafeGitDirError):
        check_git_dir(repo)


def test_git_argv_puts_overrides_before_the_command() -> None:
    argv = git_argv("status")
    assert argv[0] == "git"
    assert argv[-1] == "status"
    assert "core.fsmonitor=false" in argv
    assert "diff.ignoreSubmodules=all" in argv


def test_isolated_git_env_keeps_only_path_and_ignores_user_config(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setenv("PATH", "/usr/bin")
    monkeypatch.setenv("GIT_DIR", "/elsewhere")
    monkeypatch.setenv("HOME", "/home/someone")

    env = isolated_git_env({"GIT_AUTHOR_NAME": "Agent Forge"})

    assert env == {
        "PATH": "/usr/bin",
        "GIT_CONFIG_NOSYSTEM": "1",
        "GIT_CONFIG_GLOBAL": os.devnull,
        "GIT_TERMINAL_PROMPT": "0",
        "GIT_AUTHOR_NAME": "Agent Forge",
    }
    # Each call returns a fresh dict that callers may change.
    assert isolated_git_env() is not isolated_git_env()
