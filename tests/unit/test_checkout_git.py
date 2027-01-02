"""Git operations on the user's own checkout, used by the Super-Agent chat."""

from __future__ import annotations

import asyncio
import subprocess
from typing import TYPE_CHECKING, Any

import pytest

from agent_forge.super_agent import checkout_git
from agent_forge.super_agent.checkout_git import (
    CheckoutGitError,
    checkout_status,
    commit_checkout,
    unstage_checkout,
)
from agent_forge.super_agent.super_threads import ThreadService
from agent_forge.super_agent.supervisor import NullSandbox, create_supervisor_registry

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
    _git(tmp_path, "init", "-q", "-b", "main")
    _git(tmp_path, "config", "user.email", "dev@example.com")
    _git(tmp_path, "config", "user.name", "Dev")
    (tmp_path / "app.py").write_text("print('a')\n")
    (tmp_path / "README.md").write_text("# App\n")
    _git(tmp_path, "add", ".")
    _git(tmp_path, "commit", "-q", "-m", "init")
    return tmp_path


def test_status_lists_staged_unstaged_and_untracked(repo: Path) -> None:
    (repo / "app.py").write_text("print('b')\n")
    (repo / "README.md").write_text("# App 2\n")
    _git(repo, "add", "README.md")
    (repo / "new.txt").write_text("x\n")
    status = asyncio.run(checkout_status(repo))
    assert status.branch == "main"
    assert status.staged == ["README.md"]
    assert status.unstaged == ["app.py"]
    assert status.untracked == ["new.txt"]
    assert "init" in status.text()


def test_commit_staged_changes_uses_the_users_identity(repo: Path) -> None:
    (repo / "README.md").write_text("# App 2\n")
    (repo / "app.py").write_text("print('b')\n")
    _git(repo, "add", "README.md", "app.py")
    out = asyncio.run(commit_checkout(repo, "Update readme and app"))
    assert "Committed on main" in out
    assert "README.md" in out
    assert _git(repo, "log", "-1", "--format=%an %s").strip() == "Dev Update readme and app"
    assert _git(repo, "status", "--porcelain") == ""


def test_commit_with_paths_or_all_stages_first(repo: Path) -> None:
    (repo / "app.py").write_text("print('b')\n")
    (repo / "README.md").write_text("# App 2\n")
    asyncio.run(commit_checkout(repo, "App only", paths=["app.py"]))
    assert _git(repo, "show", "--name-only", "--format=", "HEAD").split() == ["app.py"]
    asyncio.run(commit_checkout(repo, "The rest", include_all=True))
    assert _git(repo, "status", "--porcelain") == ""


def test_commit_refuses_nothing_staged_and_outside_paths(repo: Path) -> None:
    with pytest.raises(CheckoutGitError, match="Nothing is staged"):
        asyncio.run(commit_checkout(repo, "Empty"))
    with pytest.raises(CheckoutGitError, match="outside the repository"):
        asyncio.run(commit_checkout(repo, "Escape", paths=["../x"]))
    with pytest.raises(CheckoutGitError, match="message is required"):
        asyncio.run(commit_checkout(repo, "  "))


def test_a_change_to_the_index_during_a_commit_stays_out_of_it(
    repo: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """A command of a session can stage something between the check and the commit."""
    real = checkout_git._run

    def run(root: Path, *args: str, **options: Any) -> subprocess.CompletedProcess[str]:
        if args[0] == "commit":
            (repo / "other.txt").write_text("x\n")
            _git(repo, "add", "other.txt")
        return real(root, *args, **options)

    monkeypatch.setattr(checkout_git, "_run", run)
    (repo / "app.py").write_text("print('b')\n")
    asyncio.run(commit_checkout(repo, "App only", paths=["app.py"]))

    assert _git(repo, "show", "--name-only", "--format=", "HEAD").split() == ["app.py"]
    assert _git(repo, "status", "--porcelain").split() == ["A", "other.txt"]


def test_the_first_commit_and_odd_names(tmp_path: Path) -> None:
    _git(tmp_path, "init", "-q", "-b", "main")
    _git(tmp_path, "config", "user.email", "dev@example.com")
    _git(tmp_path, "config", "user.name", "Dev")
    for name in ("a b.txt", ":odd", "s*r", "sir"):
        (tmp_path / name).write_text("x\n")
    asyncio.run(commit_checkout(tmp_path, "First", paths=["a b.txt", "./:odd", "./s*r"]))
    # One of the names is also a pattern that the last file matches.
    assert _git(tmp_path, "status", "--porcelain").split() == ["??", "sir"]


def test_a_path_is_a_name_and_never_a_pattern(repo: Path) -> None:
    """The user approves the files that are named, so no other file may come along."""
    (repo / "app.py").write_text("print('b')\n")
    with pytest.raises(CheckoutGitError, match="did not match any files"):
        asyncio.run(commit_checkout(repo, "All", paths=["*.py"]))
    _git(repo, "add", "app.py")
    with pytest.raises(CheckoutGitError, match="did not match any file"):
        asyncio.run(unstage_checkout(repo, ["*.py"]))
    assert _git(repo, "diff", "--cached", "--name-only").split() == ["app.py"]


def test_named_files_are_committed_beside_a_submodule(repo: Path, tmp_path: Path) -> None:
    lib = tmp_path / "lib"
    lib.mkdir()
    _git(lib, "init", "-q")
    _git(lib, "-c", "user.name=t", "-c", "user.email=t@example.invalid",
         "commit", "-q", "--allow-empty", "-m", "one")  # fmt: skip
    _git(repo, "add", "lib")
    _git(repo, "commit", "-q", "-m", "lib")
    (repo / "app.py").write_text("print('b')\n")
    _git(lib, "-c", "user.name=t", "-c", "user.email=t@example.invalid",
         "commit", "-q", "--allow-empty", "-m", "two")  # fmt: skip

    with pytest.raises(CheckoutGitError, match="did not match any files"):
        asyncio.run(commit_checkout(repo, "All", paths=["*.py"]))
    asyncio.run(commit_checkout(repo, "App", paths=["app.py"]))

    assert _git(repo, "show", "--name-only", "--format=", "HEAD").split() == ["app.py"]


def test_a_merge_the_user_settled_is_committed_whole(repo: Path) -> None:
    _git(repo, "checkout", "-q", "-b", "other")
    (repo / "app.py").write_text("print('other')\n")
    (repo / "README.md").write_text("# Other\n")
    _git(repo, "commit", "-qam", "other")
    _git(repo, "checkout", "-q", "main")
    (repo / "app.py").write_text("print('main')\n")
    _git(repo, "commit", "-qam", "main")
    subprocess.run(["git", "merge", "other"], cwd=repo, capture_output=True, check=False)  # noqa: S607
    # Settled as it was on this branch, so the merge commit does not change it.
    (repo / "app.py").write_text("print('main')\n")
    asyncio.run(commit_checkout(repo, "Merge other", paths=["app.py"]))

    assert len(_git(repo, "log", "-1", "--format=%P").split()) == 2
    assert _git(repo, "status", "--porcelain") == ""


def test_a_hook_that_formats_and_stages_is_part_of_the_commit(repo: Path) -> None:
    hook = repo / ".git" / "hooks" / "pre-commit"
    hook.parent.mkdir(exist_ok=True)
    hook.write_text("#!/bin/sh\necho formatted > app.py\ngit add app.py\n")
    hook.chmod(0o755)
    (repo / "app.py").write_text("print('b')\n")
    asyncio.run(commit_checkout(repo, "Formatted", include_all=True))
    assert _git(repo, "show", "HEAD:app.py") == "formatted\n"
    assert _git(repo, "status", "--porcelain") == ""


def test_unstage_keeps_the_changes_in_the_files(repo: Path) -> None:
    (repo / "app.py").write_text("print('b')\n")
    _git(repo, "add", "app.py")
    out = asyncio.run(unstage_checkout(repo))
    assert "Still staged: none" in out
    assert (repo / "app.py").read_text() == "print('b')\n"
    assert _git(repo, "status", "--porcelain").strip() == "M app.py"


def test_supervisor_git_commit_tool_asks_for_approval_and_commits(repo: Path) -> None:
    async def scenario() -> None:
        tools = create_supervisor_registry(ThreadService(), repo)
        commit = tools.get("git_commit")
        assert commit.requires_approval is True
        assert "Commit the staged changes" in commit.approval_summary({"message": "Docs"})
        (repo / "README.md").write_text("# App 2\n")
        _git(repo, "add", "README.md")
        result = await commit.execute({"message": "Docs"}, NullSandbox())
        assert result.error is None
        assert "Committed on main" in result.output
        empty = await commit.execute({"message": "Again"}, NullSandbox())
        assert empty.error and "Nothing is staged" in empty.error
        status = await tools.get("git_status").execute({}, NullSandbox())
        assert "Branch: main" in status.output

    asyncio.run(scenario())
