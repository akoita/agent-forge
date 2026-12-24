"""What a saved conversation leaves on disk, and how to remove all of it (ADR-061)."""

from __future__ import annotations

import json
import shutil
from pathlib import Path
from typing import TYPE_CHECKING, Any

from agent_forge.acp.scratch import owns_folder
from agent_forge.acp.staging import remove_copy
from agent_forge.acp.staging import staging_path as _staging_path
from agent_forge.agent import persistence
from agent_forge.orchestration.super_agent_store import _default_ledger_dir
from agent_forge.orchestration.worktree import _default_worktrees_root
from agent_forge.super_agent.shadow_repo import shadow_path
from agent_forge.workspace_history.store import CheckpointStore

if TYPE_CHECKING:
    from agent_forge.agent.session import DevSession, SessionStore


def thread_roots(folder: str | Path) -> list[Path]:
    """The repositories Super-Agent threads of *folder* may use, when they exist."""
    resolved = Path(folder).resolve()
    return [root for root in (resolved, shadow_path(resolved)) if (root / ".git").exists()]


def _folder_traces(folder: Path) -> list[Path]:
    """Private data kept for *folder* elsewhere: undo history and Super-Agent threads."""
    traces = [CheckpointStore(folder).git_dir]
    for root in (folder, shadow_path(folder)):
        traces += [_default_ledger_dir(root), _default_worktrees_root(root)]
    traces.append(shadow_path(folder))
    return traces


def _run_ids(turns: Any, metadata: Any) -> set[str]:
    archived = metadata.get("archived_turns") if isinstance(metadata, dict) else None
    found: set[str] = set()
    for turn in [*(turns or []), *(archived or [])]:
        run_id = turn.get("run_id") if isinstance(turn, dict) else None
        if isinstance(run_id, str) and run_id and Path(run_id).name == run_id:
            found.add(run_id)
    return found


def _saved_run_ids(store: SessionStore, *, but: set[str]) -> set[str]:
    """Run ids that sessions other than *but* still refer to; a fork shares its source's."""
    found: set[str] = set()
    for meta_path in store.base_dir.glob("*/session.json"):
        if meta_path.parent.name in but:
            continue
        try:
            meta = json.loads(meta_path.read_text(encoding="utf-8"))
        except (OSError, ValueError):
            continue
        if isinstance(meta, dict):
            found |= _run_ids(meta.get("turns"), meta.get("metadata"))
    return found


def _within(path: str, folders: list[Path]) -> bool:
    candidate = Path(path)
    return any(candidate.is_relative_to(folder) for folder in folders)


def remove_folder(store: SessionStore, folder: str | Path) -> None:
    """Delete a conversation's own folder and everything kept about it.

    Any other folder is left alone: it is the user's, or shared.
    """
    resolved = Path(folder).resolve()
    if not owns_folder(resolved):
        return
    traces = _folder_traces(resolved)
    for summary in store.list_sessions():
        # A Super-Agent thread's own messages, saved under the thread's worktree.
        if _within(summary.repo_path, traces):
            _remove_messages(store, store.load(summary.id))
    for path in [*traces, resolved]:
        shutil.rmtree(path, ignore_errors=True)
    if resolved.exists():
        raise OSError(f"Could not delete {resolved}")


def _remove_messages(store: SessionStore, session: DevSession) -> None:
    runs = _run_ids([turn.to_dict() for turn in session.turns], session.metadata)
    runs -= _saved_run_ids(store, but={session.id})
    for run_id in runs:
        shutil.rmtree(persistence._default_runs_dir() / run_id, ignore_errors=True)
    store.delete(session.id)


def delete_conversation(store: SessionStore, session: DevSession) -> None:
    """Delete a session: messages, run logs, staged copy and, without a project, its files."""
    remove_copy(_staging_path(Path(session.repo_path), session.id))
    remove_folder(store, session.repo_path)
    _remove_messages(store, session)
