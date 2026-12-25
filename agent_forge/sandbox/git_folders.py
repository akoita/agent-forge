"""Show a prepared ``.git`` folder inside folders of the workspace.

The project may be a folder that holds several repositories. A thread works on
a copy of it that has no git data of theirs, so commands that ask git about one
of those repositories fail. ``SandboxConfig.git_folders`` names, for each such
folder, a git folder made for this sandbox alone. A backend with mounts shows
it at ``<folder>/.git``.

The mount needs an empty folder in the workspace. A sandbox can change the
workspace, so that folder is made by walking one folder handle at a time and
following no link. A name that is a link, a file or missing by then is left
out; the backend's own check of the finished mounts judges the rest.
"""

from __future__ import annotations

import contextlib
import os
from typing import TYPE_CHECKING

from agent_forge.observability import get_logger

if TYPE_CHECKING:
    from collections.abc import Mapping

logger = get_logger("sandbox")


def is_folder_name(name: str) -> bool:
    """Whether *name* is a plain relative path below the workspace, safe to show."""
    parts = name.split("/")
    return name.isprintable() and not any(part in ("", ".", "..", ".git") for part in parts)


def _make_mountpoint(root: str, name: str) -> bool:
    """Make sure ``<root>/<name>/.git`` is a real folder; follow no link."""
    if not is_folder_name(name) or os.open not in os.supports_dir_fd:
        return False
    folder = os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW
    try:
        handle = os.open(root, folder)
        try:
            for part in name.split("/"):
                following = os.open(part, folder, dir_fd=handle)
                os.close(handle)
                handle = following
            with contextlib.suppress(FileExistsError):
                os.mkdir(".git", 0o755, dir_fd=handle)
            os.close(os.open(".git", folder, dir_fd=handle))
        finally:
            os.close(handle)
    except OSError:
        return False
    return True


def ready_git_folders(workspace: str, git_folders: Mapping[str, str]) -> list[tuple[str, str]]:
    """Return ``(name, git folder)`` for each folder that can be shown now.

    Args:
        workspace: The workspace on the host, with every link resolved.
        git_folders: ``SandboxConfig.git_folders``.
    """
    ready: list[tuple[str, str]] = []
    for name, source in git_folders.items():
        if _make_mountpoint(workspace, name):
            ready.append((name, source))
        else:
            logger.info("sandbox_git_folder_left_out", folder=ascii(name))
    return ready


__all__ = ["is_folder_name", "ready_git_folders"]
