"""Record which folders have a running sandbox, for every process on this computer.

A sandbox that starts cannot always prove that the folders it mounted are the
ones it asked for (see :mod:`agent_forge.sandbox.container_mounts`). It may
then start only while no other sandbox could be changing those folders. This
module answers that question: each sandbox, whatever its backend, keeps one
small file here for as long as it runs.

A record whose owner process is gone is ignored and removed. Sandboxes of a
release that keeps no record, or of another computer, are not seen here. The
Docker backend also asks its daemon which sandbox containers exist.
"""

from __future__ import annotations

import contextlib
import json
import os
import tempfile
import uuid
from typing import TYPE_CHECKING

from agent_forge import config
from agent_forge.observability import get_logger
from agent_forge.sandbox.orphans import owner_is_gone, owner_label

if TYPE_CHECKING:
    from collections.abc import Iterator, Sequence
    from pathlib import Path

logger = get_logger("sandbox")

_RECORD_SUFFIX = ".json"


def records_dir() -> Path:
    """Return the folder that holds one record per running sandbox."""
    return config.USER_CONFIG_DIR / "run" / "sandboxes"


def register(repo_path: str) -> str | None:
    """Record a sandbox on *repo_path*; return its token, or None when that fails.

    A sandbox with no record still works. Other sandboxes just cannot see it.
    """
    token = uuid.uuid4().hex
    record = {"path": os.path.realpath(repo_path), "owner": owner_label()}
    folder = records_dir()
    try:
        folder.mkdir(parents=True, exist_ok=True)
        draft = folder / f".{token}.tmp"
        draft.write_text(json.dumps(record), encoding="utf-8")
        draft.replace(folder / f"{token}{_RECORD_SUFFIX}")
    except OSError as exc:
        logger.warning("live_sandbox_record_failed", error=str(exc))
        return None
    return token


def unregister(token: str | None) -> None:
    """Remove the record made by :func:`register`; a missing record is fine."""
    if token is None:
        return
    with contextlib.suppress(OSError):
        (records_dir() / f"{token}{_RECORD_SUFFIX}").unlink()


def live_paths(exclude: str | None) -> list[str]:
    """Return the folder of every other running sandbox on record.

    Args:
        exclude: The caller's own token.

    Raises:
        OSError: The records exist but cannot be read. "Nobody" would be a guess.
    """
    try:
        entries = sorted(records_dir().iterdir())
    except FileNotFoundError:
        return []
    paths: list[str] = []
    for entry in entries:
        if entry.suffix != _RECORD_SUFFIX or entry.stem == exclude:
            continue
        try:
            record = json.loads(entry.read_text(encoding="utf-8"))
            path, owner = str(record["path"]), str(record["owner"])
        except FileNotFoundError:
            continue  # its sandbox stopped just now
        except (ValueError, KeyError, TypeError):
            continue
        if owner_is_gone(owner):
            with contextlib.suppress(OSError):
                entry.unlink()
            continue
        paths.append(path)
    return paths


def _contains(parent: str, child: str) -> bool:
    """Whether *child* is *parent* or lies below it."""
    return child == parent or child.startswith(parent.rstrip(os.sep) + os.sep)


def sharing(live: list[str], folder: str) -> list[str]:
    """Return the folders in *live* that are, contain or lie in *folder*."""
    return [path for path in live if _contains(path, folder) or _contains(folder, path)]


def above(live: list[str], targets: list[str]) -> list[str]:
    """Return the folders in *live* that hold one of *targets* strictly inside.

    Only a sandbox on such a folder can rename one of *targets* itself.
    """
    return [
        path
        for path in live
        if any(target != path and _contains(path, target) for target in targets)
    ]


def private_parents(workspaces: Sequence[str]) -> Iterator[str]:
    """Yield places for a file of the harness that no sandbox on *workspaces* can write.

    The temporary folder comes first, then this computer's state folder. One
    inside a workspace is left out.

    Args:
        workspaces: Folders that sandboxes can write to, with every link resolved.
    """
    for parent in (tempfile.gettempdir(), records_dir().parent):
        real = os.path.realpath(parent)
        if real not in workspaces and not above(list(workspaces), [real]):
            yield real


def able_to_rename(
    live: list[str], root: str, outside: list[str], *, git_dir: str | None = None
) -> list[str]:
    """Return the folders in *live* whose sandbox can rename a source of a new sandbox.

    Args:
        live: The folder of every other running sandbox.
        root: The new sandbox's workspace.
        outside: Its other sources that do not lie in *root*.
        git_dir: The main project's ``.git`` when *root* is a linked worktree;
            also listed in *outside*.

    A linked worktree also shows the main project's ``.git``, at its own path. A
    sandbox on exactly that project mounts its ``.git`` onto itself, so it cannot
    rename it. Folders further up still count. Not covered: a sandbox that began
    before the project had a ``.git`` does not hold it.
    """
    found = above(live, [root, *outside])
    if git_dir is None:
        return found
    parts = git_dir.split(os.sep)
    last = max((i for i, part in enumerate(parts) if part == ".git"), default=0)
    owner = os.sep.join(parts[:last]) if last else None
    others = [path for path in outside if path != git_dir]
    return [path for path in found if path != owner or above([path], [root, *others])]
