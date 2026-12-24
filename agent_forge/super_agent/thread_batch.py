"""Combine the changes of several finished threads, then write them to the user's files at once.

The changes are merged one after the other in a temporary staging directory
that holds only the files they touch. The user's folder is written once, at the
end, and only when it still looks as it did when the plan was made. A thread
whose lines clash is left out, so the others still land.
"""

from __future__ import annotations

import tempfile
from dataclasses import dataclass, field
from pathlib import Path

from agent_forge.contained_files import UnsafePathError, file_mode, read_file, write_file
from agent_forge.super_agent.checkout_snapshot import snapshot_checkout
from agent_forge.super_agent.thread_apply import (
    ApplyError,
    _changed,
    _check_rel,
    _commit_tree,
    _git,
    _write,
    apply_change,
)


@dataclass(frozen=True)
class ThreadChange:
    """One thread's change, between two revisions."""

    ticket_id: str
    old_rev: str
    new_rev: str


@dataclass
class BatchPlan:
    """What applying several threads would write. Nothing is written yet."""

    fits: dict[str, list[str]] = field(default_factory=dict)
    """Thread id to the files it touches, for the threads that merge cleanly."""
    clashes: dict[str, list[str]] = field(default_factory=dict)
    """Thread id to the files whose lines clash with yours or an earlier thread's."""
    before: dict[str, bytes | None] = field(default_factory=dict)
    """The files to write, as the user has them now; ``None`` when absent."""
    after: dict[str, bytes | None] = field(default_factory=dict)
    """The same files with every fitting thread merged in."""
    executable: dict[str, bool] = field(default_factory=dict)


class FilesChangedError(ApplyError):
    """The user's files changed after the plan was made, so it was not written."""


def _read(root: Path, rel: str) -> bytes | None:
    try:
        return read_file(root, rel)
    except (FileNotFoundError, NotADirectoryError, UnsafePathError):
        return None


def _file_in_the_way(folder: Path, rel: str) -> bool:
    """Whether a parent directory of *rel* is a file in the user's folder."""
    parents = [folder / p for p in Path(rel).parents if p != Path()]
    return any(p.exists() and not p.is_dir() for p in parents)


def _stage(folder: Path, staging: Path, rel: str) -> None:
    """Copy the user's version of *rel* into the staging directory."""
    _check_rel(rel)
    try:
        data = read_file(folder, rel)
    except (FileNotFoundError, NotADirectoryError):
        return
    except UnsafePathError:
        # A link or a folder. A folder in its place makes the merge report a clash.
        (staging / rel).mkdir(parents=True, exist_ok=True)
        return
    write_file(staging, rel, data, mode=file_mode(folder, rel))


def plan_batch(folder: Path, changes: list[ThreadChange], *, git_cwd: Path) -> BatchPlan:
    """Merge *changes* in order on top of the user's files, without writing to *folder*.

    Raises:
        ApplyError: A change could not be read, or names a path outside the folder.
    """
    plan = BatchPlan()
    with tempfile.TemporaryDirectory(prefix="af-batch-") as tmp:
        staging = Path(tmp)
        staged: set[str] = set()
        for change in changes:
            paths = _changed(git_cwd, None, change.old_rev, change.new_rev)
            blocked = [p for p in paths if _file_in_the_way(folder, p)]
            if blocked:
                plan.clashes[change.ticket_id] = blocked
                continue
            for rel in paths:
                if rel not in staged:
                    _stage(folder, staging, rel)
                    staged.add(rel)
            result = apply_change(staging, change.old_rev, change.new_rev, git_cwd=git_cwd)
            if result.conflicts:
                plan.clashes[change.ticket_id] = result.conflicts
            else:
                plan.fits[change.ticket_id] = result.applied + result.unchanged
        for rel in sorted({p for paths in plan.fits.values() for p in paths}):
            before, after = _read(folder, rel), _read(staging, rel)
            if before == after:
                continue
            plan.before[rel], plan.after[rel] = before, after
            if after is not None:
                plan.executable[rel] = bool((staging / rel).stat().st_mode & 0o111)
    return plan


def write_plan(folder: Path, plan: BatchPlan) -> None:
    """Write the combined files to *folder*, all or none.

    Raises:
        FilesChangedError: A file to write changed since the plan was made.
        ApplyError: A file could not be written; the earlier ones were put back.
    """
    for rel in plan.before:
        _check_rel(rel)
    moved = [rel for rel, data in plan.before.items() if _read(folder, rel) != data]
    if moved:
        raise FilesChangedError(
            f"{', '.join(moved[:4])} changed while the threads were being combined. "
            "Nothing was written. Apply again to use your latest files."
        )
    done: list[str] = []
    # Removals first, so a thread can turn a file into a directory.
    order = sorted(plan.after, key=lambda rel: plan.after[rel] is not None)
    try:
        for rel in order:
            _write(folder, rel, plan.after[rel], executable=plan.executable.get(rel, False))
            done.append(rel)
    except OSError as exc:
        for rel in reversed(done):
            _write(folder, rel, plan.before[rel], executable=False)
        raise ApplyError(f"Could not write your files, so nothing was applied: {exc}") from exc


def record_plan(root: Path, plan: BatchPlan) -> tuple[str, str]:
    """Commit the user's files before and after the plan, outside every branch.

    The first commit holds the whole folder as it is now, the second the same
    folder with the threads in. The user's index and branches are not touched.
    """
    head = _git(root, None, "rev-parse", "--verify", "HEAD^{commit}")
    if head.returncode != 0:
        raise ApplyError("This repository has no commit yet. Commit once, then apply.")
    parent = snapshot_checkout(root) or head.stdout.decode().strip()
    before = _commit_tree(root, None, parent, plan.before, "Your files before the threads")
    after = _commit_tree(
        root, None, before, plan.after, "Your files with the threads", modes=plan.executable
    )
    return before, after


def patch_from_head(root: Path, revision: str) -> str:
    """The binary patch from ``HEAD`` to *revision*, to check it in a clean copy."""
    proc = _git(root, None, "diff", "--binary", "--no-ext-diff", "--no-textconv", "HEAD", revision)
    if proc.returncode != 0:
        raise ApplyError("Could not prepare the combined change for its check.")
    return proc.stdout.decode(errors="surrogateescape")


def tree_of(root: Path, revision: str) -> str:
    """The tree id of *revision*, or ``""``."""
    proc = _git(root, None, "rev-parse", "--verify", "--quiet", f"{revision}^{{tree}}")
    return proc.stdout.decode().strip() if proc.returncode == 0 else ""


__all__ = [
    "BatchPlan",
    "FilesChangedError",
    "ThreadChange",
    "patch_from_head",
    "plan_batch",
    "record_plan",
    "tree_of",
    "write_plan",
]
