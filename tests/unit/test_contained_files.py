"""Files a sandbox can change are read and written without following its links."""

from __future__ import annotations

import os
import subprocess
from typing import TYPE_CHECKING

import pytest

from agent_forge.contained_files import (
    UnsafePathError,
    file_mode,
    read_file,
    remove_empty_parents,
    remove_file,
    write_file,
    write_link,
)

if TYPE_CHECKING:
    from pathlib import Path


@pytest.fixture
def folders(tmp_path: Path) -> tuple[Path, Path]:
    """A workspace, and a folder outside it with one file."""
    root, outside = tmp_path / "work", tmp_path / "outside"
    root.mkdir()
    outside.mkdir()
    (outside / "keep.txt").write_text("private", encoding="utf-8")
    return root, outside


def _only_the_private_file(outside: Path) -> bool:
    kept = outside / "keep.txt"
    return os.listdir(outside) == ["keep.txt"] and kept.read_text(encoding="utf-8") == "private"


def test_a_file_is_written_with_its_folders_and_keeps_its_mode(
    folders: tuple[Path, Path],
) -> None:
    root, _ = folders
    write_file(root, "a/b/c.txt", b"one", mode=0o755)
    write_file(root, "a/b/c.txt", b"two")
    assert read_file(root, "a/b/c.txt") == b"two"
    assert file_mode(root, "a/b/c.txt") == 0o755
    assert os.listdir(root / "a" / "b") == ["c.txt"]


def test_a_link_in_place_of_the_file_is_replaced_not_followed(
    folders: tuple[Path, Path],
) -> None:
    root, outside = folders
    (root / "f.txt").symlink_to(outside / "keep.txt")
    with pytest.raises(UnsafePathError):
        read_file(root, "f.txt")
    assert file_mode(root, "f.txt") is None
    write_file(root, "f.txt", b"new")
    assert not (root / "f.txt").is_symlink()
    assert _only_the_private_file(outside)


def test_a_folder_that_is_a_link_is_refused(folders: tuple[Path, Path]) -> None:
    root, outside = folders
    (root / "d").symlink_to(outside, target_is_directory=True)
    for action in (
        lambda: write_file(root, "d/keep.txt", b"x"),
        lambda: write_file(root, "d/new/deep.txt", b"x"),
        lambda: write_link(root, "d/l", "x"),
        lambda: read_file(root, "d/keep.txt"),
        lambda: remove_file(root, "d/keep.txt"),
    ):
        with pytest.raises(UnsafePathError):
            action()
    assert _only_the_private_file(outside)


@pytest.mark.parametrize("rel", ["", "/etc/x", "../outside/keep.txt", "a/../../x"])
def test_a_path_out_of_the_folder_is_refused(folders: tuple[Path, Path], rel: str) -> None:
    root, outside = folders
    with pytest.raises(UnsafePathError):
        write_file(root, rel, b"x")
    assert _only_the_private_file(outside)


def test_only_regular_files_are_read(folders: tuple[Path, Path]) -> None:
    root, _ = folders
    os.mkfifo(root / "pipe")
    (root / "dir").mkdir()
    for rel in ("pipe", "dir"):
        with pytest.raises(UnsafePathError):
            read_file(root, rel)
    (root / "big").write_bytes(b"12345")
    with pytest.raises(ValueError, match="larger"):
        read_file(root, "big", max_bytes=4)
    with pytest.raises(FileNotFoundError):
        read_file(root, "missing/file")


def test_removing_cleans_empty_folders_only(folders: tuple[Path, Path]) -> None:
    root, _ = folders
    write_file(root, "a/keep", b"")
    write_file(root, "a/b/c/gone", b"")
    remove_file(root, "a/b/c/gone")
    remove_file(root, "a/b/c/gone")
    remove_empty_parents(root, "a/b/c/gone")
    assert not (root / "a" / "b").exists()
    assert (root / "a" / "keep").exists()


# -- the callers ------------------------------------------------------------


def test_proxy_settings_stay_in_the_sandbox_home(folders: tuple[Path, Path]) -> None:
    from agent_forge.sandbox.jvm_env import write_maven_settings

    cache, outside = folders
    (cache / "home" / ".m2").mkdir(parents=True)
    settings = cache / "home" / ".m2" / "settings.xml"
    settings.symlink_to(outside / "keep.txt")
    assert write_maven_settings(cache, "http://u:p@127.0.0.1:1", home="home")
    assert not settings.is_symlink()

    settings.unlink()
    settings.parent.rmdir()
    (cache / "home").rmdir()
    (cache / "home").symlink_to(outside, target_is_directory=True)
    assert not write_maven_settings(cache, "http://u:p@127.0.0.1:1", home="home")
    assert _only_the_private_file(outside)


def _git(repo: Path, *args: str) -> str:
    done = subprocess.run(  # noqa: S603
        ["git", "-c", "user.name=t", "-c", "user.email=t@t", *args],  # noqa: S607
        cwd=repo,
        check=True,
        capture_output=True,
        text=True,
    )
    return done.stdout.strip()


@pytest.fixture
def change(folders: tuple[Path, Path]) -> tuple[Path, Path, str, str]:
    """A repository whose last commit edits ``d/keep.txt``, then ``d`` becomes a link."""
    root, outside = folders
    _git(root, "init", "-q")
    write_file(root, "d/keep.txt", b"private")
    _git(root, "add", "-A")
    _git(root, "commit", "-qm", "one")
    old = _git(root, "rev-parse", "HEAD")
    write_file(root, "d/keep.txt", b"changed")
    _git(root, "commit", "-qam", "two")
    new = _git(root, "rev-parse", "HEAD")
    remove_file(root, "d/keep.txt")
    (root / "d").rmdir()
    (root / "d").symlink_to(outside, target_is_directory=True)
    return root, outside, old, new


def test_a_threads_change_is_not_applied_through_a_link(
    change: tuple[Path, Path, str, str],
) -> None:
    from agent_forge.super_agent.thread_apply import apply_change

    root, outside, old, new = change
    assert apply_change(root, old, new).conflicts == ["d/keep.txt"]
    assert _only_the_private_file(outside)


def test_several_threads_are_not_applied_through_a_link(
    change: tuple[Path, Path, str, str],
) -> None:
    from agent_forge.super_agent.thread_batch import (
        BatchPlan,
        FilesChangedError,
        ThreadChange,
        plan_batch,
        write_plan,
    )

    root, outside, old, new = change
    plan = plan_batch(root, [ThreadChange("t", old, new)], git_cwd=root)
    assert plan.clashes == {"t": ["d/keep.txt"]}
    # The folder became a link after the plan was made.
    ready = BatchPlan(before={"d/keep.txt": b"private"}, after={"d/keep.txt": b"changed"})
    with pytest.raises(FilesChangedError):
        write_plan(root, ready)
    assert _only_the_private_file(outside)


@pytest.mark.parametrize("rel", [".git/config", "sub/.GIT/hooks/x", "../x", "/x"])
def test_a_thread_cannot_write_git_folders(rel: str) -> None:
    from agent_forge.super_agent.thread_apply import ApplyError, _check_rel

    with pytest.raises(ApplyError):
        _check_rel(rel)


def test_review_writes_and_deletes_follow_no_link(folders: tuple[Path, Path]) -> None:
    from agent_forge.workspace_history.store import CheckpointError, _write_path

    root, outside = folders
    (root / "d").symlink_to(outside, target_is_directory=True)
    for content in (b"x", None):
        with pytest.raises(CheckpointError):
            _write_path(root, "d/keep.txt", content, "100644")
    (root / "f").symlink_to(outside / "keep.txt")
    _write_path(root, "f", b"x", "100755")
    assert file_mode(root, "f") == 0o755
    assert _only_the_private_file(outside)


def test_a_link_out_of_the_project_is_not_loaded_as_instructions(
    folders: tuple[Path, Path],
) -> None:
    from agent_forge.agent.instructions import discover_repo_instructions

    root, outside = folders
    (root / ".git").mkdir()
    (root / "AGENTS.md").symlink_to(outside / "keep.txt")
    assert discover_repo_instructions(root).files == ()
    (root / "AGENTS.md").unlink()
    write_file(root, "docs/rules.md", b"Be brief.")
    (root / "AGENTS.md").symlink_to("docs/rules.md")
    assert [f.content for f in discover_repo_instructions(root).files] == ["Be brief."]


def test_a_folder_copy_skips_a_file_swapped_for_a_link(
    folders: tuple[Path, Path], monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    from agent_forge.super_agent import shadow_repo

    folder, outside = folders
    (folder / "a.txt").write_text("hello", encoding="utf-8")
    copy = shadow_repo.thread_root(folder, base=tmp_path / "copies")
    walk = shadow_repo._walk

    def swap_after_listing(*args: object) -> dict[str, os.stat_result]:
        found = walk(*args)  # type: ignore[arg-type]
        (folder / "a.txt").unlink()
        (folder / "a.txt").symlink_to(outside / "keep.txt")
        return found

    monkeypatch.setattr(shadow_repo, "_walk", swap_after_listing)
    shadow_repo.refresh_copy(copy)
    assert not (copy / "a.txt").exists()
    notes = shadow_repo.copy_notes(copy)
    assert notes is not None
    assert notes.skipped_files == ["a.txt"]
