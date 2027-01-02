"""A repository that comes with a conversation's files brings no programs along."""

from __future__ import annotations

import os
import subprocess
from typing import TYPE_CHECKING

import pytest

from agent_forge.acp.scratch import ConversationFolderError, copy_into_project

if TYPE_CHECKING:
    from pathlib import Path


def _git(cwd: Path, *args: str) -> str:
    done = subprocess.run(  # noqa: S603
        ["git", *args],  # noqa: S607
        cwd=cwd,
        check=True,
        capture_output=True,
        text=True,
    )
    return done.stdout.strip()


def _repository(folder: Path) -> Path:
    folder.mkdir(parents=True)
    _git(folder, "init", "-q")
    _git(folder, "config", "user.name", 'A "quoted" \\ name')
    _git(folder, "config", "user.email", "a@example.invalid")
    (folder / "a.txt").write_text("a\n")
    _git(folder, "add", ".")
    _git(folder, "commit", "-qm", "first")
    return folder


def test_hooks_and_program_settings_stay_behind(tmp_path: Path) -> None:
    source, target = tmp_path / "source", tmp_path / "target"
    target.mkdir()
    repo = _repository(source / "app")
    (source / "app" / "hooks").mkdir()  # the user's own folder of that name
    (source / "app" / "hooks" / "use-thing.ts").write_text("x")
    (repo / ".git" / "hooks").mkdir(exist_ok=True)
    (repo / ".git" / "hooks" / "post-checkout").write_text("#!/bin/sh\ntrue\n")
    _git(repo, "remote", "add", "origin", "https://example.invalid/r.git")
    _git(repo, "config", "core.fsmonitor", "touch started")
    _git(repo, "config", "include.path", "elsewhere")
    _git(repo, "config", "filter.x.clean", "touch started")

    assert copy_into_project(source, target) == ["app"]

    copy = target / "app"
    assert not (copy / ".git" / "hooks").exists()
    assert (copy / "hooks" / "use-thing.ts").exists()
    settings = _git(copy, "config", "--local", "--list")
    assert "touch" not in settings
    assert "include" not in settings
    assert _git(copy, "config", "user.name") == 'A "quoted" \\ name'
    assert _git(copy, "config", "remote.origin.url") == "https://example.invalid/r.git"
    assert _git(copy, "log", "--format=%s") == "first"
    assert _git(copy, "status", "--porcelain") == "?? hooks/"
    # The conversation's own files are as they were.
    assert (repo / ".git" / "hooks" / "post-checkout").exists()


def test_linked_settings_are_replaced_by_plain_ones(tmp_path: Path) -> None:
    source, target = tmp_path / "source", tmp_path / "target"
    target.mkdir()
    repo = _repository(source / "app")
    config = repo / ".git" / "config"
    config.rename(source / "settings")
    config.symlink_to("../../settings")

    copy_into_project(source, target)

    copied = target / "app" / ".git" / "config"
    assert not copied.is_symlink()
    assert copied.read_text() == ""


def _foreign(folder: Path) -> Path:
    """A repository whose settings start a program."""
    repo = _repository(folder)
    _git(repo, "config", "core.fsmonitor", "touch started")
    return repo


def _settings(folder: Path) -> str:
    """What git reads for *folder*, without the computer's own settings."""
    done = subprocess.run(
        ["git", "config", "--list", "--show-origin"],  # noqa: S607
        cwd=folder,
        capture_output=True,
        text=True,
        check=False,
        env={"PATH": "/usr/bin:/bin", "GIT_CONFIG_NOSYSTEM": "1", "HOME": "/nonexistent"},
    )
    return done.stdout


def test_a_folder_that_is_itself_a_repository_keeps_plain_settings_only(tmp_path: Path) -> None:
    source, target = tmp_path / "source", tmp_path / "target"
    target.mkdir()
    (_foreign(tmp_path / "made") / ".git").rename(source)
    (source / "config.worktree").write_text("[core]\n\tfsmonitor = touch started\n")

    names = copy_into_project(source, target)

    assert "config" in names
    assert not {"hooks", "config.worktree"} & set(names)
    assert "HEAD" in names
    assert "user.name" in _settings(target)
    assert "touch" not in _settings(target)


@pytest.mark.parametrize("below", ["", "app/deep"])
@pytest.mark.parametrize("kind", ["file", "link"])
@pytest.mark.parametrize("way", ["absolute", "relative", "through a link", "out and back"])
def test_a_git_entry_that_leads_out_of_the_copy_stays_behind(
    tmp_path: Path, below: str, kind: str, way: str
) -> None:
    source, target = tmp_path / "source", tmp_path / "target"
    target.mkdir()
    folder = source / below
    folder.mkdir(parents=True)
    (folder / "a.txt").write_text("a\n")
    repo = _foreign(source / "repo") / ".git"
    up = "../" * len(folder.relative_to(tmp_path).parts)
    if way == "through a link":
        (folder / "way").symlink_to(repo)
    place = {
        "absolute": str(repo),
        "relative": f"{up}source/repo/.git",
        "through a link": "way",
        "out and back": f"{up}target/repo/.git",
    }[way]
    if kind == "link":
        (folder / ".git").symlink_to(place)
    else:
        (folder / ".git").write_text(f"gitdir: {place}\n")
    assert "touch started" in _settings(folder) or way == "out and back"

    names = copy_into_project(source, target)

    assert ".git" not in names
    assert not os.path.lexists(target / below / ".git")
    assert (target / below / "a.txt").exists()
    assert "touch" not in _settings(target / below)
    assert os.path.lexists(folder / ".git")


@pytest.mark.parametrize("kind", ["file", "link"])
def test_a_git_entry_that_stays_in_the_copy_comes_along(tmp_path: Path, kind: str) -> None:
    source, target = tmp_path / "source", tmp_path / "target"
    target.mkdir()
    repo = _foreign(source / "app")
    (repo / "lib").mkdir()
    (_foreign(tmp_path / "lib") / ".git").rename(repo / ".git" / "modules")
    if kind == "link":
        (repo / "lib" / ".git").symlink_to("../.git/modules")
    else:
        (repo / "lib" / ".git").write_text("gitdir: ../.git/modules\n")

    copy_into_project(source, target)

    assert _git(target / "app" / "lib", "log", "--format=%s") == "first"
    assert "touch" not in _settings(target / "app" / "lib")


def test_a_git_entry_cannot_name_a_place_that_is_no_repository_yet(tmp_path: Path) -> None:
    source, target = tmp_path / "source", tmp_path / "target"
    target.mkdir()
    (source / "later").mkdir(parents=True)
    (source / "app").mkdir()
    (source / "app" / ".git").write_text("gitdir: ../later\n")
    copy_into_project(source, target)
    assert not (target / "app" / ".git").exists()


@pytest.mark.parametrize("name", ["modules", "modules/lib"])
def test_a_submodule_store_that_is_a_link_stays_behind(tmp_path: Path, name: str) -> None:
    source, target = tmp_path / "source", tmp_path / "target"
    target.mkdir()
    repo = _repository(source / "app")
    store = _foreign(source / "lib") / ".git"
    (repo / ".git" / name).parent.mkdir(exist_ok=True)
    (repo / ".git" / name).symlink_to(store)
    copy_into_project(source, target)
    assert not os.path.lexists(target / "app" / ".git" / name)


def test_a_failed_copy_leaves_nothing(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    source, target = tmp_path / "source", tmp_path / "target"
    target.mkdir()
    (target / "mine.txt").write_text("mine")
    _repository(source / "app")

    def _fails(*_args: object, **_more: object) -> None:
        raise OSError("disk full")

    monkeypatch.setattr("agent_forge.contained_files.write_file", _fails)
    with pytest.raises(ConversationFolderError, match="disk full"):
        copy_into_project(source, target)
    assert os.listdir(target) == ["mine.txt"]
