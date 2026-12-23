"""The folder behind Studio conversations that belong to no project (ADR-061).

Every session works in a folder: the sandbox, checkpoints and session list are
built on one. A conversation without a project gets a private folder that Studio
owns, so it keeps the same isolation as a project and sees none of the user's.
"""

from __future__ import annotations

import os
from pathlib import Path

#: Environment variable that moves the folder.
SCRATCH_DIR_ENV = "AGENT_FORGE_STUDIO_SCRATCH_DIR"
#: What Studio calls it, in place of the folder name.
SCRATCH_NAME = "No project"


def scratch_root() -> Path:
    """Return the scratch folder's path, without creating it.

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
    return (data_home / "agent-forge" / "no-project").resolve()


def ensure_scratch_root() -> Path:
    """Create the scratch folder, readable by this user only, and return it."""
    root = scratch_root()
    root.parent.mkdir(parents=True, exist_ok=True)
    root.mkdir(mode=0o700, exist_ok=True)
    return root
