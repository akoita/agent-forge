"""Read what past turns changed, from every checkpoint store on this computer.

A session may have worked in the user's folder, in its own worktree or in a
staged copy, and the last two are deleted once their work is accepted. Their
checkpoint stores stay, so this module reads the stores directly instead of
starting from a folder that may be gone. It never writes.
"""

from __future__ import annotations

import json
import subprocess
from dataclasses import dataclass
from typing import TYPE_CHECKING

from agent_forge.host_git import git_argv, isolated_git_env
from agent_forge.workspace_history.store import (
    Checkpoint,
    CheckpointError,
    default_checkpoint_root,
    pair_turns,
)

if TYPE_CHECKING:
    from collections.abc import Collection
    from pathlib import Path

_REFS = "refs/agentforge/"
_TIMEOUT = 60


@dataclass(frozen=True)
class ChangedTurn:
    """One turn that changed files, and the store that holds its content."""

    session_id: str
    start: Checkpoint
    end: Checkpoint
    git_dir: Path

    def patch(self) -> str:
        """The turn's change as a git patch without context lines."""
        return _git(
            self.git_dir,
            "diff-tree",
            "-r",
            "-p",
            "--unified=0",
            "--no-renames",
            "--no-ext-diff",
            "--no-textconv",
            "--no-color",
            self.start.tree,
            self.end.tree,
        )


def changed_turns(session_ids: Collection[str]) -> list[ChangedTurn]:
    """The turns of these sessions that changed files, in every store, oldest first.

    A store that cannot be read is skipped. A forked session's store holds a
    copy of its parent's history; each turn is returned once.
    """
    root = default_checkpoint_root()
    if not session_ids or not root.is_dir():
        return []
    found: dict[str, ChangedTurn] = {}
    for git_dir in sorted(root.iterdir()):
        if not (git_dir / "HEAD").is_file():
            continue
        try:
            by_session = _checkpoints(git_dir, session_ids)
        except CheckpointError:
            continue
        for session_id, checkpoints in by_session.items():
            for start, end in pair_turns(checkpoints[::-1]):
                found.setdefault(start.id, ChangedTurn(session_id, start, end, git_dir))
    return sorted(found.values(), key=lambda turn: turn.start.created_at)


def _checkpoints(git_dir: Path, session_ids: Collection[str]) -> dict[str, list[Checkpoint]]:
    """The checkpoints of *session_ids* in one store, oldest first."""
    out = _git(
        git_dir,
        "for-each-ref",
        "--sort=refname",
        "--format=%(objectname) %(tree) %(contents:body)",
        _REFS,
    )
    found: dict[str, list[Checkpoint]] = {}
    for line in out.split("\n"):
        commit, _, rest = line.partition(" ")
        tree, _, payload = rest.partition(" ")
        try:
            meta = json.loads(payload)  # one line: the store escapes line breaks
            session_id = str(meta["sessionId"])
            checkpoint = Checkpoint(
                id=commit,
                session_id=session_id,
                turn=int(meta["turn"]),
                kind=str(meta["kind"]),
                tree=tree,
                created_at=float(meta["createdAt"]),
            )
        except (ValueError, KeyError, TypeError):
            continue
        if session_id in session_ids:
            found.setdefault(session_id, []).append(checkpoint)
    return found


def _git(git_dir: Path, *args: str) -> str:
    try:
        proc = subprocess.run(  # noqa: S603 - fixed git argv, no shell
            git_argv(*args),
            cwd=git_dir,
            env=isolated_git_env({"GIT_DIR": str(git_dir)}),
            capture_output=True,
            timeout=_TIMEOUT,
            check=False,
        )
    except (OSError, subprocess.TimeoutExpired) as exc:
        raise CheckpointError(f"git {args[0]} failed: {exc}") from exc
    if proc.returncode != 0:
        raise CheckpointError(f"git {args[0]} failed: {proc.stderr.decode(errors='replace')}")
    return proc.stdout.decode("utf-8", errors="replace")
