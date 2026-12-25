"""Record what changed in a folder while commands may still be writing to it.

Git reads the folder only to name what changed. Those files are then copied by
:mod:`agent_forge.still_copy`, and git records their content from the copy.
"""

from __future__ import annotations

import os
import tempfile
from dataclasses import dataclass
from pathlib import Path
from typing import TYPE_CHECKING

from agent_forge.agent.inner_repositories import (
    InnerRepositoriesTooLargeError,
    inner_files,
    joined,
    untracked,
)
from agent_forge.observability import get_logger
from agent_forge.still_copy import copy_files

if TYPE_CHECKING:
    from agent_forge.agent.inner_repositories import RunGit

logger = get_logger("agent")

_LINK_MODE = b"160000"
"""The mode git gives an entry that links to a commit of another repository."""


@dataclass
class LiveFolder:
    """A folder to record in the index of the repository *recorder*.

    Attributes:
        run_git: Runs git, see :class:`RunGit`.
        recorder: The repository whose index records the change. No sandbox reaches it.
        folder: The folder that may still change. It is only read.
        empty_index: A path where no file exists.
    """

    run_git: RunGit
    recorder: Path
    folder: Path
    empty_index: Path

    def _git(self, work_tree: Path, *args: str, patch: bytes | None = None) -> bytes:
        options = ("--git-dir", str(self.recorder / ".git"), "--work-tree", str(work_tree))
        return self.run_git(self.recorder, *options, *args, patch=patch)

    def _changed(self) -> list[str]:
        """The recorded paths that were edited or removed, without links to repositories."""
        listed = self._git(self.folder, "ls-files", "--modified", "-z")
        if not listed:
            return []
        entries = self._git(self.folder, "ls-files", "--stage", "-z").split(b"\0")
        links = {entry.split(b"\t", 1)[1] for entry in entries if entry.startswith(_LINK_MODE)}
        names = dict.fromkeys(name for name in listed.split(b"\0") if name and name not in links)
        return [os.fsdecode(name) for name in names]

    def copy_new_files(self, target: Path) -> None:
        """Copy the files that *recorder* does not record, also those of repositories inside.

        Raises:
            InnerRepositoriesTooLargeError: The repositories inside hold too much.
            CopyLimitError: The files are too many or too large.
        """
        files, inner = untracked(self.run_git, self.recorder, self.folder)
        copy_files(self.folder, target, files + self._files_of(inner))

    def stage(self, *, with_inner: bool) -> list[str]:
        """Stage every change, and return the repositories found inside the folder.

        Args:
            with_inner: Also stage the files of those repositories, unless they are
                too large: whoever works in the folder may still delete them.

        Raises:
            CopyLimitError: The changes are too many or too large. Nothing was staged.
        """
        changed = self._changed()
        files, inner = untracked(self.run_git, self.recorder, self.folder)
        if with_inner:
            try:
                files += self._files_of(inner)
            except InnerRepositoriesTooLargeError as exc:
                logger.warning("checkpoint_without_inner_repositories", detail=str(exc))
        with tempfile.TemporaryDirectory(prefix="still-", dir=self.recorder.parent) as name:
            copy = Path(name)
            copied = copy_files(self.folder, copy, changed + files)
            there = set(copied)
            gone = [path for path in changed if path not in there]
            update = ("update-index", "-z")
            self._git(copy, *update, "--force-remove", "--stdin", patch=joined(gone))
            # --replace: a file can now stand where a folder was, or the reverse.
            self._git(copy, *update, "--add", "--replace", "--stdin", patch=joined(copied))
        return inner

    def _files_of(self, inner: list[str]) -> list[str]:
        if not inner:
            return []
        return inner_files(self.run_git, self.recorder, self.folder, inner, self.empty_index)
