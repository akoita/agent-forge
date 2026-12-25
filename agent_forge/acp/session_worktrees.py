"""Sessions that work in their own git worktree, side by side (#345).

A session started with ``_meta.agentForge.worktree: true`` gets a branch
``agent-forge/session/<id>`` checked out in a worktree outside the user's
folder. Its turns, checkpoints and sandbox use that worktree, so several
sessions can edit one repository at once. ``_agentforge/session/merge``
commits the session's changes on its branch and merges the branch into the
branch the user has checked out. The user's uncommitted changes are never
stashed or rewritten: a merge that would touch them waits.
"""

from __future__ import annotations

import asyncio
from dataclasses import dataclass
from pathlib import Path
from typing import Any

from agent_forge.orchestration.worktree import (
    GENERATED_PATHSPEC_EXCLUDES,
    WorktreeError,
    WorktreeManager,
    _git,
    _git_raw,
    is_git_repo,
    refuse_new_links,
)

#: Session metadata key holding the worktree: path, branch and base revision.
WORKTREE_KEY = "worktree"
#: Branch prefix for session worktrees.
SESSION_BRANCH_PREFIX = "agent-forge/session"

MERGE_METHOD = "_agentforge/session/merge"


class SessionWorktreeError(RuntimeError):
    """A session worktree could not be created or merged."""


@dataclass(frozen=True)
class SessionWorktree:
    """Where a session works and what its branch started from."""

    path: str
    branch: str
    base_revision: str

    def to_meta(self) -> dict[str, str]:
        """The form kept in session metadata."""
        return {"path": self.path, "branch": self.branch, "base_revision": self.base_revision}

    @classmethod
    def from_meta(cls, raw: Any) -> SessionWorktree | None:
        """Read the metadata form back, or ``None`` when absent or damaged."""
        if not isinstance(raw, dict):
            return None
        path, branch = raw.get("path"), raw.get("branch")
        if not isinstance(path, str) or not isinstance(branch, str) or not path or not branch:
            return None
        return cls(path=path, branch=branch, base_revision=str(raw.get("base_revision") or ""))


def _manager(folder: str) -> WorktreeManager:
    return WorktreeManager(folder, branch_prefix=SESSION_BRANCH_PREFIX)


def _has_commit(folder: str) -> bool:
    return _git_raw(Path(folder), "rev-parse", "--verify", "-q", "HEAD").returncode == 0


async def create_session_worktree(folder: str, session_id: str) -> SessionWorktree:
    """Check out a new branch for *session_id* in a worktree of *folder*'s repository.

    Raises:
        SessionWorktreeError: *folder* is not a git repository with a commit.
    """
    if not is_git_repo(folder) or not await asyncio.to_thread(_has_commit, folder):
        raise SessionWorktreeError(
            "A session in its own worktree needs a git repository with at least one commit."
        )
    try:
        manager = await asyncio.to_thread(_manager, folder)
        lease = await manager.create(session_id)
    except WorktreeError as exc:
        raise SessionWorktreeError(str(exc)) from exc
    return SessionWorktree(
        path=str(lease.worktree_path), branch=lease.branch, base_revision=lease.base_revision
    )


def _commit_all(worktree: Path, message: str) -> bool:
    """Commit every change in *worktree*; return whether there was one."""
    _git(worktree, "add", "-A", "--", ".", *GENERATED_PATHSPEC_EXCLUDES)
    refuse_new_links(worktree)
    if _git_raw(worktree, "diff", "--cached", "--quiet").returncode == 0:
        return False
    _git(
        worktree,
        "-c",
        "user.name=Agent Forge",
        "-c",
        "user.email=agent-forge@local",
        "commit",
        "--no-verify",
        "-m",
        message,
    )
    return True


async def merge_session_worktree(
    folder: str, worktree: SessionWorktree, title: str
) -> dict[str, Any]:
    """Commit the session's work on its branch and merge it into the checked-out branch.

    Args:
        folder: The user's folder (the repository the worktree belongs to).
        worktree: The session's worktree.
        title: The session title, for the commit message.

    Returns:
        ``status`` (``merged``, ``no_changes``, ``dirty``, ``conflict`` or
        ``error``), ``targetBranch``, ``detail``, ``files`` and, once merged,
        ``revision``. After ``merged`` or ``no_changes`` the worktree and its
        branch are gone and the session works in *folder*.
    """
    path = Path(worktree.path)
    if path.is_dir():
        try:
            await asyncio.to_thread(_commit_all, path, f"agent-forge: {title or 'session'}")
        except WorktreeError as exc:
            return {"status": "error", "targetBranch": "", "detail": str(exc), "files": []}
    manager = await asyncio.to_thread(_manager, folder)
    result = await manager.integrate_branch(worktree.branch, run_id=title or worktree.branch)
    return {
        "status": result.status,
        "targetBranch": result.target_branch,
        "detail": result.detail,
        "files": list(result.conflicted_files),
        "revision": result.merged_revision,
    }


async def remove_session_worktree(folder: str, worktree: SessionWorktree) -> None:
    """Delete the session's worktree and branch, dropping its unmerged work."""
    manager = await asyncio.to_thread(_manager, folder)
    await manager.remove_branch(worktree.branch)
