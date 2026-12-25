"""Start threads from the user's files as they are now, not only from the last commit.

A thread works in its own git worktree. When the user's checkout has
uncommitted edits, such as an earlier thread's work applied to their files,
a worktree made from ``HEAD`` misses them: the thread works from stale code
and clashes when it lands (#633).

:func:`snapshot_checkout` records the checkout's current files as a commit on
top of ``HEAD``. It uses a temporary index, so the user's files, index and
stash stay untouched. The thread starts from that commit and its change is
measured from it, so its diff holds only its own work.

:func:`rebase_onto_head` moves such a thread's change onto ``HEAD`` again, for
a merge or a pull request, which must not carry the user's uncommitted edits.
"""

from __future__ import annotations

import os
import subprocess
import tempfile
from pathlib import Path

from agent_forge.host_git import safe_git_argv

#: Refs that keep a thread's starting snapshot reachable while the thread lives.
SNAPSHOT_REF = "refs/agent-forge/tickets/{ticket_id}/start"

#: Ticket metadata key holding the snapshot commit a thread started from.
START_SNAPSHOT_KEY = "start_snapshot"

#: Above this many changed paths, the thread starts from ``HEAD`` as before.
_MAX_CHANGED_PATHS = 5_000

_IDENTITY = (
    "-c",
    "user.name=Agent Forge",
    "-c",
    "user.email=agent-forge@localhost",
)


class SnapshotError(Exception):
    """A snapshot or rebase could not be made; the message is user-facing."""


def _git(
    root: Path, *args: str, env: dict[str, str] | None = None, timeout: int = 120
) -> subprocess.CompletedProcess[str]:
    full_env = {**os.environ, **env} if env else None
    return subprocess.run(  # noqa: S603
        safe_git_argv(root, *args, env=full_env),
        cwd=root,
        env=full_env,
        capture_output=True,
        text=True,
        timeout=timeout,
        check=False,
    )


def snapshot_checkout(root: Path) -> str | None:
    """Commit the checkout's current files on top of ``HEAD``, without touching them.

    Tracked edits, staged or not, and untracked files that ``.gitignore``
    does not exclude are included.

    Returns:
        The snapshot commit, or ``None`` when the checkout has no uncommitted
        changes, is not a git repository with a commit, or has too many changes.
    """
    head = _git(root, "rev-parse", "--verify", "--quiet", "HEAD^{commit}")
    if head.returncode != 0:
        return None
    status = _git(root, "status", "--porcelain=v1", "-z", "--untracked-files=all")
    if status.returncode != 0:
        return None
    entries = [e for e in status.stdout.split("\0") if e]
    if not entries or len(entries) > _MAX_CHANGED_PATHS:
        return None
    head_sha = head.stdout.strip()
    with tempfile.TemporaryDirectory(prefix="agent-forge-snapshot-") as tmp:
        env = {"GIT_INDEX_FILE": str(Path(tmp) / "index")}
        steps = (
            ("read-tree", head_sha),
            ("add", "-A", "--", "."),
        )
        for step in steps:
            if _git(root, *step, env=env).returncode != 0:
                return None
        tree = _git(root, "write-tree", env=env)
        if tree.returncode != 0:
            return None
    tree_sha = tree.stdout.strip()
    head_tree = _git(root, "rev-parse", f"{head_sha}^{{tree}}").stdout.strip()
    if tree_sha == head_tree:
        return None
    commit = _git(
        root,
        *_IDENTITY,
        "commit-tree",
        tree_sha,
        "-p",
        head_sha,
        "-m",
        "Your uncommitted files when the thread started",
    )
    if commit.returncode != 0:
        return None
    return commit.stdout.strip()


def keep_snapshot(root: Path, ticket_id: str, snapshot: str) -> None:
    """Keep *snapshot* reachable under the thread's private ref."""
    _git(root, "update-ref", SNAPSHOT_REF.format(ticket_id=ticket_id), snapshot)


def rebase_onto_head(root: Path, snapshot: str, branch: str) -> str:
    """Replay a thread's change (*snapshot*..*branch*) onto ``HEAD`` and move *branch* there.

    Nothing in the user's folder or index changes. The new commit has ``HEAD``
    as its only parent, so a merge or pull request carries only the thread's
    work.

    Returns:
        The new tip of *branch*.

    Raises:
        SnapshotError: The thread's change depends on uncommitted edits that
            ``HEAD`` does not have, or git cannot replay it.
    """
    ref = f"refs/heads/{branch}"
    head = _git(root, "rev-parse", "--verify", "HEAD^{commit}")
    tip = _git(root, "rev-parse", "--verify", f"{ref}^{{commit}}")
    if head.returncode != 0 or tip.returncode != 0:
        raise SnapshotError("The thread's branch or your current branch could not be read.")
    head_sha, tip_sha = head.stdout.strip(), tip.stdout.strip()
    merged = _git(
        root,
        "merge-tree",
        "--write-tree",
        "--no-messages",
        f"--merge-base={snapshot}",
        head_sha,
        tip_sha,
    )
    if merged.returncode != 0:
        raise SnapshotError(
            "This thread started from your uncommitted edits, and its change does not fit "
            "your last commit without them. Apply it to your files instead, or commit your "
            "edits first and try again."
        )
    tree_sha = merged.stdout.splitlines()[0].strip()
    message = _git(root, "log", "-1", "--format=%B", tip_sha).stdout.strip() or "Thread change"
    commit = _git(root, *_IDENTITY, "commit-tree", tree_sha, "-p", head_sha, "-m", message)
    if commit.returncode != 0:
        raise SnapshotError("Could not rebuild the thread's commit on your current branch.")
    new_tip = commit.stdout.strip()
    if _git(root, "update-ref", ref, new_tip, tip_sha).returncode != 0:
        raise SnapshotError("Could not move the thread's branch onto your current branch.")
    return new_tip


__all__ = [
    "SNAPSHOT_REF",
    "START_SNAPSHOT_KEY",
    "SnapshotError",
    "keep_snapshot",
    "rebase_onto_head",
    "snapshot_checkout",
]
