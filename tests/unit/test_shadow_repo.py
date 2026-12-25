"""Private git copies for folders that are not git repositories."""

from __future__ import annotations

import subprocess
from concurrent.futures import ThreadPoolExecutor
from typing import TYPE_CHECKING

import pytest

from agent_forge.super_agent.shadow_repo import (
    FolderCopyError,
    is_git_folder,
    is_private_copy,
    make_git_repository,
    refresh_copy,
    thread_root,
    user_folder,
)

if TYPE_CHECKING:
    from pathlib import Path


def _git(repo: Path, *args: str) -> str:
    return subprocess.run(  # noqa: S603
        ["git", *args],  # noqa: S607
        cwd=repo,
        check=True,
        capture_output=True,
        text=True,
    ).stdout


@pytest.fixture
def folder(tmp_path: Path) -> Path:
    path = tmp_path / "plain"
    (path / "src").mkdir(parents=True)
    (path / "src" / "app.py").write_text("VALUE = 1\n")
    (path / "notes.txt").write_text("hello\n")
    (path / "node_modules" / "pkg").mkdir(parents=True)
    (path / "node_modules" / "pkg" / "index.js").write_text("big\n")
    (path / "__pycache__").mkdir()
    (path / "__pycache__" / "app.cpython-313.pyc").write_bytes(b"\0")
    return path


def test_a_git_folder_is_its_own_thread_root(tmp_path: Path) -> None:
    _git(tmp_path, "init", "-q")
    assert thread_root(tmp_path, base=tmp_path / "copies") == tmp_path.resolve()
    assert not is_private_copy(tmp_path)


def test_a_plain_folder_gets_a_private_copy_outside_it(folder: Path, tmp_path: Path) -> None:
    root = thread_root(folder, base=tmp_path / "copies")
    assert root != folder
    assert tmp_path / "copies" in root.parents
    assert is_private_copy(root)
    assert user_folder(root) == folder.resolve()
    assert not (folder / ".git").exists()
    assert refresh_copy(root) is True
    assert _git(root, "ls-files").split() == ["notes.txt", "src/app.py"]
    # Nothing changed: no new commit.
    assert refresh_copy(root) is False
    # Edits and deletions in the folder reach the copy.
    (folder / "notes.txt").unlink()
    (folder / "src" / "app.py").write_text("VALUE = 2\n")
    assert refresh_copy(root) is True
    assert _git(root, "ls-files").split() == ["src/app.py"]
    assert (root / "src" / "app.py").read_text() == "VALUE = 2\n"
    assert not is_git_folder(folder)


def test_requests_at_the_same_time_create_one_private_copy(folder: Path, tmp_path: Path) -> None:
    with ThreadPoolExecutor(max_workers=8) as pool:
        roots = set(pool.map(lambda _: thread_root(folder, base=tmp_path / "copies"), range(8)))
    assert len(roots) == 1
    assert _git(roots.pop(), "rev-list", "--count", "HEAD").strip() == "1"


def test_make_git_repository_commits_the_files_but_not_the_heavy_ones(folder: Path) -> None:
    summary = make_git_repository(folder)
    assert "first commit of 2 files" in summary
    assert is_git_folder(folder)
    assert _git(folder, "ls-files").split() == ["notes.txt", "src/app.py"]
    with pytest.raises(FolderCopyError, match="already a git repository"):
        make_git_repository(folder)
