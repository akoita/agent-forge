"""Tell whether a folder's branch is behind its remote, and bring it up to date.

``git status`` compares with the last fetch, so a folder nobody fetched for
weeks still reads "up to date". Work that starts there is written for old code.
:func:`check_branch` asks the remote first, for the current branch only.

The check runs without the user asking, so it is stricter than a ``git fetch``
they type themselves:

* It never prompts: a remote that wants a sign-in is reported, not waited for.
* It is stopped after a time limit.
* It runs no hooks, and refuses when the repository's own config names a
  program that fetching would run. That config arrives with a downloaded folder.
* It moves the remote-tracking ref, as any fetch does, and nothing else.

Only :func:`update_branch` changes the user's files, by a fast-forward.
"""

from __future__ import annotations

import contextlib
import os
import re
import signal
import subprocess
from dataclasses import dataclass, replace
from typing import TYPE_CHECKING, Literal

from agent_forge.host_git import safe_git_argv

if TYPE_CHECKING:
    from pathlib import Path

#: How long the unasked check waits for the remote.
CHECK_TIMEOUT_SECONDS = 20
#: How long an update the user asked for may take.
UPDATE_TIMEOUT_SECONDS = 300

Problem = Literal["", "offline", "sign_in", "timeout", "own_programs", "missing", "failed"]

#: Settings that make a fetch run a program. In the user's own config they are
#: the user's choice; in the repository's config they may be someone else's.
_PROGRAM_KEYS = (
    r"^(core\.(sshcommand|askpass|gitproxy|alternaterefscommand)"
    r"|credential\.(.*\.)?helper"
    r"|remote\..*\.(uploadpack|vcs)"
    r"|protocol\.(.*\.)?allow)$"  # allows ext:: addresses, which are commands
)
_REPOSITORY_SCOPES = frozenset({"local", "worktree"})

_QUIET_FETCH = (
    "-c",
    f"core.hooksPath={os.devnull}",
    "-c",
    "gc.auto=0",
    "-c",
    "maintenance.auto=false",
)

_SIGN_IN_RE = re.compile(
    r"could not read (username|password)|terminal prompts disabled|authentication failed"
    r"|permission denied|host key verification failed|access denied|error: 40[13]"
    r"|repository .*not found",
    re.IGNORECASE,
)
_OFFLINE_RE = re.compile(
    r"could not resolve|couldn't connect|failed to connect|connection (refused|timed out|reset)"
    r"|network is unreachable|no route to host|operation timed out"
    r"|temporary failure in name resolution",
    re.IGNORECASE,
)

_PROBLEM_TEXT: dict[str, str] = {
    "offline": "it could not be reached",
    "sign_in": "it asks you to sign in. Run git fetch in a terminal once",
    "timeout": "it did not answer in time",
    "own_programs": (
        "this repository's own git settings run a program to reach it. "
        "Run git fetch yourself if you trust them"
    ),
    "failed": "git fetch failed",
}


class UpdateError(RuntimeError):
    """The branch could not be brought up to date; the message is user-facing."""


@dataclass(frozen=True)
class BranchFreshness:
    """The current branch compared with the remote branch it follows.

    ``remote`` is empty when there is nothing to compare with: no repository,
    no branch checked out, or a branch that follows no remote.
    """

    branch: str = ""
    #: The remote's name, such as ``origin``.
    remote: str = ""
    #: The branch's full ref on the remote.
    remote_ref: str = ""
    #: The remote-tracking ref that holds what the last fetch saw.
    tracking: str = ""
    behind: int = 0
    ahead: int = 0
    #: The commit checked out, and the remote's newest one that is known.
    head: str = ""
    newest: str = ""
    #: Why the remote could not be asked; the counts are then from the last fetch.
    problem: Problem = ""

    @property
    def upstream(self) -> str:
        """The followed branch as people write it, such as ``origin/main``."""
        return self.tracking.removeprefix("refs/remotes/")

    @property
    def can_update(self) -> bool:
        """Whether a fast-forward brings the branch up to date."""
        return self.behind > 0 and self.ahead == 0

    def sentence(self) -> str:
        """What the user should know, or ``""`` when there is nothing to say."""
        if self.behind:
            text = f"Your {self.branch} is {_commits(self.behind)} behind {self.upstream}"
            return (
                f"{text} and has {_commits(self.ahead)} of its own." if self.ahead else f"{text}."
            )
        reason = _PROBLEM_TEXT.get(self.problem)
        if reason:
            return f"Could not check {self.remote} for newer commits: {reason}."
        return ""


def _commits(count: int) -> str:
    return f"{count} commit{'' if count == 1 else 's'}"


def _git(root: Path, *args: str) -> subprocess.CompletedProcess[str]:
    return subprocess.run(  # noqa: S603
        safe_git_argv(root, *args),
        cwd=root,
        capture_output=True,
        text=True,
        errors="replace",
        env={**os.environ, "LC_ALL": "C"},
        check=False,
    )


def _out(root: Path, *args: str) -> str:
    proc = _git(root, *args)
    return proc.stdout.strip() if proc.returncode == 0 else ""


def _followed(root: Path) -> BranchFreshness:
    """The current branch and the remote branch it follows, without counts."""
    branch = _out(root, "symbolic-ref", "--quiet", "--short", "HEAD")
    if not branch:
        return BranchFreshness()
    found = _out(
        root,
        "for-each-ref",
        "--format=%(upstream)%09%(upstream:remotename)%09%(upstream:remoteref)",
        f"refs/heads/{branch}",
    ).split("\t")
    if len(found) == 3 and found[0].startswith("refs/remotes/") and found[1] and found[2]:
        tracking, remote, remote_ref = found
    elif len(found) == 3 and found[0]:
        return BranchFreshness(branch=branch)  # follows a local branch
    elif _out(root, "remote", "get-url", "origin"):
        # Nothing set: the branch of the same name on origin is the one a push goes to.
        tracking, remote, remote_ref = (
            f"refs/remotes/origin/{branch}",
            "origin",
            f"refs/heads/{branch}",
        )
    else:
        return BranchFreshness(branch=branch)
    return BranchFreshness(branch=branch, remote=remote, remote_ref=remote_ref, tracking=tracking)


def _counted(root: Path, found: BranchFreshness) -> BranchFreshness:
    """*found* with how far apart the two branches are, as of the last fetch."""
    head = _out(root, "rev-parse", "--verify", "--quiet", "HEAD^{commit}")
    newest = _out(root, "rev-parse", "--verify", "--quiet", f"{found.tracking}^{{commit}}")
    if not head or not newest:
        return replace(found, head=head, newest=newest)
    counts = _out(root, "rev-list", "--left-right", "--count", f"{head}...{newest}").split()
    ahead, behind = (int(counts[0]), int(counts[1])) if len(counts) == 2 else (0, 0)
    return replace(found, head=head, newest=newest, ahead=ahead, behind=behind)


def _runs_own_programs(root: Path) -> bool:
    """Whether the repository's own config names a program that a fetch would run."""
    proc = _git(root, "config", "--show-scope", "--name-only", "--get-regexp", _PROGRAM_KEYS)
    if proc.returncode == 1:
        return False  # no such setting
    if proc.returncode != 0:
        return True  # unreadable config is not trusted
    return any(line.split("\t", 1)[0] in _REPOSITORY_SCOPES for line in proc.stdout.splitlines())


def _stop(proc: subprocess.Popen[str]) -> None:
    """Kill git and the transport helpers it started."""
    if hasattr(os, "killpg"):
        with contextlib.suppress(OSError):
            os.killpg(proc.pid, signal.SIGKILL)
    with contextlib.suppress(OSError):
        proc.kill()


def _fetch(root: Path, found: BranchFreshness, *, timeout: float) -> tuple[Problem, str]:
    """Fetch the followed branch without ever prompting.

    Returns:
        What went wrong, or ``""``, and git's own message.
    """
    argv = safe_git_argv(
        root,
        *_QUIET_FETCH,
        "fetch",
        "--quiet",
        "--no-tags",
        "--no-recurse-submodules",
        "--no-write-fetch-head",
        "--",
        found.remote,
        f"+{found.remote_ref}:{found.tracking}",
    )
    env = {
        **os.environ,
        "LC_ALL": "C",
        "GIT_TERMINAL_PROMPT": "0",
        # Empty, not unset: git then skips every askpass window.
        "GIT_ASKPASS": "",
        "SSH_ASKPASS_REQUIRE": "never",
        "GCM_INTERACTIVE": "never",
    }
    # A new session has no terminal, so ssh cannot ask on it either.
    proc = subprocess.Popen(  # noqa: S603
        argv,
        cwd=root,
        env=env,
        stdin=subprocess.DEVNULL,
        stdout=subprocess.DEVNULL,
        stderr=subprocess.PIPE,
        text=True,
        errors="replace",
        start_new_session=True,
    )
    try:
        _, stderr = proc.communicate(timeout=timeout)
    except subprocess.TimeoutExpired:
        _stop(proc)
        proc.communicate()
        return "timeout", "git fetch did not finish in time."
    if proc.returncode == 0:
        return "", ""
    message = stderr.strip()
    if "couldn't find remote ref" in message.lower():
        return "missing", message
    if _OFFLINE_RE.search(message):
        return "offline", message
    if _SIGN_IN_RE.search(message):
        return "sign_in", message
    return "failed", message


def read_branch(root: Path) -> BranchFreshness:
    """Compare the current branch with its remote as of the last fetch."""
    try:
        found = _followed(root)
        return _counted(root, found) if found.remote else found
    except OSError:  # no git, or a git dir that is not safe to use
        return BranchFreshness()


def check_branch(root: Path, *, timeout: float = CHECK_TIMEOUT_SECONDS) -> BranchFreshness:
    """Ask the remote whether the current branch is behind. Never raises or prompts.

    A folder with no remote answers at once. When the remote cannot be asked,
    ``problem`` says why and the counts are those of the last fetch.
    """
    try:
        found = _followed(root)
        if not found.remote:
            return found
        before = _counted(root, found)
        if not before.newest:
            return before  # never fetched, so most likely a branch that is only local
        if _runs_own_programs(root):
            return replace(before, problem="own_programs")
        problem, _message = _fetch(root, found, timeout=timeout)
        return replace(_counted(root, found), problem=problem)
    except OSError:
        return BranchFreshness()


def update_branch(root: Path) -> str:
    """Fast-forward the checked-out branch to the remote branch it follows.

    Git refuses when that would overwrite uncommitted changes, so the user's
    own work is never lost or stashed.

    Returns:
        A one-line summary.

    Raises:
        UpdateError: No branch or remote, the branches diverged, or local changes block it.
    """
    try:
        found = _followed(root)
        if not found.branch:
            raise UpdateError("Check out a branch first: there is nothing to pull into.")
        if not found.remote:
            raise UpdateError("This folder has no 'origin' remote to pull from.")
        problem, message = _fetch(root, found, timeout=UPDATE_TIMEOUT_SECONDS)
        if problem:
            hint = " Run git fetch in a terminal to sign in." if problem == "sign_in" else ""
            raise UpdateError(
                f"Could not fetch {found.branch} from {found.remote}: {message}{hint}"
            )
        now = _counted(root, found)
        if now.head and not now.behind:
            return f"{now.branch} is already up to date with {now.remote}."
        proc = _git(root, "merge", "--ff-only", "--quiet", found.tracking)
    except OSError as exc:
        raise UpdateError(str(exc)) from exc
    if proc.returncode != 0:
        detail = (proc.stderr or proc.stdout).strip()
        if "overwritten" in detail:
            raise UpdateError(
                "Your uncommitted changes touch files the pull updates. Commit them first, "
                "then pull again."
            )
        if now.ahead:
            raise UpdateError(
                f"Your {now.branch} has commits that {now.remote} does not, so it cannot "
                "fast-forward. Pull it yourself with git pull, choosing merge or rebase."
            )
        raise UpdateError(detail or "git merge failed.")
    after = _out(root, "rev-parse", "--short", "HEAD")
    before = _out(root, "rev-parse", "--short", now.head) if now.head else "nothing"
    return f"Pulled {now.upstream}: {before} to {after}."


__all__ = ["BranchFreshness", "UpdateError", "check_branch", "read_branch", "update_branch"]
