"""Git operations on the user's own checkout, for the Super-Agent chat.

Threads never touch the user's checkout. These operations exist so the user
can ask the Super-Agent in plain words to commit or unstage their own changes,
for example when uncommitted changes block a merge. Each call is one the user
asked for and approves; nothing here stashes, resets, or discards changes.
"""

from __future__ import annotations

import asyncio
import contextlib
import os
import subprocess
import tempfile
from dataclasses import dataclass, field
from pathlib import Path
from typing import TYPE_CHECKING

from agent_forge.host_git import safe_git_argv

if TYPE_CHECKING:
    from collections.abc import Iterator

_TIMEOUT_SECONDS = 120
_MAX_LISTED = 40


class CheckoutGitError(Exception):
    """A git operation on the user's checkout failed; the message is user-facing."""


@dataclass
class CheckoutStatus:
    """The checkout's branch and its uncommitted changes."""

    branch: str | None
    staged: list[str] = field(default_factory=list)
    unstaged: list[str] = field(default_factory=list)
    untracked: list[str] = field(default_factory=list)
    recent: list[str] = field(default_factory=list)

    def text(self) -> str:
        """Readable summary for the model."""

        def files(paths: list[str]) -> str:
            shown = ", ".join(paths[:_MAX_LISTED])
            more = len(paths) - _MAX_LISTED
            return shown + (f", and {more} more" if more > 0 else "") if paths else "none"

        lines = [
            f"Branch: {self.branch or '(detached HEAD)'}",
            f"Staged: {files(self.staged)}",
            f"Changed, not staged: {files(self.unstaged)}",
            f"Untracked: {files(self.untracked)}",
        ]
        if self.recent:
            lines += ["Recent commits:", *[f"- {line}" for line in self.recent]]
        return "\n".join(lines)


def _run(
    root: Path, *args: str, index: Path | None = None, stdin: str | None = None
) -> subprocess.CompletedProcess[str]:
    """Run git in *root*, with *index* in place of the repository's own."""
    env = None if index is None else {**os.environ, "GIT_INDEX_FILE": str(index)}
    try:
        return subprocess.run(  # noqa: S603
            # A commit the user asked for on their own checkout runs their hooks.
            safe_git_argv(root, *args, env=env, user_hooks=args[0] == "commit"),
            cwd=root,
            env=env,
            input=stdin,
            capture_output=True,
            text=True,
            timeout=_TIMEOUT_SECONDS,
            check=False,
        )
    except subprocess.TimeoutExpired as exc:
        msg = f"git {args[0]} took longer than {_TIMEOUT_SECONDS} seconds and was stopped."
        raise CheckoutGitError(msg) from exc
    except OSError as exc:
        msg = f"Could not run git: {exc}"
        raise CheckoutGitError(msg) from exc


def _check(proc: subprocess.CompletedProcess[str], what: str) -> str:
    if proc.returncode != 0:
        detail = (proc.stderr or proc.stdout).strip()
        msg = f"{what} failed: {detail}" if detail else f"{what} failed."
        raise CheckoutGitError(msg)
    return proc.stdout


def _clean_paths(root: Path, paths: list[str]) -> list[str]:
    """Keep paths that stay inside *root*; refuse the call otherwise."""
    resolved_root = root.resolve()
    cleaned: list[str] = []
    for raw in paths:
        value = raw.strip()
        if not value:
            continue
        target = (resolved_root / value).resolve()
        if target != resolved_root and resolved_root not in target.parents:
            msg = f"{value} is outside the repository."
            raise CheckoutGitError(msg)
        cleaned.append(value)
    return cleaned


def _status_sync(root: Path) -> CheckoutStatus:
    if _run(root, "rev-parse", "--is-inside-work-tree").returncode != 0:
        msg = "This folder is not a git repository."
        raise CheckoutGitError(msg)
    branch_out = _run(root, "symbolic-ref", "--quiet", "--short", "HEAD")
    branch = branch_out.stdout.strip() if branch_out.returncode == 0 else None
    raw = _check(_run(root, "status", "--porcelain=v1", "-z"), "git status")
    status = CheckoutStatus(branch=branch)
    entries = raw.split("\0")
    i = 0
    while i < len(entries):
        entry = entries[i]
        i += 1
        if len(entry) < 4:
            continue
        x, y, path = entry[0], entry[1], entry[3:]
        if x in "RC":
            i += 1  # The original path of a rename follows.
        if x == "?":
            status.untracked.append(path)
            continue
        if x not in (" ", "!"):
            status.staged.append(path)
        if y not in (" ", "!"):
            status.unstaged.append(path)
    log = _run(root, "log", "--oneline", "-5")
    if log.returncode == 0:
        status.recent = [line for line in log.stdout.splitlines() if line]
    return status


@contextlib.contextmanager
def _private_index(root: Path) -> Iterator[Path]:
    """A copy of the repository's index, outside the project.

    A command of a session in this folder can change the real one at any time,
    also between our check of what is staged and the commit.
    """
    asked = _run(root, "rev-parse", "--git-path", "index")
    place = root / _check(asked, "Locating the index").removesuffix("\n")
    with tempfile.TemporaryDirectory(prefix="agent-forge-index-") as folder:
        copy = Path(folder) / "index"
        try:
            handle = os.open(place, os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK)
        except FileNotFoundError:
            pass  # nothing was ever staged
        except OSError as exc:
            msg = f"Could not read the repository's index: {exc}"
            raise CheckoutGitError(msg) from exc
        else:
            with os.fdopen(handle, "rb") as source:
                copy.write_bytes(source.read())
        yield copy


def _names(proc: subprocess.CompletedProcess[str], what: str) -> list[str]:
    return [name for name in _check(proc, what).split("\0") if name]


def _take_commit_into_index(root: Path) -> None:
    """Make the repository's own index hold the files of the new commit."""
    files = _names(
        _run(root, "diff-tree", "--root", "-m", "--first-parent", "--no-commit-id",
             "--name-only", "--no-renames", "-r", "-z", "HEAD"),
        "git diff-tree",
    )  # fmt: skip
    # Files a merge left open are settled by its commit, changed or not.
    for entry in _names(_run(root, "ls-files", "--unmerged", "-z"), "git ls-files"):
        files.append(entry.partition("\t")[2])
    if files:
        reset = _run(
            root,
            "--literal-pathspecs",
            "reset",
            "--quiet",
            "--pathspec-from-file=-",
            "--pathspec-file-nul",
            stdin="\0".join(dict.fromkeys(files)),
        )
        _check(reset, "The commit was made, but updating what is staged")


def _commit_sync(root: Path, message: str, paths: list[str], include_all: bool) -> str:
    if not message.strip():
        msg = "A commit message is required."
        raise CheckoutGitError(msg)
    status = _status_sync(root)
    if status.branch is None:
        msg = "No branch is checked out (detached HEAD), so there is nothing to commit on."
        raise CheckoutGitError(msg)
    to_stage = _clean_paths(root, paths)
    with _private_index(root) as index:
        if include_all:
            added = _run(root, "add", "--update", "--", ".", index=index)
            _check(added, "Staging changed files")
        if to_stage:
            # Each path is a file's name, also where git could read it as a pattern.
            named = [f":(literal){path}" for path in to_stage]
            added = _run(root, "add", "--", *named, index=index)
            _check(added, "Staging " + ", ".join(to_stage))
        staged = _run(root, "diff", "--cached", "--name-only", index=index)
        files = [line for line in _check(staged, "git diff").splitlines() if line]
        if not files:
            msg = "Nothing is staged, so there is nothing to commit."
            raise CheckoutGitError(msg)
        _check(_run(root, "commit", "-m", message.strip(), index=index), "git commit")
    _take_commit_into_index(root)
    head = _check(_run(root, "log", "--oneline", "-1"), "git log").strip()
    shown = ", ".join(files[:_MAX_LISTED])
    if len(files) > _MAX_LISTED:
        shown += f", and {len(files) - _MAX_LISTED} more"
    return f"Committed on {status.branch}: {head}\nFiles: {shown}"


def _unstage_sync(root: Path, paths: list[str]) -> str:
    cleaned = _clean_paths(root, paths)
    has_head = _run(root, "rev-parse", "--verify", "--quiet", "HEAD").returncode == 0
    if has_head:
        args = ["restore", "--staged", "--", *(cleaned or ["."])]
    else:
        args = ["rm", "--cached", "--force", "-r", "--quiet", "--", *(cleaned or ["."])]
    _check(_run(root, "--literal-pathspecs", *args), "Unstaging")
    left = _status_sync(root)
    return (
        "Unstaged. The changes stay in your files.\n"
        f"Still staged: {', '.join(left.staged) or 'none'}"
    )


async def checkout_status(root: str | Path) -> CheckoutStatus:
    """Read the branch and uncommitted changes of the checkout at *root*."""
    return await asyncio.to_thread(_status_sync, Path(root))


async def commit_checkout(
    root: str | Path, message: str, *, paths: list[str] | None = None, include_all: bool = False
) -> str:
    """Commit on the checked-out branch, with the user's git identity and hooks.

    Args:
        root: The user's repository.
        message: Commit message.
        paths: Files to stage first, relative to *root*.
        include_all: Stage every change to tracked files first (``git add --update``).

    Returns:
        A summary naming the new commit and its files.
    """
    return await asyncio.to_thread(_commit_sync, Path(root), message, paths or [], include_all)


async def unstage_checkout(root: str | Path, paths: list[str] | None = None) -> str:
    """Unstage *paths* (default: everything); the changes stay in the files."""
    return await asyncio.to_thread(_unstage_sync, Path(root), paths or [])


__all__ = [
    "CheckoutGitError",
    "CheckoutStatus",
    "checkout_status",
    "commit_checkout",
    "unstage_checkout",
]
