"""When a session takes checkpoints, and what a rewind or an undo does (ADR-034).

Interfaces call :class:`WorkspaceHistory` around each turn and tool call. They
only choose how to show the result.
"""

from __future__ import annotations

import asyncio
import shutil
import time
from dataclasses import dataclass, field
from typing import TYPE_CHECKING

from agent_forge.observability import get_logger
from agent_forge.workspace_history.store import (
    READ_ONLY_TOOLS,
    Checkpoint,
    CheckpointError,
    CheckpointStore,
    git_available,
)

if TYPE_CHECKING:
    from agent_forge.agent.session import DevSession

logger = get_logger("workspace_history")

REWIND_SCOPES = ("code", "conversation", "both")

#: Session metadata: turn checkpoints whose file changes were taken back, and when.
UNDONE_KEY = "undone_checkpoints"


@dataclass(frozen=True)
class RewindResult:
    """What a rewind changed. ``None`` marks a part that the scope left out."""

    scope: str
    checkpoint: Checkpoint
    restored: list[str] | None = None
    deleted: list[str] | None = None
    #: Checkpoint taken just before, so the file part can itself be undone.
    undo: Checkpoint | None = None
    turns_kept: int | None = None
    #: Prompt of the first turn that was cut, to edit and send again.
    prompt: str = ""


@dataclass(frozen=True)
class UndoResult:
    """What undoing the last turn's file changes did."""

    #: ``None`` when no turn has file changes left to undo.
    turn: int | None = None
    restored: list[str] = field(default_factory=list)
    deleted: list[str] = field(default_factory=list)
    #: Files changed since the turn ended; nothing was touched when there are any.
    conflicts: list[str] = field(default_factory=list)
    #: Turns with file changes that can still be undone.
    remaining: int = 0


class WorkspaceHistory:
    """Takes checkpoints for sessions, and rewinds or undoes their turns."""

    def __init__(self, *, enabled: bool | None = None) -> None:
        self._enabled = git_available() if enabled is None else enabled
        self._stores: dict[str, CheckpointStore] = {}

    def store_for(self, folder: str) -> CheckpointStore | None:
        """The store for a session folder, or ``None`` when git is missing."""
        if not self._enabled or not folder:
            return None
        store = self._stores.get(folder)
        if store is None:
            store = CheckpointStore(folder)
            self._stores[folder] = store
        return store

    def copy_history(self, source: str, target: str) -> None:
        """Start *target*'s undo history as a copy of *source*'s."""
        origin, copy = self.store_for(source), self.store_for(target)
        if origin is not None and copy is not None and origin.git_dir.is_dir():
            shutil.copytree(origin.git_dir, copy.git_dir, dirs_exist_ok=True)

    def forget(self, folder: str) -> None:
        """Drop the open store of a folder that is gone."""
        self._stores.pop(folder, None)

    # -- taking checkpoints -------------------------------------------------

    async def take(
        self,
        session_id: str,
        folder: str,
        *,
        turn: int,
        kind: str,
        tool_call_id: str = "",
        label: str = "",
        only_if_changed: bool = False,
    ) -> Checkpoint | None:
        """Checkpoint *folder* now. A failure is logged and never stops the turn."""
        store = self.store_for(folder)
        if store is None:
            return None
        try:
            return await asyncio.to_thread(
                store.snapshot,
                session_id,
                turn=turn,
                kind=kind,
                tool_call_id=tool_call_id,
                label=label,
                only_if_changed=only_if_changed,
            )
        except CheckpointError as exc:
            logger.warning("checkpoint_failed", session_id=session_id, error=str(exc))
            return None

    async def before_turn(self, session_id: str, folder: str, turn: int, prompt: str) -> None:
        """Checkpoint the folder before turn *turn* starts."""
        await self.take(session_id, folder, turn=turn, kind="turn", label=prompt)

    async def after_tool(
        self, session_id: str, folder: str, turn: int, tool_name: str, call_id: str
    ) -> None:
        """Checkpoint after a tool call, when it may have changed files."""
        if tool_name in READ_ONLY_TOOLS:
            return
        await self.take(
            session_id,
            folder,
            turn=turn,
            kind="edit",
            tool_call_id=call_id,
            label=tool_name,
            only_if_changed=True,
        )

    async def end_turn(self, session_id: str, folder: str, turn: int) -> None:
        """Checkpoint what changed after the last tool call, such as a background build."""
        await self.take(session_id, folder, turn=turn, kind="end", only_if_changed=True)

    # -- going back ---------------------------------------------------------

    async def turn_checkpoints(self, session: DevSession, folder: str) -> dict[int, Checkpoint]:
        """The latest checkpoint taken before each turn the conversation still has."""
        store = self.store_for(folder)
        if store is None:
            return {}
        found: dict[int, Checkpoint] = {}
        for cp in await asyncio.to_thread(store.list_checkpoints, session.id):
            if cp.kind == "turn" and 1 <= cp.turn <= len(session.turns):
                found.setdefault(cp.turn, cp)
        return found

    async def rewind(
        self, session: DevSession, folder: str, checkpoint_id: str, scope: str = "both"
    ) -> RewindResult:
        """Go back to a checkpoint. The caller saves *session* afterwards.

        Args:
            session: The conversation; ``conversation`` and ``both`` cut its turns.
            folder: The folder the session works in.
            checkpoint_id: A checkpoint of this session.
            scope: ``code``, ``conversation`` or ``both``.

        Raises:
            CheckpointError: The scope or checkpoint is unknown, or git failed.
        """
        store = self.store_for(folder)
        if scope not in REWIND_SCOPES or store is None:
            raise CheckpointError("Unknown scope" if store else "Checkpoints need git")
        checkpoint = await asyncio.to_thread(store.get, checkpoint_id)
        if checkpoint is None or checkpoint.session_id != session.id:
            raise CheckpointError("Unknown checkpoint")

        restored = deleted = undo = turns_kept = None
        prompt = ""
        if scope in ("code", "both"):
            items = await asyncio.to_thread(store.list_checkpoints, session.id)
            result = await asyncio.to_thread(store.restore, checkpoint_id)
            restored, deleted, undo = result.restored, result.deleted, result.undo
            _mark_rewound(session, items, checkpoint)
        if scope in ("conversation", "both"):
            # A turn checkpoint is taken before its turn: keep the turns before it.
            cut = session.rewind_to(checkpoint.turn - 1)
            turns_kept = len(session.turns)
            prompt = cut[0].prompt if cut else ""
        return RewindResult(
            scope=scope,
            checkpoint=checkpoint,
            restored=restored,
            deleted=deleted,
            undo=undo,
            turns_kept=turns_kept,
            prompt=prompt,
        )

    async def undo_rewind(self, session: DevSession, folder: str) -> RewindResult | None:
        """Bring back the files the last rewind or undo replaced; ``None`` if there was none."""
        store = self.store_for(folder)
        items = await asyncio.to_thread(store.list_checkpoints, session.id) if store else []
        last = next((cp for cp in items if cp.kind == "rewind"), None)
        return await self.rewind(session, folder, last.id, "code") if last else None

    async def undo_last_turn(
        self, session: DevSession, folder: str, *, force: bool = False
    ) -> UndoResult:
        """Take back the files of the latest turn that changed any.

        Only that turn's files are touched. If one was changed since the turn
        ended, nothing happens unless *force* is set. The conversation stays.
        The caller saves *session* afterwards.

        Raises:
            CheckpointError: git is missing or failed.
        """
        store = self.store_for(folder)
        if store is None:
            raise CheckpointError("Undo needs git")
        undone = _undone(session)
        turns = [
            pair
            for pair in await asyncio.to_thread(store.turns_with_changes, session.id)
            if pair[0].id not in undone
        ]
        if not turns:
            return UndoResult()
        start, end = turns[0]
        result = await asyncio.to_thread(store.revert, start, end, force=force)
        if result.conflicts:
            return UndoResult(turn=start.turn, conflicts=result.conflicts, remaining=len(turns))
        session.metadata[UNDONE_KEY] = {**undone, start.id: time.time()}
        return UndoResult(
            turn=start.turn,
            restored=result.restored,
            deleted=result.deleted,
            remaining=len(turns) - 1,
        )


def _undone(session: DevSession) -> dict[str, float]:
    raw = session.metadata.get(UNDONE_KEY)
    return dict(raw) if isinstance(raw, dict) else {}


def _mark_rewound(session: DevSession, items: list[Checkpoint], target: Checkpoint) -> None:
    """After the folder went back to *target*: later turns are undone, earlier marks return."""
    marks = {cp: at for cp, at in _undone(session).items() if at < target.created_at}
    now = time.time()
    for cp in items:
        if cp.kind == "turn" and (cp.id == target.id or cp.created_at > target.created_at):
            marks[cp.id] = now
    session.metadata[UNDONE_KEY] = marks
