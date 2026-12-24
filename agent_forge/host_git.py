"""Run git on the host against folders that a sandbox can write.

A sandboxed agent can write the workspace, and git on the host reads its
configuration from the workspace's git dir. Some settings run programs:
``core.fsmonitor`` runs on every ``git status``, and a submodule brings its
own configuration. The sandbox keeps ``.git/config`` and ``.git/hooks``
read-only and pins ``.git`` itself, but host git must not depend on that
alone. Every host git call against a workspace goes through this module:

* :data:`SAFE_GIT_CONFIG` turns off the settings that run programs during
  read-only commands, and never descends into submodules.
* :func:`check_git_dir` refuses a git dir the workspace could have redirected:
  a ``commondir`` file in a main repository, a ``.git`` file that points back
  inside the work tree, a linked worktree whose shared dir is not the
  repository that holds it, or a ``.git`` that changed after a sandbox started
  on the folder (see :func:`remember_git_dir`).

The user's own global and system git config stays in effect: it is outside
every sandbox.
"""

from __future__ import annotations

import os
import threading
from pathlib import Path

#: ``-c`` settings for every host git command. Command-line settings override
#: every config file, including one the workspace could have written.
SAFE_GIT_CONFIG: tuple[str, ...] = (
    "-c",
    "core.fsmonitor=false",
    "-c",
    "submodule.recurse=false",
    "-c",
    "diff.ignoreSubmodules=all",
    "-c",
    "status.submoduleSummary=false",
    "-c",
    "protocol.ext.allow=never",
)


def isolated_git_env(extra: dict[str, str] | None = None) -> dict[str, str]:
    """Return a minimal environment for a harness-owned git command.

    Only ``PATH`` is inherited. The system and global git config are ignored,
    so the user's hooks, filters and credential helpers never run, and git
    never prompts. Use it for repositories the harness creates or manages,
    such as worktrees and verification checkouts.

    Args:
        extra: Variables to add on top, such as an author identity.
    """
    env = {
        "PATH": os.environ.get("PATH", os.defpath),
        "GIT_CONFIG_NOSYSTEM": "1",
        "GIT_CONFIG_GLOBAL": os.devnull,
        "GIT_TERMINAL_PROMPT": "0",
    }
    if extra:
        env.update(extra)
    return env


class UnsafeGitDirError(PermissionError):
    """The workspace's git dir may have been redirected from inside a sandbox."""


_Identity = tuple[int, int] | None

_lock = threading.Lock()
_remembered: dict[str, _Identity] = {}


def _identity(marker: Path) -> _Identity:
    try:
        st = os.lstat(marker)
    except OSError:
        return None
    return (st.st_dev, st.st_ino)


def remember_git_dir(root: str | os.PathLike[str], *, replace: bool = False) -> None:
    """Record which ``.git`` *root* has before a sandbox may write it.

    Sandbox backends call this when they mount a folder. Later host git calls
    in that folder are refused if its ``.git`` was replaced, removed or
    created. Pass *replace* when agent-forge itself creates the repository on
    the host.
    """
    key = os.path.realpath(root)
    ident = _identity(Path(key) / ".git")
    with _lock:
        if replace or key not in _remembered:
            _remembered[key] = ident


def forget_git_dirs() -> None:
    """Drop every remembered folder (tests)."""
    with _lock:
        _remembered.clear()


def _inside(path: Path, root: Path) -> bool:
    return path == root or root in path.parents


def _read_pointer(path: Path, prefix: str = "") -> str | None:
    try:
        text = path.read_text(encoding="utf-8").strip()
    except (OSError, UnicodeDecodeError):
        return None
    if prefix:
        if not text.startswith(prefix):
            return None
        text = text.removeprefix(prefix).strip()
    return text or None


def _resolve_from(base: Path, raw: str) -> Path:
    candidate = Path(raw)
    if not candidate.is_absolute():
        candidate = base / candidate
    return Path(os.path.realpath(candidate))


def _check_remembered(cwd: Path) -> None:
    with _lock:
        items = list(_remembered.items())
    for key, ident in items:
        root = Path(key)
        if not _inside(cwd, root):
            continue
        if _identity(root / ".git") != ident:
            msg = (
                f"The .git entry in {root} changed after an agent sandbox started there, "
                "so agent-forge will not run git in it. Check the folder, then restart "
                "agent-forge to trust it again."
            )
            raise UnsafeGitDirError(msg)


def _check_shared_dir(top: Path, raw_gitdir: str) -> None:
    """Refuse a linked worktree whose shared dir is not the repository holding it.

    Git reads config and hooks from the shared dir that ``commondir`` names. It
    always writes that file as ``../..``: a worktree's private dir is
    ``<shared dir>/worktrees/<name>``. Another sandbox may write the main
    repository's git dir, so a file or link there that leads elsewhere is refused.
    """
    # As written in .git, which sandboxes keep read-only; links are resolved below.
    private = Path(os.path.normpath(top / raw_gitdir))
    if not os.path.lexists(private / "commondir"):
        return
    shared = Path(os.path.realpath(private.parent.parent))
    named = _read_pointer(private / "commondir")
    if (
        private.parent.name == "worktrees"
        and Path(os.path.realpath(private)) == shared / "worktrees" / private.name
        and named is not None
        and _resolve_from(shared / "worktrees" / private.name, named) == shared
    ):
        return
    msg = f"The git dir of {top} takes its shared dir from outside its own repository."
    raise UnsafeGitDirError(msg)


def check_git_dir(cwd: str | os.PathLike[str]) -> None:
    """Refuse to run git in *cwd* when its git dir could point at sandbox-written config.

    Raises:
        UnsafeGitDirError: When the git dir was replaced, or is redirected
            into the work tree.
    """
    here = Path(os.path.realpath(cwd))
    _check_remembered(here)
    for top in (here, *here.parents):
        marker = top / ".git"
        if not os.path.lexists(marker):
            continue
        if marker.is_dir():
            # Only a linked worktree's private git dir has a commondir file; in
            # a main repository it would send git to another config.
            if os.path.lexists(marker / "commondir"):
                msg = f"{marker} has a commondir file, which a main repository never has."
                raise UnsafeGitDirError(msg)
            return
        raw = _read_pointer(marker, "gitdir:")
        if raw is None:
            return
        gitdir = _resolve_from(top, raw)
        if _inside(gitdir, top):
            msg = f"{marker} points git at {gitdir}, inside the work tree."
            raise UnsafeGitDirError(msg)
        _check_shared_dir(top, raw)
        return


def git_argv(*args: str) -> list[str]:
    """``git`` with :data:`SAFE_GIT_CONFIG`, followed by *args*."""
    return ["git", *SAFE_GIT_CONFIG, *args]


def safe_git_argv(cwd: str | os.PathLike[str], *args: str) -> list[str]:
    """Check *cwd* with :func:`check_git_dir`, then return :func:`git_argv`.

    Raises:
        UnsafeGitDirError: As :func:`check_git_dir`. It is an ``OSError``, so
            callers that treat a missing git as "not a repository" do the same here.
    """
    check_git_dir(cwd)
    return git_argv(*args)
