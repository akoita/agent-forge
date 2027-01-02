"""Keep the finished steps of a turn whose program was killed.

A turn is recorded in its session when it ends. Until then the session names
the turn's run, and the run's journal holds each step as soon as it finishes.
When the session is loaded and the program that ran the turn is gone, the turn
is recorded from that journal: the user sees its steps, and the next message
continues from them.
"""

from __future__ import annotations

import re
import uuid
from contextlib import contextmanager
from datetime import UTC, datetime
from typing import TYPE_CHECKING, Any

from agent_forge.agent import persistence
from agent_forge.agent.journal import JOURNAL_FILENAME, reconcile_run_from_journal
from agent_forge.agent.models import AgentConfig, AgentRun, RunState
from agent_forge.agent.open_calls import finished_steps
from agent_forge.llm.base import Message, Role
from agent_forge.observability import get_logger
from agent_forge.orchestration.folder_lock import (
    FolderBusyError,
    FolderHold,
    hold_folder,
    is_held,
)

if TYPE_CHECKING:
    from collections.abc import Callable, Iterator
    from pathlib import Path

    from agent_forge.agent.session import DevSession

logger = get_logger("cut_turn")

PENDING_TURN_KEY = "pending_turn"
"""Session metadata key for the turn in flight, saved before its run starts."""

CUT_OFF_STATE = "interrupted"
"""State of a recorded turn that ended because its program did."""

_SHOWN_STEPS = 10

#: The runs of this process's unfinished turns. The hold tells every other
#: program that the turn is alive; the system drops it when this one dies.
_holds: dict[str, FolderHold] = {}


def begin_turn(dev: DevSession, prompt: str, *, role: str = "", run_id: str = "") -> str:
    """Note on *dev* that a turn starts, and return the id its run must have.

    The caller saves the session next, and calls :func:`end_turn` however the
    turn ends. :meth:`DevSession.prepare_next_run` uses the id by itself.
    """
    end_turn(dev)
    run_id = run_id or str(uuid.uuid4())
    pending = {
        "prompt": prompt,
        "started_at": datetime.now(UTC).isoformat(),
        "run_id": run_id,
    }
    if role:
        pending["role"] = role
    dev.metadata[PENDING_TURN_KEY] = pending
    try:
        persistence.make_private(persistence._default_runs_dir())
        _holds[run_id] = hold_folder(_run_dir(run_id))
    except (OSError, FolderBusyError) as exc:
        logger.warning("turn_not_held", run_id=run_id, error=str(exc))
    return run_id


@contextmanager
def turn_in_flight(
    dev: DevSession,
    prompt: str,
    save: Callable[[], object],
    *,
    role: str = "",
    run_id: str = "",
) -> Iterator[None]:
    """Keep the turn run in this ``with`` block safe from a killed program."""
    begin_turn(dev, prompt, role=role, run_id=run_id)
    try:
        save()
        yield
    finally:
        if end_turn(dev):
            save()


def end_turn(dev: DevSession) -> bool:
    """Forget the turn in flight; ``True`` when there was one, so *dev* needs saving."""
    pending = dev.metadata.pop(PENDING_TURN_KEY, None)
    if pending is None:
        return False
    hold = _holds.pop(_pending_run_id(pending), None)
    if hold is not None:
        hold.release()
    return True


def close_turn(dev: DevSession, *, journals: Path | None = None) -> bool:
    """End the turn in flight, and keep its finished steps when it was not recorded.

    For a caller whose run can end without returning, because it was stopped or
    it failed. A turn that never started a run leaves nothing.

    Args:
        dev: The session of the turn.
        journals: The folder of run journals, when it is not the default one.

    Returns:
        Whether there was a turn in flight, so *dev* needs saving.
    """
    pending = dev.metadata.get(PENDING_TURN_KEY)
    if not end_turn(dev):
        return False
    run_id = _pending_run_id(pending)
    if isinstance(pending, dict) and not any(turn.run_id == run_id for turn in dev.turns):
        run = _saved_run(dev, run_id, journals)
        if run is not None:
            _record_cut_turn(dev, pending, run)
    return True


def pending_run_id(dev: DevSession) -> str:
    """The run id of *dev*'s turn in flight, or ``""``."""
    return _pending_run_id(dev.metadata.get(PENDING_TURN_KEY))


def recover_cut_turn(dev: DevSession, *, journals: Path | None = None) -> bool:
    """Record the turn a killed program left in flight, with its finished steps.

    A turn that still runs, here or in another program, is left alone.

    Args:
        dev: The session, as it was saved.
        journals: The folder of run journals, when it is not the default one.

    Returns:
        Whether *dev* changed. The caller decides when to save it.
    """
    pending = dev.metadata.get(PENDING_TURN_KEY)
    if not isinstance(pending, dict):
        return False
    run_id = _pending_run_id(pending)
    if run_id and is_held(_run_dir(run_id)):
        return False
    dev.metadata.pop(PENDING_TURN_KEY)
    prompt = str(pending.get("prompt") or "")
    if not prompt or (run_id and any(turn.run_id == run_id for turn in dev.turns)):
        return True  # it was recorded just before the program ended
    run = _saved_run(dev, run_id, journals) or _run_without_steps(dev, prompt, run_id)
    _record_cut_turn(dev, pending, run)
    return True


def _record_cut_turn(dev: DevSession, pending: dict[str, Any], run: AgentRun) -> None:
    turn = dev.record_turn(
        prompt=str(pending.get("prompt") or ""), run=run, started_at=_started_at(pending)
    )
    if run.state in (RunState.PENDING, RunState.RUNNING):
        turn.state = CUT_OFF_STATE
        dev.metadata["last_outcome"] = "stopped"
    if pending.get("role"):
        from agent_forge.super_agent.turn_roles import keep_turn_role

        keep_turn_role(dev, str(pending["role"]))


def cut_turn_text(dev: DevSession) -> str:
    """What a terminal shows when *dev*'s last turn was cut off, or ``""``."""
    last = dev.turns[-1] if dev.turns else None
    if last is None or last.state != CUT_OFF_STATE:
        return ""
    steps = finished_steps(dev.messages[last.message_start_index : last.message_end_index])
    lines = [f"The last turn was cut off when Agent Forge stopped: {last.prompt}"]
    if steps:
        lines.append(f"Finished steps kept: {len(steps)}")
        if len(steps) > _SHOWN_STEPS:
            lines.append(f"  ... {len(steps) - _SHOWN_STEPS} earlier")
        lines.extend(f"  - {step}" for step in steps[-_SHOWN_STEPS:])
    lines.append("Files it changed stay changed. Send a message to continue.")
    return "\n".join(lines)


def _pending_run_id(pending: Any) -> str:
    raw = pending.get("run_id") if isinstance(pending, dict) else None
    # It names a folder, and the session file may have been edited.
    return raw if isinstance(raw, str) and re.fullmatch(r"[\w-]+", raw) else ""


def _run_dir(run_id: str) -> Path:
    return persistence._default_runs_dir() / run_id


def _saved_run(dev: DevSession, run_id: str, journals: Path | None) -> AgentRun | None:
    """The cut run with every step its journal holds, or ``None`` when it saved none."""
    if not run_id:
        return None
    try:
        run = persistence.load_run(run_id)
        folder = journals / run_id if journals is not None else _run_dir(run_id)
        reconcile_run_from_journal(run, folder / JOURNAL_FILENAME)
    except (OSError, ValueError, KeyError, TypeError) as exc:
        logger.warning("cut_turn_unreadable", run_id=run_id, error=str(exc))
        return None
    # A run continues its session's conversation, so it can only be longer.
    return run if len(run.messages) > len(dev.messages) else None


def _run_without_steps(dev: DevSession, prompt: str, run_id: str) -> AgentRun:
    return AgentRun(
        task=prompt,
        repo_path=dev.repo_path,
        config=AgentConfig(
            provider=dev.provider,
            model=dev.model,
            profile_id=dev.profile_id,
            approval_mode=dev.approval_mode,
        ),
        id=run_id or str(uuid.uuid4()),
        messages=[*dev.messages, Message(role=Role.USER, content=prompt)],
        tool_invocations=list(dev.tool_invocations),
    )


def _started_at(pending: dict[str, Any]) -> datetime | None:
    try:
        return datetime.fromisoformat(str(pending.get("started_at")))
    except ValueError:
        return None
