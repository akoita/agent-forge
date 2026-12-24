"""The terminal's ``/undo`` and ``/rewind``: arguments and wording only.

What they do is in :mod:`agent_forge.workspace_history`, shared with Studio.
"""

from __future__ import annotations

from typing import TYPE_CHECKING, Any

from agent_forge.workspace_history import CheckpointError

if TYPE_CHECKING:
    from agent_forge.agent.session import DevSession
    from agent_forge.workspace_history import RewindResult, WorkspaceHistory

REWIND_USAGE = "Usage: /rewind [<turn> [--code | --conversation] | undo]"
_SCOPE_FLAGS = {"--code": "code", "--conversation": "conversation"}


async def undo_command(
    history: WorkspaceHistory, session: DevSession, *, force: bool
) -> tuple[str, dict[str, Any]]:
    """Run ``/undo`` and return its text and payload."""
    try:
        result = await history.undo_last_turn(session, session.repo_path, force=force)
    except CheckpointError as exc:
        return f"Undo failed: {exc}", {"reverted": False, "reason": "error"}
    if result.turn is None:
        return "Nothing to undo in this session.", {"reverted": False, "reason": "empty"}
    if result.conflicts:
        return (
            f"Undo blocked: modified since turn {result.turn}: {', '.join(result.conflicts)}. "
            "Re-run with /undo --force to overwrite.",
            {"reverted": False, "reason": "conflict", "conflicts": result.conflicts},
        )
    return (
        f"Undid turn {result.turn} workspace changes "
        f"({_files(result.restored, result.deleted)}). /rewind undo brings them back.",
        {
            "reverted": True,
            "turn": result.turn,
            "restored": result.restored,
            "removed": result.deleted,
            "remaining_undo_steps": result.remaining,
        },
    )


async def rewind_command(
    history: WorkspaceHistory, session: DevSession, args: list[str]
) -> tuple[str, RewindResult | None]:
    """Run ``/rewind`` and return its text, and the result when something was rewound."""
    points = await history.turn_checkpoints(session, session.repo_path)
    if not args:
        return _list_turns(session, set(points)), None
    try:
        if args == ["undo"]:
            result = await history.undo_rewind(session, session.repo_path)
            if result is None:
                return "No rewind or undo to take back.", None
            files = _files(result.restored or [], result.deleted or [])
            return f"Took back the last rewind of the files ({files}).", result
        turn, scope = _parse(args)
        if turn is None:
            return REWIND_USAGE, None
        point = points.get(turn)
        if point is None:
            return f"Turn {turn} has no checkpoint. Type /rewind to list the turns.", None
        result = await history.rewind(session, session.repo_path, point.id, scope)
    except CheckpointError as exc:
        return f"Rewind failed: {exc}", None
    return _describe(turn, result), result


def _parse(args: list[str]) -> tuple[int | None, str]:
    scopes = [_SCOPE_FLAGS[arg] for arg in args if arg in _SCOPE_FLAGS]
    rest = [arg for arg in args if arg not in _SCOPE_FLAGS]
    if len(rest) != 1 or not rest[0].isdecimal() or len(scopes) > 1:
        return None, ""
    return int(rest[0]), scopes[0] if scopes else "both"


def _list_turns(session: DevSession, points: set[int]) -> str:
    if not session.turns:
        return "No turns to rewind yet."
    lines = ["Turns (/rewind <turn> goes back to before it):"]
    for number, turn in enumerate(session.turns, start=1):
        first = next(iter(turn.prompt.strip().splitlines()), "")
        note = "" if number in points else " (no checkpoint)"
        lines.append(f"  {number}. {first[:80]}{note}")
    return "\n".join(lines)


def _describe(turn: int, result: RewindResult) -> str:
    parts = []
    if result.restored is not None:
        parts.append(_files(result.restored, result.deleted or []))
    if result.turns_kept is not None:
        kept = result.turns_kept
        parts.append(f"conversation back to turn {kept}" if kept else "conversation cleared")
    lines = [f"Rewound to before turn {turn}: {'; '.join(parts)}."]
    if result.prompt:
        lines.append(f"The prompt was: {result.prompt}")
    if result.undo is not None:
        lines.append("/rewind undo brings the files back.")
    return "\n".join(lines)


def _files(restored: list[str], deleted: list[str]) -> str:
    parts = []
    if restored:
        parts.append(f"restored {', '.join(restored)}")
    if deleted:
        parts.append(f"removed {', '.join(deleted)}")
    return "; ".join(parts) or "no file changes"
