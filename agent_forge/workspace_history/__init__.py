"""Undo history of a session's folder: checkpoints, rewind and hunk review (ADR-034).

Every interface shares this package. Studio shows it as buttons and the
terminal chat as slash commands.
"""

from agent_forge.workspace_history.session import (
    REWIND_SCOPES,
    RewindResult,
    UndoResult,
    WorkspaceHistory,
)
from agent_forge.workspace_history.store import (
    Checkpoint,
    CheckpointError,
    CheckpointStore,
    git_available,
)

__all__ = [
    "REWIND_SCOPES",
    "Checkpoint",
    "CheckpointError",
    "CheckpointStore",
    "RewindResult",
    "UndoResult",
    "WorkspaceHistory",
    "git_available",
]
