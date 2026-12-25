"""Rename and fork ACP sessions for Studio's session sidebar (#344).

Both are Agent Forge extension methods, so editors that do not know them see
no extra traffic. A fork copies a session's conversation up to a turn and, by
default, puts the folder back as it was at the end of that turn.
"""

from __future__ import annotations

import asyncio
import shutil
import uuid
from dataclasses import dataclass
from typing import TYPE_CHECKING, Any

from agent_forge.acp.scratch import copy_folder
from agent_forge.acp.staging import STAGED_DIR_KEY
from agent_forge.workspace_history.store import CheckpointError

if TYPE_CHECKING:
    from agent_forge.acp.session_checkpoints import SessionCheckpoints
    from agent_forge.agent.session import DevSession

HELD_FILES_METHOD = "_agentforge/held_files"
RENAME_METHOD = "_agentforge/session/rename"
RECEIPTS_METHOD = "_agentforge/session/receipts"
FORK_METHOD = "_agentforge/session/fork"

#: Turn receipts kept per session, newest last, for comparing sessions (#345).
MAX_KEPT_RECEIPTS = 30
_RECEIPTS_KEY = "turn_receipts"
_ERRORS_KEY = "turn_errors"

#: Longest title a session may carry.
MAX_TITLE_LENGTH = 120

#: Outcomes Studio shows in the session list.
OUTCOME_VERIFIED = "verified"
OUTCOME_FAILED = "failed"
OUTCOME_DONE = "done"
OUTCOME_STOPPED = "stopped"


class SessionAdminError(ValueError):
    """A rename or fork request that cannot be served."""


def clean_title(raw: Any) -> str:
    """Return a one-line title, or raise :class:`SessionAdminError`."""
    title = " ".join(str(raw or "").split())
    if not title:
        raise SessionAdminError("A session title cannot be empty")
    if len(title) > MAX_TITLE_LENGTH:
        raise SessionAdminError(f"A session title is at most {MAX_TITLE_LENGTH} characters")
    return title


def turn_outcome(run_state: str, receipt: dict[str, Any] | None) -> str:
    """Summarize how a turn ended for the session list.

    Args:
        run_state: The run's final state value, such as ``completed``.
        receipt: The turn receipt, when one was built.

    Returns:
        ``verified`` when the turn's check passed, ``failed`` when the run or
        its check failed, ``stopped`` when it was cancelled, else ``done``.
    """
    check = receipt.get("verification") if isinstance(receipt, dict) else None
    if run_state in ("failed", "verification_failed", "timeout"):
        return OUTCOME_FAILED
    if run_state == "cancelled":
        return OUTCOME_STOPPED
    if isinstance(check, dict):
        return OUTCOME_VERIFIED if check.get("passed") else OUTCOME_FAILED
    return OUTCOME_DONE


def _keep_for_latest_turn(dev: DevSession, key: str, value: dict[str, Any] | None) -> None:
    """Store *value* under the latest turn's number in ``dev.metadata[key]``, newest few only.

    A turn without a value drops what an earlier, rewound turn of that number left.
    """
    if not dev.turns:
        return
    kept = dev.metadata.get(key)
    kept = dict(kept) if isinstance(kept, dict) else {}
    turn = str(len(dev.turns))
    if isinstance(value, dict):
        kept[turn] = value
    else:
        kept.pop(turn, None)
    newest = sorted(kept, key=int)[-MAX_KEPT_RECEIPTS:]
    dev.metadata[key] = {k: kept[k] for k in newest}


def keep_receipt(dev: DevSession, receipt: dict[str, Any] | None) -> None:
    """Remember the latest turn's receipt in *dev*'s metadata, keeping the newest few."""
    _keep_for_latest_turn(dev, _RECEIPTS_KEY, receipt)


def keep_turn_error(
    dev: DevSession, error: dict[str, Any] | None, *, turns_before: int | None = None
) -> None:
    """Remember the latest turn's error card, so reopening the chat still explains it (#561).

    Args:
        dev: The session.
        error: The error card data, or ``None`` when the turn ended without one.
        turns_before: The turn count before this turn started. When given, the card
            is kept only if the turn was recorded, so it never lands on an older turn.
    """
    if turns_before is not None and len(dev.turns) <= turns_before:
        return
    _keep_for_latest_turn(dev, _ERRORS_KEY, error)


def kept_turn_cards(dev: DevSession, turn: int) -> dict[str, Any]:
    """The receipt and error card kept for turn number *turn* (1-based), if any."""
    out: dict[str, Any] = {}
    for name, key in (("receipt", _RECEIPTS_KEY), ("error", _ERRORS_KEY)):
        kept = dev.metadata.get(key)
        value = kept.get(str(turn)) if isinstance(kept, dict) else None
        if isinstance(value, dict):
            out[name] = value
    return out


def session_receipts(dev: DevSession) -> list[dict[str, Any]]:
    """Each kept turn's number, prompt and receipt (``None`` when not kept)."""
    kept = dev.metadata.get(_RECEIPTS_KEY)
    kept = kept if isinstance(kept, dict) else {}
    return [
        {"turn": n, "prompt": turn.prompt, "receipt": kept.get(str(n))}
        for n, turn in enumerate(dev.turns, start=1)
    ]


@dataclass(frozen=True)
class ForkResult:
    """The new session and what the fork did to the folder."""

    session: DevSession
    #: ``restored`` (folder put back), ``unchanged`` (already at that turn) or ``kept``.
    code: str
    restored: list[str]
    deleted: list[str]
    undo_checkpoint_id: str | None

    def to_json(self) -> dict[str, Any]:
        """Return the camelCase reply Studio reads."""
        return {
            "sessionId": self.session.id,
            "title": self.session.title,
            "turnsKept": len(self.session.turns),
            "code": self.code,
            "restored": self.restored,
            "deleted": self.deleted,
            "undoCheckpointId": self.undo_checkpoint_id,
        }


def fork_title(title: str) -> str:
    """Title for a fork of a session called *title*."""
    base = title.strip() or "Untitled session"
    if base.startswith("Fork of "):
        return base[:MAX_TITLE_LENGTH]
    return f"Fork of {base}"[:MAX_TITLE_LENGTH]


async def fork_session(
    source: DevSession,
    *,
    turn: int,
    with_code: bool,
    work_dir: str,
    staged: bool,
    checkpoints: SessionCheckpoints,
    in_worktree: bool = False,
    own_folder: str | None = None,
) -> ForkResult:
    """Copy *source* up to turn *turn* (1-based) into a new session.

    Args:
        source: The session to fork; it is not changed.
        turn: The last turn the fork keeps.
        with_code: Put the folder back as it was at the end of *turn*.
        work_dir: The folder the source session edits.
        staged: Whether the source works in a staged copy.
        in_worktree: Whether the source works in its own git worktree.
        own_folder: The source's private folder, when it belongs to no project.
            The fork then gets its own copy, and the source's files stay as they are.
        checkpoints: The checkpoint service, to find and restore the turn's files.

    Returns:
        The unsaved fork and what changed in the folder.

    Raises:
        SessionAdminError: The turn is out of range, or its files cannot be restored.
    """
    if turn < 1 or turn > len(source.turns):
        raise SessionAdminError(f"Turn {turn} is not in this session")
    child = source.fork(f"sess_{uuid.uuid4().hex[:16]}", turn)
    child.title = fork_title(source.title)
    # The fork works in the user's folder; a staged copy stays with its session.
    child.metadata.pop(STAGED_DIR_KEY, None)
    # A worktree belongs to one session; the fork works in the folder the source started from.
    child.metadata.pop("worktree", None)
    if own_folder is not None and (not with_code or not staged):
        copy = await asyncio.to_thread(copy_folder, own_folder, child.id)
        child.repo_path = str(copy)
        try:
            if with_code and turn < len(source.turns):
                # The copy starts with the source's undo history, to go back in.
                await asyncio.to_thread(checkpoints.copy_history, work_dir, str(copy))
            return await _fork_files(
                child, source, turn, with_code, str(copy), staged, checkpoints, in_worktree
            )
        except BaseException:
            shutil.rmtree(copy, ignore_errors=True)
            raise
    return await _fork_files(
        child, source, turn, with_code, work_dir, staged, checkpoints, in_worktree
    )


async def _fork_files(
    child: DevSession,
    source: DevSession,
    turn: int,
    with_code: bool,
    work_dir: str,
    staged: bool,
    checkpoints: SessionCheckpoints,
    in_worktree: bool,
) -> ForkResult:
    """Put the fork's folder *work_dir* at the end of *turn*, when *with_code* asks for it."""
    if not with_code:
        return ForkResult(child, "kept", [], [], None)
    if in_worktree:
        raise SessionAdminError(
            "This session works in its own worktree. Fork the conversation only, "
            "or merge the session first."
        )
    if staged:
        raise SessionAdminError(
            "This session works in a staged copy. Accept or discard its changes, "
            "or fork the conversation only."
        )
    if turn == len(source.turns):
        # The folder already holds the latest turn's files.
        return ForkResult(child, "unchanged", [], [], None)
    store = checkpoints.store_for(work_dir)
    if store is None:
        raise SessionAdminError(
            "Checkpoints are off (git is missing), so the files cannot be forked"
        )
    items = await asyncio.to_thread(store.list_checkpoints, source.id)
    # The checkpoint taken before the next turn holds this turn's end state.
    target = next((cp for cp in items if cp.kind == "turn" and cp.turn == turn + 1), None)
    if target is None:
        raise SessionAdminError(
            f"Turn {turn} has no saved files, so only its conversation can be forked"
        )
    try:
        result = await asyncio.to_thread(
            store.restore, target.id, turn=turn + 1, session_id=child.id
        )
    except CheckpointError as exc:
        raise SessionAdminError(str(exc)) from exc
    return ForkResult(
        child,
        "restored",
        result.restored,
        result.deleted,
        result.undo.id if result.undo else None,
    )
