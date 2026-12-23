"""Applying a thread's change to the user's files as uncommitted edits."""

from __future__ import annotations

import subprocess
from typing import TYPE_CHECKING

import pytest

from agent_forge.super_agent.thread_apply import ApplyError, apply_change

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
def repo(tmp_path: Path) -> Path:
    """A repo whose ``thread`` branch edits app.py, adds new.py and removes old.txt."""
    _git(tmp_path, "init", "-q", "-b", "main")
    _git(tmp_path, "config", "user.email", "dev@example.com")
    _git(tmp_path, "config", "user.name", "Dev")
    (tmp_path / "app.py").write_text("a = 1\nb = 2\nc = 3\nd = 4\ne = 5\n")
    (tmp_path / "old.txt").write_text("old\n")
    (tmp_path / "README.md").write_text("# App\n")
    _git(tmp_path, "add", ".")
    _git(tmp_path, "commit", "-q", "-m", "init")
    _git(tmp_path, "checkout", "-q", "-b", "thread")
    (tmp_path / "app.py").write_text("a = 1\nb = 2\nc = 3\nd = 4\ne = 50\n")
    (tmp_path / "new.py").write_text("print('new')\n")
    (tmp_path / "old.txt").unlink()
    _git(tmp_path, "add", "-A")
    _git(tmp_path, "commit", "-q", "-m", "thread work")
    _git(tmp_path, "checkout", "-q", "main")
    return tmp_path


def test_applies_cleanly_and_keeps_the_index_untouched(repo: Path) -> None:
    (repo / "README.md").write_text("# App, edited\n")
    _git(repo, "add", "README.md")
    result = apply_change(repo, "main", "thread")
    assert result.ok
    assert sorted(result.applied) == ["app.py", "new.py", "old.txt"]
    assert (repo / "app.py").read_text().endswith("e = 50\n")
    assert (repo / "new.py").exists()
    assert not (repo / "old.txt").exists()
    # The user's staged change is still exactly what is staged; the thread's are unstaged.
    assert _git(repo, "diff", "--cached", "--name-only").split() == ["README.md"]
    assert set(_git(repo, "diff", "--name-only").split()) == {"app.py", "old.txt"}


def test_merges_with_the_users_edits_to_other_lines(repo: Path) -> None:
    (repo / "app.py").write_text("a = 10\nb = 2\nc = 3\nd = 4\ne = 5\n")
    _git(repo, "add", "app.py")
    result = apply_change(repo, "main", "thread")
    assert result.ok
    assert (repo / "app.py").read_text() == "a = 10\nb = 2\nc = 3\nd = 4\ne = 50\n"


def test_a_clash_writes_nothing(repo: Path) -> None:
    (repo / "app.py").write_text("a = 1\nb = 2\nc = 3\nd = 4\ne = 7\n")
    result = apply_change(repo, "main", "thread")
    assert result.conflicts == ["app.py"]
    assert result.applied == []
    assert not (repo / "new.py").exists()
    assert (repo / "old.txt").exists()
    assert (repo / "app.py").read_text().endswith("e = 7\n")


def test_user_edits_to_a_removed_or_added_file_are_conflicts(repo: Path) -> None:
    (repo / "old.txt").write_text("changed by me\n")
    (repo / "new.py").write_text("mine\n")
    result = apply_change(repo, "main", "thread")
    assert sorted(result.conflicts) == ["new.py", "old.txt"]


def test_applying_twice_finds_nothing_left_and_paths_filter(repo: Path) -> None:
    first = apply_change(repo, "main", "thread", paths=["new.py"])
    assert first.applied == ["new.py"]
    assert (repo / "app.py").read_text().endswith("e = 5\n")
    second = apply_change(repo, "main", "thread")
    assert second.unchanged == ["new.py"]
    again = apply_change(repo, "main", "thread")
    assert again.applied == []
    assert sorted(again.unchanged) == ["app.py", "new.py", "old.txt"]


def test_bad_revisions_are_reported(repo: Path) -> None:
    with pytest.raises(ApplyError):
        apply_change(repo, "main", "no-such-branch")
