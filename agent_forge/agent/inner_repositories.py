"""Record the files of git repositories that sit untracked inside a workspace.

``git add`` records such a folder as a link to its commit, without its files,
or stops when it has no commit. Here its files are staged one by one as plain
files. The inner ``.git`` is never read, changed or deleted, and git never runs
with it as its repository.
"""

from __future__ import annotations

import os
from typing import TYPE_CHECKING, Final, Protocol

if TYPE_CHECKING:
    from pathlib import Path

MAX_INNER_REPOSITORIES: Final = 200
"""Most repositories whose files are recorded in one change."""

_MAX_NAMED: Final = 5


class RunGit(Protocol):
    """Run git in the repository that records the change; its output, or ``ValueError``."""

    def __call__(
        self,
        directory: Path,
        /,
        *args: str,
        patch: bytes | None = None,
        extra_env: dict[str, str] | None = None,
        ok: tuple[int, ...] = (0,),
    ) -> bytes: ...


def _untracked(
    run_git: RunGit, recorder: Path, work_tree: Path, env: dict[str, str] | None = None
) -> tuple[list[str], list[str]]:
    """The untracked files under *work_tree*, and its folders that are repositories."""
    options = ("--git-dir", str(recorder / ".git"), "--work-tree", str(work_tree))
    listed = run_git(
        recorder, *options, "ls-files", "--others", "--exclude-standard", "-z", extra_env=env
    )
    names = [os.fsdecode(name) for name in listed.split(b"\0") if name]
    # Git lists a repository as one entry that ends in a slash.
    return (
        [name for name in names if not name.endswith("/")],
        sorted(name.rstrip("/") for name in names if name.endswith("/")),
    )


def inner_repositories(run_git: RunGit, recorder: Path, work_tree: Path) -> list[str]:
    """The untracked folders of *work_tree* that are repositories and are not ignored."""
    return _untracked(run_git, recorder, work_tree)[1]


def stage_inner_files(
    run_git: RunGit, recorder: Path, work_tree: Path, folders: list[str], empty_index: Path
) -> None:
    """Stage the files of the repositories *folders*, and of those inside them.

    Files that an ignore file of either repository leaves out stay out.

    Args:
        run_git: Runs git, see :class:`RunGit`.
        recorder: The repository whose index records the change.
        work_tree: The workspace that holds the folders. It is only read.
        folders: What :func:`inner_repositories` returned.
        empty_index: A path where no file exists, so that every file is listed.

    Raises:
        ValueError: Git refused a file, or there are too many repositories.
    """
    waiting = list(folders)
    done = 0
    while waiting:
        if done + len(waiting) > MAX_INNER_REPOSITORIES:
            msg = (
                f"The work holds more than {MAX_INNER_REPOSITORIES} git repositories inside the "
                f"project, for example in {name_folders(folders)}. Their files cannot all be "
                "recorded. Delete the ones the change does not need."
            )
            raise ValueError(msg)
        folder = waiting.pop()
        done += 1
        files, deeper = _untracked(
            run_git, recorder, work_tree / folder, {"GIT_INDEX_FILE": str(empty_index)}
        )
        waiting += [f"{folder}/{name}" for name in deeper]
        _stage(run_git, recorder, work_tree, [f"{folder}/{name}" for name in files])


def _stage(run_git: RunGit, recorder: Path, work_tree: Path, paths: list[str]) -> None:
    if not paths:
        return
    options = ("--git-dir", str(recorder / ".git"), "--work-tree", str(work_tree))
    # The project's own ignore files count too. Exit code 1 means it ignores none.
    ignored = set(
        run_git(
            recorder, *options, "check-ignore", "-z", "--stdin", patch=_joined(paths), ok=(0, 1)
        ).split(b"\0")
    )
    kept = [path for path in paths if os.fsencode(path) not in ignored]
    # A path behind a link is refused, so nothing outside the workspace is read.
    # --remove: a file deleted since it was listed is no error.
    run_git(
        recorder,
        *options,
        "update-index",
        "--add",
        "--remove",
        "-z",
        "--stdin",
        patch=_joined(kept),
    )


def _joined(paths: list[str]) -> bytes:
    return b"".join(os.fsencode(path) + b"\0" for path in paths)


def name_folders(folders: list[str]) -> str:
    """*folders* for a message: the first few names, and how many are left."""
    # An agent may have chosen the names.
    shown = [
        "".join(ch if ch.isprintable() else "?" for ch in name)[:120]
        for name in folders[:_MAX_NAMED]
    ]
    more = f" and {len(folders) - _MAX_NAMED} more" if len(folders) > _MAX_NAMED else ""
    return ", ".join(f"`{name}`" for name in shown) + more


def left_out_note(folders: list[str]) -> str:
    """Say that the repositories *folders* are not part of what was checked."""
    return (
        f"Not part of the check: {name_folders(folders)}. Git repositories of their own "
        "inside the project are left out."
    )
