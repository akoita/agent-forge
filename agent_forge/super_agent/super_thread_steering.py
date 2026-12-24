"""Steer running Super-Agent threads: message, retry, approve and cancel."""

from __future__ import annotations

import asyncio
import contextlib
import logging
from typing import TYPE_CHECKING, Any

from agent_forge.llm.model_choice import model_providers
from agent_forge.orchestration.super_agent import (
    START_SNAPSHOT_KEY,
    AttentionBudget,
    InvalidTicketTransitionError,
    TicketLedger,
    TicketState,
)
from agent_forge.orchestration.super_agent_dispatcher import (
    FOLLOW_UPS_KEY,
)
from agent_forge.orchestration.super_agent_store import (
    close_settled_inbox_items,
)
from agent_forge.orchestration.super_agent_work import CHECK_FAILED_KEY
from agent_forge.super_agent.checkout_snapshot import keep_snapshot
from agent_forge.super_agent.cut_threads import (
    CUT_OFF_KEY,
    PARTIAL_COMMIT_KEY,
    continue_note,
    keep_cut_work,
    kept_start,
)
from agent_forge.super_agent.ownership import acts_on_threads
from agent_forge.super_agent.super_thread_state import (
    _BUDGET_WAIT_KEY,
    _QUEUED_STATES,
    _RESUME_NOTE,
    _STALE_DETAIL,
    _STATUS_BY_STATE,
    REPLACED_BRANCH_KEY,
    ThreadError,
    _short,
    _ThreadServiceState,
)

if TYPE_CHECKING:
    from pathlib import Path

    from agent_forge.orchestration.super_agent import Ticket


_logger = logging.getLogger(__name__)

_FOLLOW_UP = " (follow-up)"


def _waits_for_approval(ticket: Ticket) -> bool:
    """Whether only the user may let *ticket* run: not when its check merely failed."""
    return ticket.state == TicketState.BLOCKED_ON_HUMAN and (
        not ticket.blocked_reason or ticket.metadata.get(CHECK_FAILED_KEY) != ticket.blocked_reason
    )


def _is_newest_instruction(ticket: Ticket, note: str) -> bool:
    """Whether *note* repeats the last follow-up the thread's current run was given."""
    given = [str(item).strip() for item in ticket.metadata.get(FOLLOW_UPS_KEY) or []]
    # Messages that waited together were delivered as one, a line each.
    return bool(given) and (note == given[-1] or note in given[-1].splitlines())


class ThreadSteeringMixin(_ThreadServiceState):
    """Steer running Super-Agent threads: message, retry, approve and cancel."""

    # -- steering --------------------------------------------------------

    @acts_on_threads
    async def message_thread(
        self, root: Path, ticket_id: str, text: str, *, by_user: bool = True
    ) -> dict[str, Any]:
        """Give a thread a follow-up instruction.

        A thread that has not run yet takes the note at once. A finished one,
        including one already applied or merged, runs again in place with the
        note, from the user's files as they are now. A running one queues it for
        when its attempt ends, unless the attempt already has that same instruction as
        its newest, or it already waits. A failed or cancelled thread continues in a new
        thread. A thread waiting for approval runs only when the user sends
        the message (``by_user``); the supervisor's note waits for that approval.
        One that stopped because its check failed was already allowed to run, so
        the supervisor's message runs it again, like a finished one.

        Raises:
            ThreadError: The text is empty or the thread does not exist.
        """
        note = text.strip()
        if not note:
            raise ThreadError("The message is empty.", status_code=400)
        ledger = await asyncio.to_thread(self._load, root)
        ticket = self._get(ledger, ticket_id)
        rt = self._rt(ticket.ticket_id)
        notes = [*list(ticket.metadata.get(FOLLOW_UPS_KEY) or []), note]

        live = rt.task is not None and not rt.task.done()
        if not live:
            ticket = await self._settle_cut_run(root, ledger, ticket)
        if live:
            return self._queue_message(ticket, note)

        if ticket.state in (TicketState.FAILED, TicketState.CANCELLED):
            return await self._continue_ended(root, ticket, note)

        update: dict[str, Any] = {FOLLOW_UPS_KEY: notes}
        rerun = (TicketState.READY_FOR_REVIEW, TicketState.CONFLICT, TicketState.INTEGRATED)
        if ticket.state in rerun:
            # A re-run starts again from the user's files as they are now, which hold
            # this thread's own work once it was applied or merged (#633). An earlier
            # resolution's start no longer holds.
            update.update(await self._rerun_start(root, ticket))
            if ticket.branch:
                # Superseded once the re-run commits its own branch (see _after_run).
                update[REPLACED_BRANCH_KEY] = ticket.branch
            ledger.transition_ticket(
                ticket.ticket_id,
                TicketState.BLOCKED_ON_HUMAN,
                blocked_reason="Re-running with a follow-up instruction.",
                metadata_update=update,
            )
            ticket = ledger.transition_ticket(
                ticket.ticket_id, TicketState.ADMITTED, blocked_reason="", verification_summary=""
            )
        elif _waits_for_approval(ticket) and not by_user:
            rt.pending_notes.append(note)
            rt.add("state", f"Note saved until you approve: {_short(note)}")
            self._changed.set()
            return {**self._summary(ticket), "outcome": "held"}
        elif ticket.state == TicketState.BLOCKED_ON_HUMAN:
            notes = [*notes[:-1], *rt.pending_notes, note]
            rt.pending_notes.clear()
            update = {FOLLOW_UPS_KEY: notes}
            ledger.transition_ticket(
                ticket.ticket_id, TicketState.ADMITTED, blocked_reason="", metadata_update=update
            )
            self._close_ticket_inbox(ledger, ticket.ticket_id, note)
            ticket = ledger.get_ticket(ticket.ticket_id)
        else:
            ticket = self._annotate(ledger, ticket, update)
        rt.add("state", f"Follow-up: {_short(note)}")
        if ticket.state == TicketState.ADMITTED:
            self._launch(root, ticket.ticket_id, ticket.parent_input_id, None, None)
        self._changed.set()
        return {**self._summary(ledger.get_ticket(ticket.ticket_id)), "outcome": "rerun"}

    async def _settle_cut_run(self, root: Path, ledger: TicketLedger, ticket: Ticket) -> Ticket:
        """End a run that a killed or closed program left open, keeping its work."""
        if ticket.state not in (TicketState.DISPATCHED, TicketState.VERIFYING):
            return ticket
        kept = await keep_cut_work(root, self._config(), ticket)
        return ledger.transition_ticket(
            ticket.ticket_id, TicketState.FAILED, blocked_reason=_STALE_DETAIL, **kept
        )

    def _queue_message(self, ticket: Ticket, note: str) -> dict[str, Any]:
        """Keep *note* until the running attempt ends, unless that attempt has it already."""
        rt = self._rt(ticket.ticket_id)
        if note in rt.pending_notes or _is_newest_instruction(ticket, note):
            # Delivering it again would restart finished work for nothing.
            rt.add("state", f"Not sent again, this run already has it: {_short(note)}")
            outcome = "repeat"
        else:
            rt.pending_notes.append(note)
            rt.add("state", f"Message queued: {_short(note)}")
            outcome = "queued"
        self._changed.set()
        return {**self._summary(ticket), "outcome": outcome}

    @acts_on_threads
    async def withdraw_message(self, root: Path, ticket_id: str, text: str = "") -> dict[str, Any]:
        """Remove a message that waits for a thread, so the thread never gets it.

        Args:
            root: The workspace folder.
            ticket_id: The thread it was sent to.
            text: The waiting message. Without it, every waiting message goes.

        Raises:
            ThreadError: The message does not wait, for example because the
                thread already got it.
        """
        ledger = await asyncio.to_thread(self._load, root)
        ticket = self._get(ledger, ticket_id)
        rt = self._rt(ticket.ticket_id)
        note = text.strip()
        gone = [waiting for waiting in rt.pending_notes if not note or waiting == note]
        if not gone:
            raise ThreadError("No such message is waiting. The thread may already have it.")
        rt.pending_notes = [waiting for waiting in rt.pending_notes if waiting not in gone]
        for waiting in gone:
            rt.add("state", f"Message removed: {_short(waiting)}")
        self._changed.set()
        return self._summary(ticket)

    @acts_on_threads
    async def retry_thread(
        self, root: Path, ticket_id: str, *, model: str | None = None, fresh: bool = False
    ) -> dict[str, Any]:
        """Run a failed or cancelled thread again, as a new thread with the same instructions.

        A thread that a per-run limit stopped, or that was cut off when Agent
        Forge stopped, continues from its work so far, with a fresh budget,
        unless *fresh* asks to start over.

        Args:
            root: The workspace folder.
            ticket_id: The failed or cancelled thread.
            model: A model to run on, such as one picked from the recovery card.
                Without it, the run uses the model picked in Studio now.
            fresh: Start from the current branch, dropping the stopped run's work.

        Raises:
            ThreadError: The thread did not fail or get cancelled, or the model
                is not configured.
        """
        ledger = await asyncio.to_thread(self._load, root)
        ticket = self._get(ledger, ticket_id)
        rt = self._runtime.get(ticket.ticket_id)
        if rt is None or not rt.live:
            ticket = await self._settle_cut_run(root, ledger, ticket)
        if ticket.state not in (TicketState.FAILED, TicketState.CANCELLED):
            raise ThreadError("Only a failed or cancelled thread can be retried.")
        provider: str | None = None
        if model:
            cfg = self._config()
            providers = model_providers(cfg).get(model, []) if cfg is not None else []
            if not providers:
                raise ThreadError(f"The model {model} is not set up in this Studio.")
            provider = providers[0]
        partial = str(ticket.metadata.get(PARTIAL_COMMIT_KEY) or "")
        cut_off = bool(ticket.metadata.get(CUT_OFF_KEY))
        resume = (cut_off or bool(ticket.metadata.get("stopped_on_limit"))) and not fresh
        instructions = ticket.goal
        metadata: dict[str, Any] = {"retry_of": ticket.ticket_id}
        if resume and partial:
            metadata["resume_from"] = partial
            note = _RESUME_NOTE.format(reason=ticket.blocked_reason or "a limit")
            instructions = f"{ticket.goal}\n\n{note}"
        if resume and cut_off:
            instructions = f"{ticket.goal}\n\n{self._continue_note(ticket)}"
            metadata.update(kept_start(ticket))
        again = await self.start_thread(
            root,
            title=ticket.title,
            instructions=instructions,
            kind=ticket.kind.value,
            scope=list(ticket.scope_globs),
            provider=provider,
            model=model if provider else None,
            source="retry",
            metadata=metadata,
        )
        self._retried.add(ticket.ticket_id)
        self._rt(ticket.ticket_id).add(
            "state",
            "Continued as a new thread from its work so far"
            if resume and partial
            else "Retried as a new thread",
        )
        return {**again, "outcome": "new_thread", "continues": ticket.ticket_id}

    def _continue_note(self, ticket: Ticket) -> str:
        return continue_note(ticket, self._worker_messages(ticket))

    async def _continue_ended(self, root: Path, ticket: Ticket, note: str) -> dict[str, Any]:
        """Start a follow-up thread for an ended *ticket*, carrying its goal as context.

        When the thread was cut off, the new one starts from its files and steps.
        """
        context = (
            f"Earlier thread '{ticket.title}' ({ticket.ticket_id}) had this goal:\n{ticket.goal}"
        )
        if ticket.blocked_reason:
            context += f"\nIt ended with: {ticket.blocked_reason}"
        if ticket.state == TicketState.INTEGRATED:
            context += "\nIts changes are already merged."
        metadata: dict[str, Any] = {}
        if ticket.metadata.get(CUT_OFF_KEY):
            context += f"\n{self._continue_note(ticket)}"
            metadata = kept_start(ticket)
        title = ticket.title if ticket.title.endswith(_FOLLOW_UP) else ticket.title + _FOLLOW_UP
        follow = await self.start_thread(
            root,
            title=title,
            instructions=f"{note}\n\n{context}",
            kind=ticket.kind.value,
            scope=list(ticket.scope_globs),
            source="follow_up",
            metadata=metadata,
        )
        self._rt(ticket.ticket_id).add("state", f"Continued in thread {follow['id']}")
        return {**follow, "outcome": "new_thread", "continues": ticket.ticket_id}

    async def _rerun_start(self, root: Path, ticket: Ticket) -> dict[str, Any]:
        """Metadata that makes a re-run start from the user's files as they are now."""
        update: dict[str, Any] = {
            "resume_from": "",
            "apply_base": "",
            START_SNAPSHOT_KEY: "",
            "integration_status": "",
            "pr_url": "",
        }
        start = await self._starting_point(root, ticket.kind, {}) or {}
        snapshot = str(start.get(START_SNAPSHOT_KEY) or "")
        if snapshot:
            update[START_SNAPSHOT_KEY] = snapshot
            await asyncio.to_thread(keep_snapshot, root, ticket.ticket_id, snapshot)
        return update

    @staticmethod
    def _annotate(ledger: TicketLedger, ticket: Ticket, update: dict[str, Any]) -> Ticket:
        """Add follow-ups to a ticket that has not run yet, without a state change."""
        if ticket.state == TicketState.ADMITTED:
            ledger.transition_ticket(
                ticket.ticket_id, TicketState.BLOCKED_ON_HUMAN, metadata_update=update
            )
            return ledger.transition_ticket(ticket.ticket_id, TicketState.ADMITTED)
        return ticket

    @staticmethod
    def _close_ticket_inbox(ledger: TicketLedger, ticket_id: str, note: str) -> None:
        budget = AttentionBudget()
        for item in ledger.list_inbox(unresolved_only=True):
            if ticket_id in item.ticket_ids:
                with contextlib.suppress(KeyError):
                    budget.resolve_item(ledger, item.item_id, "approve", resolution_note=note)

    @acts_on_threads
    async def approve_thread(self, root: Path, ticket_id: str) -> dict[str, Any]:
        """Let a thread that waits for approval run."""
        ledger = await asyncio.to_thread(self._load, root)
        ticket = self._get(ledger, ticket_id)
        rt = self._rt(ticket.ticket_id)
        idle_queued = ticket.state in _QUEUED_STATES and (rt.task is None or rt.task.done())
        if ticket.state != TicketState.BLOCKED_ON_HUMAN and not idle_queued:
            raise ThreadError("This thread is not waiting for approval.")
        if ticket.state == TicketState.BLOCKED_ON_HUMAN:
            notes = [*list(ticket.metadata.get(FOLLOW_UPS_KEY) or []), *rt.pending_notes]
            rt.pending_notes.clear()
            ticket = ledger.transition_ticket(
                ticket.ticket_id,
                TicketState.ADMITTED,
                blocked_reason="",
                metadata_update={FOLLOW_UPS_KEY: notes, _BUDGET_WAIT_KEY: False},
            )
        self._close_ticket_inbox(ledger, ticket.ticket_id, "approved")
        rt.add("state", "Approved to run")
        self._launch(root, ticket.ticket_id, ticket.parent_input_id, None, None)
        self._changed.set()
        return self._summary(ledger.get_ticket(ticket.ticket_id))

    # -- stopping and integrating ---------------------------------------

    @acts_on_threads
    async def cancel_thread(self, root: Path, ticket_id: str) -> dict[str, Any]:
        """Stop a thread. A running worker is cancelled; its worktree is removed.

        Raises:
            ThreadError: The thread already finished for good.
        """
        ledger = await asyncio.to_thread(self._load, root)
        ticket = self._get(ledger, ticket_id)
        rt = self._rt(ticket.ticket_id)
        rt.pending_notes.clear()
        task = rt.task
        if task is not None and not task.done():
            task.cancel()
            with contextlib.suppress(asyncio.CancelledError, Exception):
                await task
            ledger = await asyncio.to_thread(self._load, root)
            ticket = ledger.get_ticket(ticket.ticket_id)
        if ticket.state not in (
            TicketState.CANCELLED,
            TicketState.INTEGRATED,
            TicketState.FAILED,
        ):
            try:
                ledger.transition_ticket(
                    ticket.ticket_id, TicketState.CANCELLED, blocked_reason="Cancelled"
                )
            except InvalidTicketTransitionError as exc:
                raise ThreadError(str(exc)) from exc
        elif ticket.state != TicketState.CANCELLED and task is None:
            raise ThreadError(f"This thread already ended ({_STATUS_BY_STATE[ticket.state]}).")
        await asyncio.to_thread(close_settled_inbox_items, ledger)
        rt.add("state", "Cancelled")
        self._changed.set()
        # A stopped thread frees its budget, so a queued one can start (run 3).
        await self._start_waiting(root)
        return self._summary(ledger.get_ticket(ticket.ticket_id))
