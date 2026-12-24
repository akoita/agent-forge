"""The folders behind Studio conversations that belong to no project (ADR-061).

Every session works in a folder: the sandbox, checkpoints and session list are
built on one. Each conversation without a project gets a private folder of its
own, so it keeps the same isolation as a project and sees neither the user's
folders nor another conversation's files.
"""

from __future__ import annotations

import os
import shutil
from pathlib import Path

from agent_forge.agent.session import validate_session_id

#: Environment variable that moves the parent folder.
SCRATCH_DIR_ENV = "AGENT_FORGE_STUDIO_CONVERSATIONS_DIR"
#: What Studio calls it, in place of the folder name.
SCRATCH_NAME = "Conversations"
#: The one folder that every conversation shared before each had its own.
_SHARED_FOLDER_NAME = "no-project"


class ConversationFolderError(ValueError):
    """A conversation's files could not be moved; the message is user-facing."""


def scratch_root() -> Path:
    """Return the folder that holds one folder per conversation, without creating it.

    It stays out of ``~/.agent-forge``, which holds keys and is never mounted
    in a sandbox.
    """
    override = os.environ.get(SCRATCH_DIR_ENV, "").strip()
    if override:
        return Path(override).expanduser().resolve()
    data_home = Path(os.environ.get("XDG_DATA_HOME", "").strip() or "~/.local/share").expanduser()
    if not data_home.is_absolute():
        # The XDG specification says to ignore a relative path.
        data_home = Path.home() / ".local" / "share"
    return (data_home / "agent-forge" / "conversations").resolve()


def ensure_scratch_root() -> Path:
    """Create the parent folder, readable by this user only, and return it."""
    root = scratch_root()
    root.parent.mkdir(parents=True, exist_ok=True)
    root.mkdir(mode=0o700, exist_ok=True)
    return root


def is_scratch_root(path: str | Path) -> bool:
    """Whether *path* is the parent folder, which stands for "no project"."""
    return Path(path).resolve() == scratch_root()


def owns_folder(path: str | Path) -> bool:
    """Whether *path* is one conversation's own folder."""
    return Path(path).resolve().parent == scratch_root()


def is_conversation_folder(path: str | Path) -> bool:
    """Whether a conversation without a project works in *path*."""
    resolved = Path(path).resolve()
    return owns_folder(resolved) or resolved == scratch_root().parent / _SHARED_FOLDER_NAME


def create_folder(session_id: str) -> Path:
    """Create the private folder of the conversation *session_id*."""
    folder = ensure_scratch_root() / validate_session_id(session_id)
    folder.mkdir(mode=0o700, exist_ok=True)
    return folder


def copy_folder(source: str | Path, session_id: str) -> Path:
    """Give the conversation *session_id* its own copy of the files in *source*."""
    folder = create_folder(session_id)
    try:
        shutil.copytree(source, folder, symlinks=True, dirs_exist_ok=True)
    except (OSError, shutil.Error) as exc:
        shutil.rmtree(folder, ignore_errors=True)
        raise ConversationFolderError(f"Could not copy the conversation's files: {exc}") from exc
    # copytree gives the copy the source's mode.
    folder.chmod(0o700)
    return folder


def copy_into_project(source: str | Path, target: str | Path) -> list[str]:
    """Copy everything in *source* into the folder *target*; return the names copied.

    Nothing in *target* is ever replaced: one name in use refuses the whole copy.

    Raises:
        ConversationFolderError: A name is taken, or a file cannot be copied.
    """
    origin, destination = Path(source).resolve(), Path(target).resolve()
    items = sorted(origin.iterdir())
    taken = [item.name for item in items if os.path.lexists(destination / item.name)]
    if taken:
        shown = ", ".join(taken[:5]) + (f" and {len(taken) - 5} more" if len(taken) > 5 else "")
        raise ConversationFolderError(
            f"{destination.name} already has {shown}. Rename or remove it there, "
            "or pick another folder. Nothing was moved."
        )
    copied: list[Path] = []
    try:
        for item in items:
            place = destination / item.name
            copied.append(place)
            if item.is_dir() and not item.is_symlink():
                shutil.copytree(item, place, symlinks=True)
            else:
                shutil.copy2(item, place, follow_symlinks=False)
    except (OSError, shutil.Error) as exc:
        for place in copied:
            if place.is_dir() and not place.is_symlink():
                shutil.rmtree(place, ignore_errors=True)
            else:
                place.unlink(missing_ok=True)
        raise ConversationFolderError(
            f"Could not copy the files, so nothing was moved: {exc}"
        ) from exc
    return [item.name for item in items]
