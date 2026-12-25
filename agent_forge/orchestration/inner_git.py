"""Give the repositories inside a folder their git data while a thread works.

A folder that holds several repositories is copied for threads without their
``.git``. For each one, this module builds a new git folder with a single
commit: that subfolder's files in the revision the thread starts from. The
objects come from the copy's own repository, never from files in a worktree.

```mermaid
flowchart LR
    A[Names recorded when the folder was copied] --> C
    B[Start revision in the copy's repository] --> C[One new git folder per repository]
    C --> D[Shown at name/.git in one sandbox]
    D --> E[Sandbox stopped: folders and mount points deleted]
```

Each sandbox gets folders of its own: the check of finished work never sees
the ones a thread could write. They lie outside every workspace. The host runs
git in them only before the sandbox starts, and deletes them after it stops.
"""

from __future__ import annotations

import asyncio
import contextlib
import os
import shutil
import stat
import subprocess
import tempfile
import threading
from dataclasses import replace
from pathlib import Path
from typing import TYPE_CHECKING, Final

from agent_forge.host_git import isolated_git_env, safe_git_argv
from agent_forge.host_programs import writable_folders
from agent_forge.observability import get_logger
from agent_forge.orchestration.worktree import _remove_inner_git
from agent_forge.sandbox import live_workspaces
from agent_forge.sandbox.factory import shows_git_folders
from agent_forge.sandbox.git_folders import is_folder_name
from agent_forge.sandbox.orphans import owner_is_gone, owner_label
from agent_forge.super_agent.shadow_repo import repositories_in, user_folder

if TYPE_CHECKING:
    from collections.abc import AsyncIterator, Collection, Sequence

    from agent_forge.sandbox.base import SandboxConfig

logger = get_logger("orchestration")

MAX_REPOSITORIES: Final = 50
"""Most repositories of one folder that get git data."""

_PREFIX: Final = "agent-forge-git-"
_OWNER_FILE: Final = "owner"
_GIT_TIMEOUT_SECONDS: Final = 120
_AUTHOR: Final = "Agent Forge"
_EMAIL: Final = "agent-forge@localhost"
_MESSAGE: Final = "Files as this thread started"

_swept = False
_sweep_lock = threading.Lock()


class InnerGitError(RuntimeError):
    """The git folder of an inner repository could not be built."""


def _git(root: Path, *args: str, env: dict[str, str] | None = None, stdin: str = "") -> str:
    proc = subprocess.run(  # noqa: S603
        safe_git_argv(root, *args),
        cwd=root,
        env=isolated_git_env(env),
        input=stdin.encode(),
        capture_output=True,
        timeout=_GIT_TIMEOUT_SECONDS,
        check=False,
    )
    if proc.returncode != 0:
        detail = proc.stderr.decode(errors="replace").strip()
        msg = f"git {args[0]} failed: {detail or proc.returncode}"
        raise InnerGitError(msg)
    return proc.stdout.decode(errors="replace").strip()


def _build(repo_root: Path, tree: str, date: str, place: Path) -> str:
    """Make a repository in *place* whose one commit holds *tree*; return its git folder."""
    place.mkdir()
    _git(place, "init", "-q", "--template=", "-b", "main")
    git_dir = place / ".git"
    pack = git_dir / "objects" / "pack" / "pack"
    pack.parent.mkdir(parents=True, exist_ok=True)
    _git(repo_root, "pack-objects", "-q", "--revs", "--window=0", str(pack), stdin=f"{tree}\n")
    who = {
        f"GIT_{role}_{key}": value
        for role in ("AUTHOR", "COMMITTER")
        for key, value in (("NAME", _AUTHOR), ("EMAIL", _EMAIL), ("DATE", date))
    }
    commit = _git(place, "commit-tree", tree, "-m", _MESSAGE, env=who)
    _git(place, "update-ref", "refs/heads/main", commit)
    _git(place, "read-tree", tree)
    return str(git_dir)


def _make_holder(workspaces: Sequence[str]) -> Path:
    problem = "every place for it is inside a project that a sandbox can write to"
    for parent in live_workspaces.private_parents(workspaces):
        try:
            os.makedirs(parent, exist_ok=True)
            holder = Path(tempfile.mkdtemp(prefix=_PREFIX, dir=parent))  # mode 0700
        except OSError as exc:
            problem = str(exc)
            continue
        (holder / _OWNER_FILE).write_text(owner_label(), encoding="utf-8")
        return holder
    msg = f"No private folder: {problem}"
    raise InnerGitError(msg)


def _sweep_once(workspaces: Sequence[str]) -> None:
    """Delete the folders of processes that died, the first time this process asks."""
    global _swept
    with _sweep_lock:
        if _swept:
            return
        _swept = True
    for parent in live_workspaces.private_parents(workspaces):
        with contextlib.suppress(OSError):
            for entry in Path(parent).glob(f"{_PREFIX}*"):
                _delete_if_abandoned(entry)


def _delete_if_abandoned(holder: Path) -> None:
    with contextlib.suppress(OSError, ValueError):
        info = holder.lstat()
        if not stat.S_ISDIR(info.st_mode) or info.st_uid != os.getuid():
            return
        handle = os.open(holder / _OWNER_FILE, os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK)
        with os.fdopen(handle, "rb") as file:
            owner = file.read(1024).decode("utf-8")
        if owner_is_gone(owner):
            _delete(holder)


def _delete(holder: Path) -> None:
    if not shutil.rmtree.avoids_symlink_attacks:
        return
    shutil.rmtree(holder, ignore_errors=True)
    if holder.exists():
        logger.warning("inner_git_folder_left", path=str(holder))


def _trees(repo_root: Path, commit: str, names: Sequence[str]) -> dict[str, str]:
    """Return the tree of each of *names* in *commit*; one it does not have is left out."""
    usable = [name for name in names if is_folder_name(name)]
    asked = "".join(f"{commit}:{name}\n" for name in usable)
    answers = _git(repo_root, "cat-file", "--batch-check=%(objecttype) %(objectname)", stdin=asked)
    trees = {
        name: answer.removeprefix("tree ")
        for name, answer in zip(usable, answers.splitlines(), strict=True)
        if answer.startswith("tree ") and not answer.endswith(" missing")
    }
    if len(trees) > MAX_REPOSITORIES:
        logger.warning("inner_git_limit", limit=MAX_REPOSITORIES, found=len(trees))
    return dict(list(trees.items())[:MAX_REPOSITORIES])


def _prepare(
    repo_root: Path, revision: str, names: Sequence[str], workspace: Path
) -> tuple[Path | None, dict[str, str]]:
    if not shutil.rmtree.avoids_symlink_attacks:
        return None, {}  # they could not be deleted safely
    commit, _, date = _git(
        repo_root, "log", "-1", "--no-show-signature", "--format=%H %ct", revision, "--"
    ).partition(" ")
    trees = _trees(repo_root, commit, names)
    if not trees:
        return None, {}
    # Also folders without a sandbox now: one may start there while these are in use.
    writable = [*live_workspaces.live_paths(None), *writable_folders()]
    writable += [str(repo_root), str(user_folder(repo_root)), str(workspace)]
    workspaces = [os.path.realpath(path) for path in writable]
    _sweep_once(workspaces)
    holder = _make_holder(workspaces)
    try:
        folders = {
            name: _build(repo_root, tree, f"@{date} +0000", holder / str(index))
            for index, (name, tree) in enumerate(trees.items())
        }
    except BaseException:
        _delete(holder)
        raise
    return holder, folders


def _clean(holder: Path, workspace: Path, names: Sequence[str]) -> None:
    for name in names:
        _remove_inner_git(workspace, name)
    _delete(holder)


def _drop(made: asyncio.Future[tuple[Path | None, dict[str, str]]]) -> None:
    """Delete what a cancelled start made after all."""
    if made.cancelled() or made.exception() is not None:
        return
    holder, _ = made.result()
    if holder is not None:
        _delete(holder)


def describe_repositories(repo_root: Path | None, shown: Collection[str]) -> str:
    """Tell a worker what git shows in the repositories inside the folder.

    Args:
        repo_root: The repository threads start from.
        shown: The names in ``SandboxConfig.git_folders``.
    """
    names = repositories_in(repo_root) if repo_root is not None else ()
    note = ""
    if shown:
        note += (
            f" These folders are git repositories of their own: {', '.join(shown)}. In your "
            "sandbox each has its files as this thread started, in one commit, without its "
            "earlier history, other branches, tags or remotes. What you write to their git "
            "data is dropped when you finish; your changes to their files are kept. The .git "
            "folder itself cannot be deleted, so removing such a folder reports an error "
            "after its files are gone. If git finds no repository in one of them, its git "
            "data could not be shown: say so in your report, and do not create one there."
        )
    bare = [name for name in names if name not in shown and is_folder_name(name)]
    if bare:
        more = f" and {len(bare) - MAX_REPOSITORIES} more" if len(bare) > MAX_REPOSITORIES else ""
        note += (
            " These folders are git repositories in the user's folder, but have no git data "
            f"in your sandbox: {', '.join(bare[:MAX_REPOSITORIES])}{more}."
        )
    return note


@contextlib.asynccontextmanager
async def inner_git(
    repo_root: Path | None, revision: str, workspace: Path, config: SandboxConfig
) -> AsyncIterator[SandboxConfig]:
    """Yield *config* with ``git_folders`` set for one sandbox on *workspace*.

    Start and stop the sandbox inside the block. The names come from the host's
    record of the user's folder, never from *workspace*. The work goes on
    without git data in those folders when it cannot be made.

    Args:
        repo_root: The repository that holds *revision*, which no sandbox can write.
        revision: The revision the work starts from.
        workspace: The folder the sandbox works on.
        config: The sandbox's settings. A backend without mounts gets no git data.
    """
    holder: Path | None = None
    folders: dict[str, str] = {}
    names = repositories_in(repo_root) if repo_root is not None else ()
    if (
        names
        and repo_root is not None
        and shows_git_folders(config.backend, runtime=config.runtime)
    ):
        making = asyncio.ensure_future(
            asyncio.to_thread(_prepare, repo_root, revision, names, workspace)
        )
        try:
            # The thread goes on after a cancellation, so what it makes is still deleted.
            holder, folders = await asyncio.shield(making)
        except asyncio.CancelledError:
            making.add_done_callback(_drop)
            raise
        except (InnerGitError, OSError, ValueError, subprocess.SubprocessError) as exc:
            logger.warning("inner_git_not_made", error=str(exc))
    try:
        yield replace(config, git_folders=folders)
    finally:
        if holder is not None:
            # Not left to a thread: a second cancellation must not skip it.
            _clean(holder, workspace, list(folders))


__all__ = ["MAX_REPOSITORIES", "InnerGitError", "describe_repositories", "inner_git"]
