"""Keep the work of a thread whose program was killed, so the next run continues from it.

The killed run leaves its worktree behind with uncommitted changes. They are
committed on the thread's own branch; the user's files are never touched.
"""

from __future__ import annotations

import logging
from typing import TYPE_CHECKING, Any

from agent_forge.agent.open_calls import finished_steps
from agent_forge.orchestration.super_agent import START_SNAPSHOT_KEY, TicketState
from agent_forge.orchestration.worktree import WorktreeManager
from agent_forge.super_agent.super_thread_state import ANSWER_KINDS

if TYPE_CHECKING:
    from pathlib import Path

    from agent_forge.config import ForgeConfig
    from agent_forge.llm.base import Message
    from agent_forge.orchestration.super_agent import Ticket

_logger = logging.getLogger(__name__)

THREAD_PREFIX = "agent-forge/super"
PARTIAL_COMMIT_KEY = "partial_commit"
CUT_OFF_KEY = "cut_off"
"""Ticket metadata: the run ended because Agent Forge was killed or closed."""

_MAX_STEPS = 40
_KEPT_WORK_NOTE = (
    "An earlier run of this task was cut off when Agent Forge stopped. Its work so far is "
    "already in this checkout. Check what is done with git diff HEAD~1 and the files "
    "themselves, then finish the remaining work and run the tests."
)
_NO_WORK_NOTE = (
    "An earlier run of this task was cut off when Agent Forge stopped. It left no file changes."
)


def thread_worktrees(root: Path, cfg: ForgeConfig | None) -> WorktreeManager:
    """The manager of the worktrees that threads of *root* run in."""
    return WorktreeManager(
        root,
        worktrees_root=(cfg.super_agent.worktree_root or None) if cfg is not None else None,
        branch_prefix=(
            cfg.super_agent.worktree_branch_prefix if cfg is not None else THREAD_PREFIX
        ),
    )


async def keep_cut_work(root: Path, cfg: ForgeConfig | None, ticket: Ticket) -> dict[str, Any]:
    """Commit what the cut run of *ticket* left, and return the ticket fields to store.

    Returns:
        ``branch`` and ``metadata_update`` for the ticket's change of state.
    """
    branch, commit = "", ""
    try:
        manager = thread_worktrees(root, cfg)
        if ticket.kind in ANSWER_KINDS:
            pass  # its changes are discarded, only its answer counts
        elif ticket.state == TicketState.VERIFYING and ticket.branch:
            # The worker had finished and committed; only the check was cut.
            branch, commit = ticket.branch, await manager.revision(ticket.branch)
        else:
            run_id = f"{ticket.ticket_id}-a{ticket.attempts}"
            base = str(ticket.metadata.get(START_SNAPSHOT_KEY) or "") or None
            if await manager.adopt(run_id, base_ref=base) is not None:
                kept = await manager.finalize(
                    run_id,
                    commit_message=f"wip: super-agent({ticket.ticket_id}): {ticket.title[:60]}",
                )
                if kept.has_changes and kept.commit_sha:
                    branch, commit = kept.branch, kept.commit_sha
    except Exception as exc:  # noqa: BLE001 — the thread can still start over
        _logger.warning("Could not keep the work of thread %s: %s", ticket.ticket_id, exc)
        branch, commit = "", ""
    return {
        "branch": branch,
        "metadata_update": {PARTIAL_COMMIT_KEY: commit, CUT_OFF_KEY: True},
    }


def kept_start(ticket: Ticket) -> dict[str, Any]:
    """Metadata that makes the next run start from the cut run's files, if it left any."""
    commit = str(ticket.metadata.get(PARTIAL_COMMIT_KEY) or "")
    if not commit:
        return {}
    # The change is still measured from the user's files that the cut run began from.
    snapshot = str(ticket.metadata.get(START_SNAPSHOT_KEY) or "")
    return {"resume_from": commit, **({START_SNAPSHOT_KEY: snapshot} if snapshot else {})}


def continue_note(ticket: Ticket, messages: list[Message]) -> str:
    """What the next run is told about the cut run of *ticket* and its *messages*."""
    note = _KEPT_WORK_NOTE if ticket.metadata.get(PARTIAL_COMMIT_KEY) else _NO_WORK_NOTE
    steps = finished_steps(messages)
    if not steps:
        return note
    lines = [note, "Steps it finished, oldest first:"]
    if len(steps) > _MAX_STEPS:
        lines.append(f"- ({len(steps) - _MAX_STEPS} earlier steps)")
    lines.extend(f"- {step}" for step in steps[-_MAX_STEPS:])
    return "\n".join(lines)
