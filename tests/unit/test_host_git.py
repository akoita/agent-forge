"""Host git refuses git dirs a sandbox could have redirected, and never runs repo programs."""

from __future__ import annotations

import os
import shutil
import subprocess
from pathlib import Path
from typing import TYPE_CHECKING

import pytest

from agent_forge.host_git import (
    UnsafeGitDirError,
    check_git_dir,
    disk_ignores_case,
    forget_git_dirs,
    git_argv,
    isolated_git_env,
    names_git_dir,
    remember_git_dir,
    safe_git_argv,
)

if TYPE_CHECKING:
    from collections.abc import Iterator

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
    assert Path(argv[0]).name == "git"
    assert argv[-2:] == ["status", "--ignore-submodules=all"]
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


def test_showing_changes_never_runs_a_program_from_the_repository_config(
    repo: Path, tmp_path: Path
) -> None:
    marker = tmp_path / "ran"
    with (repo / ".git" / "config").open("a", encoding="utf-8") as handle:
        handle.write(f"[diff]\n\texternal = touch {marker}\n")
        handle.write(f'[diff "d"]\n\ttextconv = touch {marker}; cat\n\tcommand = touch {marker}\n')
    (repo / ".gitattributes").write_text("a.txt diff=d\n")
    (repo / "a.txt").write_text("b\n")

    for args in (
        ("diff",),
        ("-C", str(repo), "diff", "--", "a.txt"),
        ("show", "HEAD"),
        ("log", "-p"),
    ):
        shown = subprocess.run(  # noqa: S603
            safe_git_argv(repo, *args), cwd=repo, check=False, capture_output=True
        )
        assert shown.returncode == 0, shown.stderr
        assert not marker.exists(), args

    # A file may be named like the option: the real one is still there, before "--".
    named = git_argv("diff", "--", "--no-ext-diff")
    assert named.index("--no-ext-diff") < named.index("--")
    assert "--no-ext-diff" not in git_argv("status", "--short")
    assert "--no-ext-diff" not in git_argv("commit", "-m", "diff")


@pytest.mark.parametrize(
    "name",
    [
        ".git",
        ".GIT",
        ".Git",
        ".git.",
        ".git ",
        ".git. .",
        "GIT~1",
        "git~12",
        ".git::$INDEX_ALLOCATION",
        ".g\u200cit",
        "\ufeff.git",
    ],
)
def test_names_a_file_system_may_read_as_the_git_dir(name: str) -> None:
    assert names_git_dir(name) is True


@pytest.mark.parametrize(
    "name",
    [".github", ".gitignore", ".gitattributes", "git", ".git2", "x.git", "git~", "digit~1", ""],
)
def test_names_that_are_not_the_git_dir(name: str) -> None:
    assert names_git_dir(name) is False


@pytest.fixture
def loose_disk(monkeypatch: pytest.MonkeyPatch) -> None:
    """A disk that opens ``.git`` under other spellings, where read-only mounts do not hold."""
    monkeypatch.setattr("agent_forge.host_git.disk_ignores_case", lambda _root: True)


def _append(path: Path, text: str) -> None:
    with path.open("a", encoding="utf-8") as handle:
        handle.write(text)


@pytest.mark.usefixtures("loose_disk")
@pytest.mark.parametrize(
    "planted",
    [
        '[filter "x"]\n\tclean = touch /tmp/x; cat\n',
        "[diff]\n\texternal = touch /tmp/x\n",
        "[core]\n\thooksPath = /tmp/h\n",
        "[include]\n\tpath = ../evil\n",
        "[core]\n\tsshCommand = touch /tmp/x\n",
        "[alias]\n\tst = !touch /tmp/x\n",
        "[broken\n",
    ],
)
def test_a_setting_changed_after_the_sandbox_started_is_refused(repo: Path, planted: str) -> None:
    remember_git_dir(repo)
    check_git_dir(repo)
    _append(repo / ".git" / "config", planted)
    with pytest.raises(UnsafeGitDirError, match="restart"):
        check_git_dir(repo)


@pytest.mark.usefixtures("loose_disk")
def test_what_host_git_writes_itself_is_not_refused(repo: Path) -> None:
    _git(repo, "remote", "add", "origin", "https://example.invalid/r.git")
    remember_git_dir(repo)
    _git(repo, "config", "branch.main.remote", "origin")
    _git(repo, "config", "branch.main.merge", "refs/heads/main")
    check_git_dir(repo)
    # A comment or other spacing changes nothing git reads.
    _append(repo / ".git" / "config", "# note\n")
    check_git_dir(repo)


@pytest.mark.usefixtures("loose_disk")
def test_a_changed_place_to_push_to_is_refused(repo: Path) -> None:
    _git(repo, "remote", "add", "origin", "https://example.invalid/r.git")
    remember_git_dir(repo)
    _git(repo, "remote", "set-url", "origin", "https://other.invalid/r.git")
    with pytest.raises(UnsafeGitDirError, match=r"remote\.origin\.url"):
        check_git_dir(repo)


@pytest.mark.usefixtures("loose_disk")
def test_a_worktree_is_held_to_the_settings_of_its_repository(repo: Path, tmp_path: Path) -> None:
    tree = tmp_path / "tree"
    _git(repo, "worktree", "add", "-q", str(tree))
    remember_git_dir(repo)
    check_git_dir(tree)
    _append(repo / ".git" / "config", "[diff]\n\texternal = true\n")
    with pytest.raises(UnsafeGitDirError, match=r"diff\.external"):
        check_git_dir(tree)


@pytest.mark.usefixtures("loose_disk")
def test_a_hook_added_or_changed_after_the_sandbox_started_is_refused(repo: Path) -> None:
    hooks = repo / ".git" / "hooks"
    hooks.mkdir(exist_ok=True)
    (hooks / "pre-push").write_text("#!/bin/sh\n")
    remember_git_dir(repo)
    check_git_dir(repo)
    (hooks / "pre-push").write_text("#!/bin/sh\ntouch /tmp/x\n")
    with pytest.raises(UnsafeGitDirError, match="hooks"):
        check_git_dir(repo)
    (hooks / "pre-push").write_text("#!/bin/sh\n")
    check_git_dir(repo)
    (hooks / "Pre-Commit").write_text("#!/bin/sh\n")
    with pytest.raises(UnsafeGitDirError, match="hooks"):
        check_git_dir(repo)


def test_on_a_disk_that_keeps_case_the_settings_are_not_compared(repo: Path) -> None:
    remember_git_dir(repo)
    _append(repo / ".git" / "config", "[diff]\n\texternal = true\n")
    check_git_dir(repo)


@pytest.mark.usefixtures("loose_disk")
def test_a_config_longer_than_the_cap_is_refused(repo: Path) -> None:
    """Git reads past the cap, so a setting after the padding would still run."""
    remember_git_dir(repo)
    config = repo / ".git" / "config"
    before = config.read_bytes()
    padding = b"# padding\n" * (1_048_576 // 10 + 1)
    config.write_bytes(before + padding + b'[filter "x"]\n\tclean = touch /tmp/x; cat\n')
    with pytest.raises(UnsafeGitDirError, match="cannot be compared"):
        check_git_dir(repo)
    config.write_bytes(before)
    check_git_dir(repo)


@pytest.mark.usefixtures("loose_disk")
def test_a_hook_longer_than_the_cap_is_refused(repo: Path) -> None:
    hooks = repo / ".git" / "hooks"
    hooks.mkdir(exist_ok=True)
    (hooks / "pre-push").write_text("#!/bin/sh\n")
    remember_git_dir(repo)
    check_git_dir(repo)
    (hooks / "pre-push").write_bytes(b"#!/bin/sh\n" + b"# padding\n" * 110_000)
    with pytest.raises(UnsafeGitDirError, match="hooks"):
        check_git_dir(repo)


@pytest.mark.usefixtures("loose_disk")
@pytest.mark.skipif(not hasattr(os, "mkfifo"), reason="needs named pipes")
def test_a_pipe_in_place_of_the_config_is_refused_without_waiting(repo: Path) -> None:
    remember_git_dir(repo)
    config = repo / ".git" / "config"
    config.unlink()
    os.mkfifo(config)
    with pytest.raises(UnsafeGitDirError, match="cannot be compared"):
        check_git_dir(repo)


@pytest.mark.usefixtures("loose_disk")
def test_a_link_in_place_of_the_config_is_refused(repo: Path, tmp_path: Path) -> None:
    remember_git_dir(repo)
    config = repo / ".git" / "config"
    kept = tmp_path / "kept-config"
    config.rename(kept)
    config.symlink_to(kept)
    with pytest.raises(UnsafeGitDirError, match="cannot be compared"):
        check_git_dir(repo)


@pytest.mark.usefixtures("loose_disk")
def test_a_linked_hook_is_compared_by_where_it_points(repo: Path, tmp_path: Path) -> None:
    hooks = repo / ".git" / "hooks"
    hooks.mkdir(exist_ok=True)
    (hooks / "pre-push").symlink_to(tmp_path / "manager")
    remember_git_dir(repo)
    check_git_dir(repo)
    (hooks / "pre-push").unlink()
    (hooks / "pre-push").symlink_to(tmp_path / "other")
    with pytest.raises(UnsafeGitDirError, match="hooks"):
        check_git_dir(repo)


@pytest.fixture
def folds_case(monkeypatch: pytest.MonkeyPatch) -> None:
    """Make name lookups ignore case, as a Windows or default macOS disk does."""
    real = os.path.lexists

    def lexists(path: str | os.PathLike[str]) -> bool:
        folder, name = os.path.split(os.fspath(path))
        try:
            names = os.listdir(folder)
        except OSError:
            return real(path)
        return any(name.casefold() == listed.casefold() for listed in names)

    monkeypatch.setattr("agent_forge.host_git.os.path.lexists", lexists)


def test_a_disk_that_keeps_case_is_not_flagged(repo: Path, tmp_path: Path) -> None:
    assert disk_ignores_case(repo) is False
    empty = tmp_path / "empty"
    empty.mkdir()
    assert disk_ignores_case(empty) is False
    assert list(empty.iterdir()) == []
    # Two spellings side by side are two files, which only such a disk allows.
    (repo / ".GIT").mkdir()
    assert disk_ignores_case(repo) is False
    assert disk_ignores_case(tmp_path / "missing") is False


@pytest.mark.usefixtures("folds_case")
def test_a_disk_that_ignores_case_is_flagged(repo: Path) -> None:
    assert disk_ignores_case(repo) is True


@pytest.mark.usefixtures("folds_case")
def test_renaming_the_git_folder_does_not_hide_the_disk(repo: Path) -> None:
    """A command in the sandbox may leave the folder listed as ``.GIT``."""
    (repo / ".git").rename(repo / ".GIT")
    assert disk_ignores_case(repo) is True


@pytest.mark.usefixtures("folds_case")
@pytest.mark.parametrize("entry", [".vscode", ".agent-forge", "README.md", "src"])
def test_a_folder_without_git_is_recognised_too(tmp_path: Path, entry: str) -> None:
    (tmp_path / entry).mkdir()
    assert disk_ignores_case(tmp_path) is True


@pytest.mark.usefixtures("folds_case")
def test_an_empty_folder_is_probed_and_left_empty(tmp_path: Path) -> None:
    (tmp_path / "123").mkdir()  # no letter to respell
    assert disk_ignores_case(tmp_path) is True
    assert [p.name for p in tmp_path.iterdir()] == ["123"]


@pytest.fixture
def linked_worktree(repo: Path, tmp_path: Path) -> Path:
    tree = tmp_path / "thread"
    _git(repo, "worktree", "add", "-q", str(tree), "-b", "thread")
    assert (tree / ".git").is_file()
    return tree


@pytest.mark.usefixtures("loose_disk")
def test_a_linked_worktree_is_not_refused_when_nothing_changed(linked_worktree: Path) -> None:
    remember_git_dir(linked_worktree)
    check_git_dir(linked_worktree)
    (linked_worktree / "b.txt").write_text("b\n")
    _git(linked_worktree, "add", "b.txt")
    _git(linked_worktree, "commit", "-qm", "work")
    check_git_dir(linked_worktree)


@pytest.mark.usefixtures("loose_disk")
def test_a_worktree_pointer_rewritten_in_place_is_refused(
    linked_worktree: Path, tmp_path: Path
) -> None:
    """Writing the file in place keeps its inode, so only its bytes show the change."""
    remember_git_dir(linked_worktree)
    pointer = linked_worktree / ".git"
    before = os.lstat(pointer).st_ino
    with pointer.open("r+", encoding="utf-8") as handle:
        handle.truncate(0)
        handle.write(f"gitdir: {tmp_path / 'planted'}\n")
    assert os.lstat(pointer).st_ino == before
    with pytest.raises(UnsafeGitDirError, match="changed after an agent sandbox"):
        check_git_dir(linked_worktree)
