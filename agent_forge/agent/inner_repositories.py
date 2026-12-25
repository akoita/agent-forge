"""Record the files of git repositories that sit untracked inside a workspace.

``git add`` records such a folder as a link to its commit, without its files,
or stops when it has no commit. Here its files are staged one by one as plain
files. The inner ``.git`` is never read, changed or deleted, and git never runs
with it as its repository.
"""

from __future__ import annotations

import contextlib
import os
from typing import TYPE_CHECKING, Final, Protocol

if TYPE_CHECKING:
    from pathlib import Path

MAX_INNER_REPOSITORIES: Final = 200
"""Most repositories whose files are recorded in one change."""

MAX_INNER_FILES: Final = 10_000
MAX_INNER_BYTES: Final = 50 * 1024 * 1024
"""Most files and bytes of such repositories in one change."""

_MAX_NAMED: Final = 5


class InnerRepositoriesTooLargeError(ValueError):
    """The repositories inside the workspace hold more than one change can record."""

    def __init__(self, folders: list[str]) -> None:
        """Name *folders* and say what to do."""
        super().__init__(
            f"The work holds git repositories inside the project, in {name_folders(folders)}, "
            f"that are too large to record: more than {MAX_INNER_REPOSITORIES} repositories, "
            f"{MAX_INNER_FILES} files or {MAX_INNER_BYTES // 1024**2} MB. Delete what the change "
            "does not need, or add it to the project's ignore file."
        )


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


def untracked(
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
    return untracked(run_git, recorder, work_tree)[1]


def inner_files(
    run_git: RunGit, recorder: Path, work_tree: Path, folders: list[str], empty_index: Path
) -> list[str]:
    """The files of the repositories *folders*, and of those inside them.

    Files that an ignore file of either repository leaves out are not listed.

    Args:
        run_git: Runs git, see :class:`RunGit`.
        recorder: The repository whose index records the change.
        work_tree: The workspace that holds the folders. It is only read.
        folders: What :func:`inner_repositories` returned.
        empty_index: A path where no file exists, so that every file is listed.

    Raises:
        InnerRepositoriesTooLargeError: They hold too much.
    """
    waiting = list(folders)
    paths: list[str] = []
    done = 0
    while waiting:
        if done + len(waiting) > MAX_INNER_REPOSITORIES:
            raise InnerRepositoriesTooLargeError(folders)
        folder = waiting.pop()
        done += 1
        files, deeper = untracked(
            run_git, recorder, work_tree / folder, {"GIT_INDEX_FILE": str(empty_index)}
        )
        waiting += [f"{folder}/{name}" for name in deeper]
        paths += [f"{folder}/{name}" for name in files]
    kept = _not_ignored(run_git, recorder, work_tree, paths)
    if len(kept) > MAX_INNER_FILES or _total_bytes(work_tree, kept) > MAX_INNER_BYTES:
        raise InnerRepositoriesTooLargeError(folders)
    return kept


def stage_inner_files(
    run_git: RunGit, recorder: Path, work_tree: Path, folders: list[str], empty_index: Path
) -> None:
    """Stage what :func:`inner_files` lists, with the same arguments.

    Raises:
        InnerRepositoriesTooLargeError: They hold too much. Nothing was staged.
        ValueError: Git refused a file.
    """
    _stage(
        run_git,
        recorder,
        work_tree,
        inner_files(run_git, recorder, work_tree, folders, empty_index),
    )


def _total_bytes(work_tree: Path, paths: list[str]) -> int:
    total = 0
    for path in paths:
        # A file deleted since it was listed counts for nothing.
        with contextlib.suppress(OSError):
            total += os.lstat(work_tree / path).st_size
    return total


def _not_ignored(run_git: RunGit, recorder: Path, work_tree: Path, paths: list[str]) -> list[str]:
    """*paths* without those the project's own ignore files leave out."""
    if not paths:
        return []
    options = ("--git-dir", str(recorder / ".git"), "--work-tree", str(work_tree))
    # Exit code 1 means that it ignores none.
    ignored = set(
        run_git(
            recorder, *options, "check-ignore", "-z", "--stdin", patch=joined(paths), ok=(0, 1)
        ).split(b"\0")
    )
    return [path for path in paths if os.fsencode(path) not in ignored]


def _stage(run_git: RunGit, recorder: Path, work_tree: Path, paths: list[str]) -> None:
    options = ("--git-dir", str(recorder / ".git"), "--work-tree", str(work_tree))
    # A path behind a link is refused.
    # --remove: a file deleted since it was listed is no error.
    add = ("update-index", "--add", "--remove", "-z", "--stdin")
    run_git(recorder, *options, *add, patch=joined(paths))


def joined(paths: list[str]) -> bytes:
    return b"".join(os.fsencode(path) + b"\0" for path in paths)


def name_folders(folders: list[str]) -> str:
    """*folders* for a message: the first few names, and how many are left."""
    # An agent may have chosen the names, and the message can end up in Markdown.
    shown = [
        "".join(ch if ch.isprintable() else "?" for ch in name).replace("`", "'")[:120]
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
