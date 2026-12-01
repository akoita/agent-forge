"""Staged mode: the agent works in a scratch copy of the folder (ADR-034 §4, #340).

The copy lives outside the folder, under ``~/.agent-forge/staging/``. The
agent's edits, commands and servers run there; a change reaches the real
folder only when the user accepts its hunk.
"""

from __future__ import annotations

import hashlib
import os
import shutil
from pathlib import Path

#: Environment variable that moves the staging copies.
STAGING_DIR_ENV = "AGENT_FORGE_STAGING_DIR"
_DEFAULT_ROOT = Path.home() / ".agent-forge" / "staging"

#: Folders larger than this are not copied; staged mode is refused for them.
MAX_STAGED_BYTES = 500 * 1024 * 1024

#: Session metadata key that holds the copy's path while staged mode is on.
STAGED_DIR_KEY = "staged_dir"


class StagingError(RuntimeError):
    """The scratch copy could not be made."""


def staging_root() -> Path:
    """Return the staging root, honouring ``AGENT_FORGE_STAGING_DIR``."""
    override = os.environ.get(STAGING_DIR_ENV, "").strip()
    return Path(override).expanduser() if override else _DEFAULT_ROOT


def staging_path(folder: str | Path, session_id: str) -> Path:
    """Where the copy of *folder* for *session_id* lives."""
    digest = hashlib.sha256(f"{Path(folder).resolve()}\0{session_id}".encode()).hexdigest()[:16]
    return staging_root() / digest


def folder_size(folder: Path, limit: int) -> int:
    """Total bytes of regular files under *folder*, stopping once past *limit*."""
    total = 0
    for root, _dirs, files in os.walk(folder):
        for name in files:
            path = Path(root, name)
            try:
                if not path.is_symlink():
                    total += path.stat().st_size
            except OSError:
                continue
            if total > limit:
                return total
    return total


def create_copy(folder: str | Path, session_id: str) -> Path:
    """Make, or reuse, the scratch copy of *folder* for *session_id*.

    Raises:
        StagingError: The folder is over :data:`MAX_STAGED_BYTES` or cannot be copied.
    """
    source = Path(folder).resolve()
    target = staging_path(source, session_id)
    if target.is_dir():
        return target
    size = folder_size(source, MAX_STAGED_BYTES)
    if size > MAX_STAGED_BYTES:
        raise StagingError(
            f"The folder is over {MAX_STAGED_BYTES // (1024 * 1024)} MB, too large to stage."
            " Use live review instead."
        )
    target.parent.mkdir(parents=True, exist_ok=True)
    partial = target.with_name(target.name + ".partial")
    shutil.rmtree(partial, ignore_errors=True)
    try:
        shutil.copytree(source, partial, symlinks=True)
        partial.rename(target)
    except OSError as exc:
        shutil.rmtree(partial, ignore_errors=True)
        raise StagingError(f"Could not copy the folder: {exc}") from exc
    return target


def remove_copy(path: str | Path) -> None:
    """Delete a scratch copy, if it is under the staging root."""
    target = Path(path).resolve()
    if staging_root().resolve() in target.parents:
        shutil.rmtree(target, ignore_errors=True)
