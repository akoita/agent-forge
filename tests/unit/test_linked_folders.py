"""The ``.git`` of a folder that holds another repository on record stays as it was."""

from __future__ import annotations

import io
import subprocess
import tarfile
from typing import TYPE_CHECKING

import pytest

from agent_forge import protected_files
from agent_forge.linked_folders import (
    forget_linked_folders,
    linked_folders,
    linked_git_entries,
    linked_git_places,
    remember_linked_folders,
)
from agent_forge.sandbox.base import pinned_parents, protected_workspace_paths
from agent_forge.sandbox.remote_sync import apply_workspace_archive
from agent_forge.workspace_files import WorkspaceFiles

if TYPE_CHECKING:
    from pathlib import Path


def _git(cwd: Path, *args: str) -> str:
    settings = ("-c", "user.name=t", "-c", "user.email=t@example.invalid",
                "-c", "protocol.file.allow=always")  # fmt: skip
    return subprocess.run(  # noqa: S603
        ["git", *settings, *args],  # noqa: S607
        cwd=cwd,
        check=True,
        capture_output=True,
        text=True,
    ).stdout


@pytest.fixture
def project(tmp_path: Path) -> Path:
    """A repository with a submodule at ``vendor/lib``, which has its own at ``deep``."""
    for name in ("deep", "lib", "project"):
        (tmp_path / name).mkdir()
        _git(tmp_path / name, "init", "-q", "-b", "main")
        (tmp_path / name / "file.txt").write_text("one\n")
        _git(tmp_path / name, "add", "-A")
        _git(tmp_path / name, "commit", "-q", "-m", "base")
    _git(tmp_path / "lib", "submodule", "--quiet", "add", str(tmp_path / "deep"), "deep")
    _git(tmp_path / "lib", "commit", "-q", "-m", "deep")
    root = tmp_path / "project"
    _git(root, "submodule", "--quiet", "add", str(tmp_path / "lib"), "vendor/lib")
    _git(root, "submodule", "--quiet", "update", "--init", "--recursive")
    _git(root, "commit", "-q", "-m", "lib")
    return root


def test_submodules_are_found_at_every_depth(project: Path) -> None:
    assert sorted(linked_folders(project)) == ["vendor/lib", "vendor/lib/deep"]
    assert linked_folders(project / "vendor") == ("lib",)


def test_a_sandbox_mounts_them_read_only_and_their_folders_in_place(project: Path) -> None:
    protected = protected_workspace_paths(str(project))
    assert {"vendor/lib/.git", "vendor/lib/deep/.git"} <= {rel for _, rel in protected}
    assert [name for _, name in pinned_parents(str(project), protected)] == [
        "vendor",
        "vendor/lib",
        "vendor/lib/deep",
    ]


def test_a_repository_folder_recorded_as_a_link_is_covered_whole(project: Path) -> None:
    own = project / "own"
    own.mkdir()
    _git(own, "init", "-q")
    _git(own, "commit", "-q", "--allow-empty", "-m", "own")
    _git(project, "add", "own")
    assert "own/.git" in linked_git_entries(project)
    # Mounted, and not compared file by file after each command.
    assert "own/.git" not in linked_git_places(project)


def test_a_folder_stays_known_when_the_records_change(project: Path) -> None:
    remember_linked_folders(project)
    _git(project, "rm", "-q", "--cached", "vendor/lib")
    (project / ".git/modules/vendor/lib/config").unlink()
    remember_linked_folders(project)
    assert "vendor/lib/.git" in linked_git_entries(project)


def test_a_record_cannot_name_a_place_outside(project: Path) -> None:
    config = project / ".git/modules/vendor/lib/config"
    for place in ("../../../../..", "/etc", "../../..", "../../../.git/hooks"):
        config.write_text(f"[core]\n\tworktree = {place}\n")
        _git(project, "rm", "-q", "-r", "--cached", "--ignore-unmatch", "vendor/lib")
        forget_linked_folders()
        assert "vendor/lib" not in linked_folders(project)
        assert all(not name.startswith(("/", "..", ".git")) for name in linked_folders(project))


def test_a_folder_behind_a_link_is_not_mounted(project: Path, tmp_path: Path) -> None:
    remember_linked_folders(project)
    (project / "vendor").rename(tmp_path / "moved")
    (project / "vendor").symlink_to(tmp_path / "moved")
    assert linked_git_entries(project) == []


def test_a_new_git_entry_in_an_empty_submodule_is_held(project: Path) -> None:
    _git(project, "submodule", "--quiet", "deinit", "--all", "--force")
    watch = protected_files.watch(project)
    assert watch is not None
    watch.begin((), hold=True)
    (project / "vendor/lib/.git").write_text("gitdir: ../../other\n")
    found = watch.check(hold=True)
    assert found.held is not None
    assert found.held.paths == ["vendor/lib/.git"]
    assert not (project / "vendor/lib/.git").exists()


@pytest.mark.parametrize("hold", [True, False])
def test_a_git_folder_made_between_two_turns_is_noticed(project: Path, hold: bool) -> None:
    _git(project, "submodule", "--quiet", "deinit", "--all", "--force")
    watch = protected_files.watch(project)
    assert watch is not None
    watch.begin((), hold=hold, sandbox=1)
    watch.end(1, may_run=True)  # a command still runs in that sandbox
    (project / "vendor/lib/.git").mkdir()
    (project / "vendor/lib/.git/config").write_text("[core]\n\tfsmonitor = x\n")

    found = watch.begin((), hold=hold, sandbox=1)

    if hold:
        assert found.held is not None
        assert found.held.paths == ["vendor/lib/.git/config"]
        assert found.held.has_repository
        assert not (project / "vendor/lib/.git").exists()
    else:
        assert found.changed == ["vendor/lib/.git/config"]


def test_a_git_folder_the_user_makes_between_two_turns_is_theirs(project: Path) -> None:
    _git(project, "submodule", "--quiet", "deinit", "--all", "--force")
    watch = protected_files.watch(project)
    assert watch is not None
    watch.begin((), hold=True, sandbox=1)
    watch.end(1, may_run=False)
    (project / "vendor/lib/.git").mkdir()
    (project / "vendor/lib/.git/config").write_text("")

    watch.begin((), hold=True, sandbox=1)
    # It is mounted read-only from here on, so git's own work in it is not compared.
    (project / "vendor/lib/.git/index").write_text("x")
    found = watch.check(hold=True)
    assert (found.held, found.changed) == (None, [])
    assert linked_git_entries(project) == ["vendor/lib/.git"]


def _archive(**files: str) -> bytes:
    buffer = io.BytesIO()
    with tarfile.open(fileobj=buffer, mode="w:gz") as archive:
        for name, text in files.items():
            info = tarfile.TarInfo(name)
            info.size = len(text)
            archive.addfile(info, io.BytesIO(text.encode()))
    return buffer.getvalue()


def test_a_remote_archive_never_writes_or_removes_a_repositorys_git_entry(project: Path) -> None:
    pointer = (project / "vendor/lib/.git").read_text()
    data = _archive(**{"vendor/lib/.git": "gitdir: ../../x\n", "new/.GIT/config": "[core]\n"})
    report = apply_workspace_archive(project, data)
    assert sorted(report.skipped) == ["new/.GIT/config", "vendor/lib/.git"]
    assert (project / "vendor/lib/.git").read_text() == pointer
    assert not (project / "new").exists()

    # A file where the folder is would take the repository with it.
    report = apply_workspace_archive(project, _archive(vendor="a file now"))
    assert report.skipped == ["vendor"]
    assert (project / "vendor/lib/.git").read_text() == pointer


@pytest.mark.parametrize("path", ["vendor/lib/.git", "vendor/lib/.GIT", "vendor/lib/.git/config"])
def test_the_file_routes_refuse_a_nested_git_entry(project: Path, path: str) -> None:
    files = WorkspaceFiles(project)
    with pytest.raises(ValueError, match="boundary"):
        files.resolve_safe_path(path)
    (project / "x").symlink_to("vendor/lib/.git")
    with pytest.raises(ValueError, match="boundary"):
        files.resolve_safe_path("x")
    assert files.resolve_safe_path("vendor/lib/file.txt").is_file()
