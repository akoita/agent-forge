"""Parallel worktree worker dispatcher, independent verification gate, and conflict remediation."""

from __future__ import annotations

import asyncio
import contextlib
from typing import TYPE_CHECKING, Any, Literal

from agent_forge.agent.approvals import ApprovalGate
from agent_forge.orchestration.events import Event, EventBus, EventType
from agent_forge.orchestration.lanes import ask_person_to_land, needs_person_to_land
from agent_forge.orchestration.super_agent import (
    _ANSWER_KINDS,
    _READ_ONLY_KINDS,
    START_SNAPSHOT_KEY,
    AttentionBudget,
    Ticket,
    TicketKind,
    TicketLedger,
    TicketState,
    scopes_overlap,
)
from agent_forge.orchestration.super_agent_store import keep_ticket_change
from agent_forge.orchestration.super_agent_work import (
    _MAX_WORKER_ANSWER,
    CHECK_COMMAND_KEY,
    CHECK_FAILED_KEY,
    CHECK_OUTPUT_KEY,
    CHECK_TIMED_OUT_REASON,
    FOLLOW_UPS_KEY,
    GRANTED_HOSTS_KEY,
    INPUT_CHECK_KEY,
    NO_CHANGE_SUMMARY,
    NO_VERIFIER_SUMMARY,
    PART_UNCHECKED_SUMMARY,
    REPORTED_PROBLEMS_KEY,
    UNVERIFIED_REASON,
    USAGE_COMPLETION_TOKENS_KEY,
    USAGE_COST_KEY,
    USAGE_PROMPT_TOKENS_KEY,
    ConflictContext,
    ConflictRemediatorFn,
    DispatchBatchResult,
    SubagentTicketWorker,
    TicketDispatchOutcome,
    TicketExecutionContext,
    TicketVerificationResult,
    TicketVerifierFn,
    TicketWorkerFn,
    WorkerExecutionResult,
    _failure_detail,
    _git_sync,
    _review_bundle_summary,
    check_output_tail,
    is_unverified,
    verify_patch_independently,
    worker_session_id,
)
from agent_forge.orchestration.worktree import IntegrationResult, WorktreeManager
from agent_forge.tools.report_problem import has_environment_problem

if TYPE_CHECKING:
    from collections.abc import Callable, Collection, Sequence
    from pathlib import Path

    from agent_forge.orchestration.lanes import LanePolicy
    from agent_forge.sandbox.base import Sandbox, SandboxConfig
__all__ = [
    "CHECK_COMMAND_KEY",
    "FOLLOW_UPS_KEY",
    "INPUT_CHECK_KEY",
    "NO_CHANGE_SUMMARY",
    "NO_VERIFIER_SUMMARY",
    "PART_UNCHECKED_SUMMARY",
    "UNVERIFIED_REASON",
    "ConflictContext",
    "ConflictRemediatorFn",
    "DispatchBatchResult",
    "SubagentTicketWorker",
    "SuperAgentDispatcher",
    "TicketDispatchOutcome",
    "TicketExecutionContext",
    "TicketVerificationResult",
    "TicketVerifierFn",
    "TicketWorkerFn",
    "WorkerExecutionResult",
    "is_unverified",
    "verify_patch_independently",
    "worker_session_id",
]


def _retry_skip_note(worker_result: WorkerExecutionResult) -> str:
    """Why a failed check is not retried, or ``""`` when a retry may help.

    A retry runs in the same environment, so when the worker reported that the
    environment is broken it would fail the same way at full cost (#755).
    """
    if has_environment_problem(worker_result.metadata.get(REPORTED_PROBLEMS_KEY) or []):
        return (
            " Not retried: the worker reported a problem with its environment,"
            " which a retry would hit again."
        )
    return ""


def _granted_hosts(result: WorkerExecutionResult) -> tuple[str, ...]:
    """Hosts the user allowed for the run that gave *result*; its check reaches them too."""
    hosts = result.metadata.get(GRANTED_HOSTS_KEY)
    return tuple(str(host) for host in hosts) if isinstance(hosts, list | tuple) else ()


class SuperAgentDispatcher:
    """Coordinate parallel worktree workers, independent verification, and ordered integration."""

    def __init__(
        self,
        *,
        repo_path: str | Path,
        ledger: TicketLedger,
        worker_fn: TicketWorkerFn,
        verifier_fn: TicketVerifierFn | None = None,
        remediator_fn: ConflictRemediatorFn | None = None,
        attention_budget: AttentionBudget | None = None,
        event_bus: EventBus | None = None,
        worktree_manager: WorktreeManager | None = None,
        approval_gate: ApprovalGate | None = None,
        max_concurrent_workers: int = 3,
        max_verification_retries: int = 1,
        max_conflict_remediations: int = 1,
        merge_strategy: Literal["merge", "rebase"] = "merge",
        target_branch: str | None = None,
        auto_integrate: bool = True,
        verify_command: str | Callable[[], str] = "",
        sandbox_config: SandboxConfig | None = None,
        sandbox_factory: Callable[[SandboxConfig], Sandbox] | None = None,
        worktree_root: str | Path | None = None,
        worktree_branch_prefix: str = "agent-forge/super",
        allow_worker_remediation: bool = False,
        thread_network: str = "off",
        lanes: LanePolicy | None = None,
    ) -> None:
        if max_concurrent_workers < 1:
            msg = "max_concurrent_workers must be >= 1"
            raise ValueError(msg)
        self.ledger = ledger
        self.worktree_manager = worktree_manager or WorktreeManager(
            repo_path,
            worktrees_root=worktree_root,
            branch_prefix=worktree_branch_prefix,
            base_ref=target_branch,
        )
        self.repo_root = self.worktree_manager.repo_root
        self.attention_budget = attention_budget or AttentionBudget()
        self.approval_gate = approval_gate or ApprovalGate(mode="prompt")
        self._worker_fn = worker_fn
        self._verifier_fn = verifier_fn
        self._remediator_fn = remediator_fn
        self._event_bus = event_bus
        self._max_concurrent_workers = max_concurrent_workers
        self._max_verification_retries = max(0, max_verification_retries)
        self._max_conflict_remediations = max(0, max_conflict_remediations)
        self._merge_strategy: Literal["merge", "rebase"] = merge_strategy
        self._target_branch = target_branch
        self._auto_integrate = auto_integrate
        self.lanes = lanes
        # A callable is read at check time, so a command saved mid-run still applies.
        self._verify_source = verify_command
        self._sandbox_config = sandbox_config
        self._thread_network = thread_network
        self._sandbox_factory = sandbox_factory
        self._allow_worker_remediation = allow_worker_remediation

        self._integration_lock = asyncio.Lock()
        self._active_worktree_runs: set[str] = set()
        self._active_verification_sandboxes: set[Sandbox] = set()
        self._ticket_run_ids: dict[str, str] = {}
        self._ticket_patches: dict[str, str] = {}

    def _base_ref_for(self, ticket: Ticket) -> str | None:
        """Where the ticket's change starts: the user's files it began from, else the branch."""
        snapshot = str(ticket.metadata.get(START_SNAPSHOT_KEY) or "")
        return snapshot or self._target_branch

    async def _publish(self, event_type: EventType, run_id: str, data: dict[str, Any]) -> None:
        if self._event_bus is not None:
            await self._event_bus.publish(Event(type=event_type, run_id=run_id, data=data))

    async def _emit_ticket_state(
        self, event_type: EventType, ticket: Ticket, extra: dict[str, Any] | None = None
    ) -> None:
        payload = {"ticket_id": ticket.ticket_id, "state": ticket.state.value}
        if ticket.branch:
            payload["branch"] = ticket.branch
        if extra:
            payload.update(extra)
        await self._publish(event_type, ticket.parent_input_id, payload)
        if event_type != EventType.SUPER_TICKET_UPDATED:
            await self._publish(
                EventType.SUPER_TICKET_UPDATED,
                ticket.parent_input_id,
                {"ticket_id": ticket.ticket_id, "state": ticket.state.value},
            )

    def _mark_cancelled_sync(self, ticket_id: str) -> None:
        with contextlib.suppress(KeyError, ValueError):
            current = self.ledger.get_ticket(ticket_id)
            if current.state in {
                TicketState.ADMITTED,
                TicketState.DISPATCHED,
                TicketState.VERIFYING,
                TicketState.READY_FOR_REVIEW,
                TicketState.CONFLICT,
            }:
                self.ledger.transition_ticket(
                    ticket_id,
                    TicketState.CANCELLED,
                    blocked_reason="Execution cancelled.",
                )

    def _delete_branch_safely(self, run_id: str | None, branch: str) -> None:
        if run_id and self.worktree_manager.get_lease(run_id) is not None:
            with self.worktree_manager._lock:
                self.worktree_manager._remove_sync(run_id, delete_branch=True)
            return
        if branch:
            with self.worktree_manager._lock:
                checkout = self.worktree_manager._find_checkout_for_branch_sync(branch)
                if checkout is not None:
                    self.worktree_manager._remove_worktree_sync(checkout)
                self.worktree_manager._delete_branch_sync(branch)

    async def _escalate_to_human(
        self,
        ticket: Ticket,
        *,
        kind: Literal["approval", "conflict"],
        blocked_reason: str,
        summary: str,
        detail: str,
        verification_summary: str | None = None,
        metadata_update: dict[str, Any] | None = None,
        options: list[str] | None = None,
    ) -> Ticket:
        updated = self.ledger.transition_ticket(
            ticket.ticket_id,
            TicketState.BLOCKED_ON_HUMAN,
            blocked_reason=blocked_reason,
            branch="",
            verification_summary=verification_summary,
            metadata_update=metadata_update,
        )
        inbox_item = self.attention_budget.enqueue_escalation(
            self.ledger,
            kind=kind,
            ticket_ids=[updated.ticket_id],
            summary=summary,
            detail=detail,
            options=options,
        )
        await self._emit_ticket_state(
            EventType.SUPER_TICKET_UPDATED, updated, {"reason": blocked_reason}
        )
        await self._publish(
            EventType.SUPER_INBOX_UPDATED,
            updated.parent_input_id,
            {
                "item_id": inbox_item.item_id,
                "ticket_ids": inbox_item.ticket_ids,
                "kind": inbox_item.kind,
            },
        )
        return updated

    async def _execute_read_only_ticket(self, ticket: Ticket) -> TicketDispatchOutcome:
        attempt = ticket.attempts + 1
        dispatched = self.ledger.transition_ticket(
            ticket.ticket_id,
            TicketState.DISPATCHED,
            attempts=attempt,
        )
        await self._emit_ticket_state(
            EventType.SUPER_TICKET_DISPATCHED, dispatched, {"attempt": attempt}
        )

        base_rev = (
            _git_sync(self.repo_root, "rev-parse", "--verify", self._target_branch or "HEAD")
            .stdout.decode(errors="replace")
            .strip()
        )
        ctx = TicketExecutionContext(
            ticket=dispatched,
            worktree_path=self.repo_root,
            branch="",
            base_revision=base_rev,
            attempt=attempt,
            approval_gate=ApprovalGate(mode="auto"),
        )
        try:
            worker_res = await self._worker_fn(ctx)
        except asyncio.CancelledError:
            self._mark_cancelled_sync(ticket.ticket_id)
            raise
        except Exception as exc:  # noqa: BLE001
            failed = self.ledger.transition_ticket(
                ticket.ticket_id,
                TicketState.FAILED,
                blocked_reason=str(exc),
            )
            await self._emit_ticket_state(
                EventType.SUPER_TICKET_FAILED, failed, {"error": str(exc)}
            )
            return TicketDispatchOutcome(ticket=failed)

        return await self._finish_answer_ticket(
            ticket, worker_res, "Read-only research/review task completed cleanly."
        )

    async def _execute_investigate_ticket(self, ticket: Ticket) -> TicketDispatchOutcome:
        """Run an investigator in a throwaway worktree, keep its answer, discard its changes.

        The worker runs in its own worktree and sandbox like any thread, so commands
        never touch the user's checkout. The worktree is removed whatever happens.
        """
        attempt = ticket.attempts + 1
        run_id = f"{ticket.ticket_id}-a{attempt}"
        dispatched = self.ledger.transition_ticket(
            ticket.ticket_id, TicketState.DISPATCHED, attempts=attempt
        )
        await self._emit_ticket_state(
            EventType.SUPER_TICKET_DISPATCHED, dispatched, {"attempt": attempt}
        )
        self._active_worktree_runs.add(run_id)
        try:
            resume_from = str(ticket.metadata.get("resume_from") or "") or None
            lease = await self.worktree_manager.create(
                run_id, base_ref=self._base_ref_for(ticket), start_from=resume_from
            )
            ctx = TicketExecutionContext(
                ticket=dispatched,
                worktree_path=lease.worktree_path,
                branch=lease.branch,
                base_revision=lease.base_revision,
                attempt=attempt,
                approval_gate=self.approval_gate,
            )
            worker_res = await self._worker_fn(ctx)
        except asyncio.CancelledError:
            self.worktree_manager._abort_sync(run_id)
            self._active_worktree_runs.discard(run_id)
            self._mark_cancelled_sync(ticket.ticket_id)
            raise
        except Exception as exc:  # noqa: BLE001
            self.worktree_manager._abort_sync(run_id)
            self._active_worktree_runs.discard(run_id)
            failed = self.ledger.transition_ticket(
                ticket.ticket_id, TicketState.FAILED, blocked_reason=str(exc)
            )
            await self._emit_ticket_state(
                EventType.SUPER_TICKET_FAILED, failed, {"error": str(exc)}
            )
            return TicketDispatchOutcome(ticket=failed)
        try:
            await self.worktree_manager.finalize(run_id, abort=True)
        except BaseException:
            self.worktree_manager._abort_sync(run_id)
            raise
        finally:
            self._active_worktree_runs.discard(run_id)
        return await self._finish_answer_ticket(
            ticket, worker_res, "Investigation finished; its changes were discarded."
        )

    async def _finish_answer_ticket(
        self, ticket: Ticket, worker_res: WorkerExecutionResult, summary: str
    ) -> TicketDispatchOutcome:
        """End a ticket whose result is an answer: ready with the answer, or failed."""
        # Its tokens and cost count like any worker's (petstore run 3).
        self._record_worker_usage(ticket.ticket_id, worker_res)
        if not worker_res.success:
            failed = self.ledger.transition_ticket(
                ticket.ticket_id,
                TicketState.FAILED,
                blocked_reason=worker_res.error or "Read-only worker failed.",
            )
            await self._emit_ticket_state(
                EventType.SUPER_TICKET_FAILED, failed, {"error": worker_res.error}
            )
            return TicketDispatchOutcome(ticket=failed, worker_result=worker_res)

        verifying = self.ledger.transition_ticket(ticket.ticket_id, TicketState.VERIFYING)
        verification = TicketVerificationResult(
            passed=True,
            summary=summary,
            reason="read_only_ok",
        )
        ready = self.ledger.transition_ticket(
            verifying.ticket_id,
            TicketState.READY_FOR_REVIEW,
            verification_summary=verification.summary,
            metadata_update={
                "worker_session_id": worker_res.session_id,
                # A read-only task's answer is its result: keep it with the ticket.
                "worker_answer": worker_res.summary[:_MAX_WORKER_ANSWER],
            },
        )
        await self._emit_ticket_state(EventType.SUPER_TICKET_VERIFIED, ready)
        return TicketDispatchOutcome(
            ticket=ready, worker_result=worker_res, verification=verification
        )

    def _record_worker_usage(self, ticket_id: str, result: WorkerExecutionResult) -> None:
        """Add one worker attempt's tokens and cost to the ticket's running totals."""
        meta = result.metadata
        prompt = int(meta.get("prompt_tokens") or 0)
        completion = int(meta.get("completion_tokens") or 0)
        cost = float(meta.get("cost_usd") or 0.0)
        if not (prompt or completion or cost):
            return
        current = self.ledger.get_ticket(ticket_id).metadata
        self.ledger.update_ticket_metadata(
            ticket_id,
            {
                USAGE_PROMPT_TOKENS_KEY: int(current.get(USAGE_PROMPT_TOKENS_KEY) or 0) + prompt,
                USAGE_COMPLETION_TOKENS_KEY: int(current.get(USAGE_COMPLETION_TOKENS_KEY) or 0)
                + completion,
                USAGE_COST_KEY: round(float(current.get(USAGE_COST_KEY) or 0.0) + cost, 6),
            },
        )

    async def _run_in_isolated_worktree(
        self,
        ticket: Ticket,
        *,
        run_id: str,
        attempt: int,
        prior_feedback: str = "",
        conflict_context: ConflictContext | None = None,
        worker_callable: TicketWorkerFn | None = None,
    ) -> tuple[WorkerExecutionResult, Any]:
        fn = worker_callable or self._worker_fn
        self._active_worktree_runs.add(run_id)
        try:
            resume_from = str(ticket.metadata.get("resume_from") or "") or None
            lease = await self.worktree_manager.create(
                run_id, base_ref=self._base_ref_for(ticket), start_from=resume_from
            )
            await self._publish(
                EventType.WORKTREE_CREATED,
                ticket.ticket_id,
                {"branch": lease.branch, "worktree_path": str(lease.worktree_path)},
            )
            ctx = TicketExecutionContext(
                ticket=ticket,
                worktree_path=lease.worktree_path,
                branch=lease.branch,
                base_revision=lease.base_revision,
                attempt=attempt,
                approval_gate=self.approval_gate,
                prior_verification_feedback=prior_feedback,
                conflict_context=conflict_context,
            )
            worker_result = await fn(ctx)
            self._record_worker_usage(ticket.ticket_id, worker_result)
        except BaseException:
            # Run synchronous abort immediately so cancellation never leaks worktrees.
            self.worktree_manager._abort_sync(run_id)
            self._active_worktree_runs.discard(run_id)
            raise

        if not worker_result.success and not worker_result.metadata.get("stopped_on_limit"):
            try:
                await self.worktree_manager.finalize(run_id, abort=True)
            except BaseException:
                self.worktree_manager._abort_sync(run_id)
                self._active_worktree_runs.discard(run_id)
                raise
            self._active_worktree_runs.discard(run_id)
            await self._publish(
                EventType.WORKTREE_CLEANED,
                ticket.ticket_id,
                {"branch": lease.branch, "state": "removed"},
            )
            return worker_result, None

        prefix = "" if worker_result.success else "wip: "
        try:
            finalized = await self.worktree_manager.finalize(
                run_id,
                commit_message=f"{prefix}super-agent({ticket.ticket_id}): {ticket.title[:60]}",
                keep_changed_worktree=False,
                auto_remove_unchanged=True,
            )
        except BaseException:
            self.worktree_manager._abort_sync(run_id)
            self._active_worktree_runs.discard(run_id)
            raise
        self._active_worktree_runs.discard(run_id)
        await self._publish(
            EventType.WORKTREE_CLEANED,
            ticket.ticket_id,
            {"branch": finalized.branch, "state": finalized.state.value},
        )
        return worker_result, finalized

    async def _execute_mutating_ticket(self, initial_ticket: Ticket) -> TicketDispatchOutcome:
        ticket = initial_ticket
        prior_feedback = ""
        last_worker_result: WorkerExecutionResult | None = None
        last_verification: TicketVerificationResult | None = None

        for attempt_idx in range(self._max_verification_retries + 1):
            attempt = ticket.attempts + 1
            run_id = f"{ticket.ticket_id}-a{attempt}"
            dispatched = self.ledger.transition_ticket(
                ticket.ticket_id,
                TicketState.DISPATCHED,
                attempts=attempt,
            )
            await self._emit_ticket_state(
                EventType.SUPER_TICKET_DISPATCHED, dispatched, {"attempt": attempt}
            )

            try:
                worker_result, finalized = await self._run_in_isolated_worktree(
                    dispatched,
                    run_id=run_id,
                    attempt=attempt,
                    prior_feedback=prior_feedback,
                )
            except asyncio.CancelledError:
                self._mark_cancelled_sync(ticket.ticket_id)
                raise
            except Exception as exc:  # noqa: BLE001
                failed = self.ledger.transition_ticket(
                    ticket.ticket_id,
                    TicketState.FAILED,
                    blocked_reason=str(exc),
                )
                await self._emit_ticket_state(
                    EventType.SUPER_TICKET_FAILED, failed, {"error": str(exc)}
                )
                return TicketDispatchOutcome(ticket=failed, worker_result=last_worker_result)

            last_worker_result = worker_result
            if not worker_result.success or finalized is None:
                partial = (
                    finalized
                    if finalized is not None and finalized.has_changes and finalized.commit_sha
                    else None
                )
                failed = self.ledger.transition_ticket(
                    ticket.ticket_id,
                    TicketState.FAILED,
                    blocked_reason=worker_result.error or "Worker execution failed.",
                    branch=partial.branch if partial is not None else None,
                    metadata_update={
                        "stopped_on_limit": bool(worker_result.metadata.get("stopped_on_limit")),
                        "partial_commit": partial.commit_sha if partial is not None else "",
                        "worker_session_id": worker_result.session_id,
                    },
                )
                await self._emit_ticket_state(
                    EventType.SUPER_TICKET_FAILED,
                    failed,
                    {"error": worker_result.error or "worker_failed"},
                )
                return TicketDispatchOutcome(ticket=failed, worker_result=worker_result)

            candidate_branch = finalized.branch if finalized.has_changes else ""
            verifying = self.ledger.transition_ticket(
                dispatched.ticket_id,
                TicketState.VERIFYING,
                branch=candidate_branch,
            )
            # A check can run for many minutes: say that it started.
            await self._emit_ticket_state(EventType.SUPER_TICKET_UPDATED, verifying)

            if not finalized.has_changes or not finalized.patch.strip():
                satisfied = await self._complete_if_already_satisfied(
                    verifying, finalized.base_revision, run_id, worker_result
                )
                if satisfied is not None:
                    return satisfied
                verification = TicketVerificationResult(
                    passed=False,
                    summary="Worker produced an empty patch.",
                    reason="empty_patch",
                )
            else:
                verification = await self._verify_candidate(
                    verifying, finalized, run_id, granted_hosts=_granted_hosts(worker_result)
                )

            last_verification = verification
            if verification.reason in ("no_verifier", CHECK_TIMED_OUT_REASON):
                # No check, or one stopped at its limit, says nothing about the change,
                # so a retry is pointless. Hand it over for review, marked unchecked.
                return await self._hand_over_unverified(
                    verifying, finalized, run_id, worker_result, verification
                )
            if verification.passed:
                self._ticket_run_ids[ticket.ticket_id] = run_id
                self._ticket_patches[ticket.ticket_id] = finalized.patch
                ready = self.ledger.transition_ticket(
                    verifying.ticket_id,
                    TicketState.READY_FOR_REVIEW,
                    branch=finalized.branch,
                    verification_summary=verification.summary,
                    metadata_update={
                        "commit_sha": finalized.commit_sha,
                        "verification_reason": verification.reason,
                        "verification_exit_code": verification.exit_code,
                        "worker_session_id": worker_result.session_id,
                        "worktree_run_id": run_id,
                    },
                )
                await self._emit_ticket_state(
                    EventType.SUPER_TICKET_VERIFIED,
                    ready,
                    {"verification_reason": verification.reason},
                )
                return TicketDispatchOutcome(
                    ticket=ready,
                    worker_result=worker_result,
                    verification=verification,
                )

            await self.worktree_manager.remove(run_id, delete_branch=True)
            ticket = verifying
            retries_left = attempt_idx < self._max_verification_retries
            skip_note = _retry_skip_note(worker_result)
            if retries_left and not skip_note:
                prior_feedback = "\n".join(
                    part
                    for part in (verification.summary, verification.stderr, verification.stdout)
                    if part
                )
                continue

            reason_msg = f"Verification failed after {attempt} attempt(s): {verification.summary}"
            reason_msg += skip_note if retries_left else ""
            blocked = await self._escalate_to_human(
                verifying,
                kind="approval",
                options=["retry", "cancel"],
                blocked_reason=reason_msg,
                summary=f"{verifying.title}: verification failed",
                detail=_failure_detail(verification),
                verification_summary=verification.summary,
                # The card shows why the check failed, not only its exit code.
                metadata_update={
                    "verification_reason": verification.reason,
                    CHECK_FAILED_KEY: reason_msg,
                    CHECK_OUTPUT_KEY: check_output_tail(verification),
                },
            )
            return TicketDispatchOutcome(
                ticket=blocked,
                worker_result=worker_result,
                verification=verification,
            )

        # Defensive fallback (loop always returns inside branches above).
        return TicketDispatchOutcome(  # pragma: no cover
            ticket=self.ledger.get_ticket(ticket.ticket_id),
            worker_result=last_worker_result,
            verification=last_verification,
        )

    async def _hand_over_unverified(
        self,
        verifying: Ticket,
        finalized: Any,
        run_id: str,
        worker_result: WorkerExecutionResult,
        verification: TicketVerificationResult,
    ) -> TicketDispatchOutcome:
        """Move a changed ticket to review, marked unchecked, when no check finished."""
        reason = UNVERIFIED_REASON if verification.reason == "no_verifier" else verification.reason
        self._ticket_run_ids[verifying.ticket_id] = run_id
        self._ticket_patches[verifying.ticket_id] = finalized.patch
        ready = self.ledger.transition_ticket(
            verifying.ticket_id,
            TicketState.READY_FOR_REVIEW,
            branch=finalized.branch,
            verification_summary=verification.summary,
            metadata_update={
                "commit_sha": finalized.commit_sha,
                "verification_reason": reason,
                "verification_exit_code": None,
                "worker_session_id": worker_result.session_id,
                "worktree_run_id": run_id,
            },
        )
        await self._emit_ticket_state(
            EventType.SUPER_TICKET_UPDATED,
            ready,
            {"verification_reason": reason},
        )
        return TicketDispatchOutcome(
            ticket=ready, worker_result=worker_result, verification=verification
        )

    @property
    def _verify_command(self) -> str:
        """The folder's verify command as it is now."""
        source = self._verify_source
        return (source() if callable(source) else source) or ""

    def _ticket_check(self, ticket: Ticket) -> tuple[TicketVerifierFn | None, str]:
        """The verifier and command that check *ticket*'s own change.

        A ticket that carries ``check_command`` metadata is checked with that
        command alone, in the sandbox, and never with the folder's verify command.
        """
        if CHECK_COMMAND_KEY in ticket.metadata:
            return None, str(ticket.metadata.get(CHECK_COMMAND_KEY) or "")
        return self._verifier_fn, self._verify_command

    async def _verify_candidate(
        self,
        verifying: Ticket,
        finalized: Any,
        run_id: str,
        *,
        granted_hosts: tuple[str, ...] = (),
    ) -> TicketVerificationResult:
        """Verify a non-empty candidate patch on a clean checkout, failing closed on errors."""
        verifier_fn, command = self._ticket_check(verifying)
        if verifier_fn is None and not command.strip() and CHECK_COMMAND_KEY in verifying.metadata:
            return TicketVerificationResult(
                passed=False, summary=PART_UNCHECKED_SUMMARY, reason="no_verifier"
            )
        try:
            return await verify_patch_independently(
                repo_root=self.repo_root,
                base_revision=finalized.base_revision,
                patch=finalized.patch,
                ticket=verifying,
                verifier_fn=verifier_fn,
                verify_command=command,
                sandbox_config=self._sandbox_config,
                thread_network=self._thread_network,
                granted_hosts=granted_hosts,
                sandbox_factory=self._sandbox_factory,
                active_sandboxes=self._active_verification_sandboxes,
            )
        except asyncio.CancelledError:
            await self.worktree_manager.remove(run_id, delete_branch=True)
            self._mark_cancelled_sync(verifying.ticket_id)
            raise
        except Exception as exc:  # noqa: BLE001
            return TicketVerificationResult(
                passed=False,
                summary=f"Verification raised an exception: {exc}",
                stderr=str(exc),
                reason="verification_error",
            )

    async def _complete_if_already_satisfied(
        self,
        verifying: Ticket,
        base_revision: str,
        run_id: str,
        worker_result: WorkerExecutionResult,
    ) -> TicketDispatchOutcome | None:
        """Integrate a no-change ticket when its base revision already passes verification.

        A worker returns an empty patch when earlier work, such as a sibling ticket
        that touched the same file, already did the job. Escalating that to a human
        is noise, so the base revision is verified instead.

        With no verifier or command configured, nothing can check the base, so
        the ticket ends as "nothing to change" and the worker's report says why.

        Returns:
            The outcome for an integrated ticket, or ``None`` when the base revision
            does not pass verification.
        """
        verifier_fn, command = self._ticket_check(verifying)
        if verifier_fn is None and not command.strip():
            return await self._complete_no_change(
                verifying,
                base_revision,
                run_id,
                worker_result,
                TicketVerificationResult(
                    passed=True,
                    summary=NO_CHANGE_SUMMARY,
                    reason="no_change",
                ),
            )
        try:
            verification = await verify_patch_independently(
                repo_root=self.repo_root,
                base_revision=base_revision,
                patch="",
                ticket=verifying,
                verifier_fn=verifier_fn,
                verify_command=command,
                sandbox_config=self._sandbox_config,
                thread_network=self._thread_network,
                granted_hosts=_granted_hosts(worker_result),
                sandbox_factory=self._sandbox_factory,
                active_sandboxes=self._active_verification_sandboxes,
                allow_empty=True,
            )
        except asyncio.CancelledError:
            raise
        except Exception:  # noqa: BLE001
            return None
        if not verification.passed:
            return None
        return await self._complete_no_change(
            verifying,
            base_revision,
            run_id,
            worker_result,
            TicketVerificationResult(
                passed=True,
                summary=(
                    f"No change needed; the base revision already passes. {verification.summary}"
                ),
                command=verification.command,
                exit_code=verification.exit_code,
                reason="already_satisfied",
            ),
        )

    async def _complete_no_change(
        self,
        verifying: Ticket,
        base_revision: str,
        run_id: str,
        worker_result: WorkerExecutionResult,
        verification: TicketVerificationResult,
    ) -> TicketDispatchOutcome:
        """Close a ticket whose worker changed nothing, without a merge."""
        await self.worktree_manager.remove(run_id, delete_branch=True)
        summary = verification.summary
        ready = self.ledger.transition_ticket(
            verifying.ticket_id,
            TicketState.READY_FOR_REVIEW,
            branch="",
            verification_summary=summary,
            metadata_update={
                "verification_reason": verification.reason,
                "verification_exit_code": verification.exit_code,
                "worker_session_id": worker_result.session_id,
            },
        )
        integrated = self.ledger.transition_ticket(
            ready.ticket_id,
            TicketState.INTEGRATED,
            metadata_update={
                "merged_revision": base_revision,
                "integration_status": "no_changes",
            },
        )
        await self._emit_ticket_state(
            EventType.SUPER_TICKET_INTEGRATED,
            integrated,
            {"merged_revision": base_revision, "verification_reason": verification.reason},
        )
        return TicketDispatchOutcome(
            ticket=integrated, worker_result=worker_result, verification=verification
        )

    async def _execute_ticket(self, ticket: Ticket) -> TicketDispatchOutcome:
        if ticket.kind in _READ_ONLY_KINDS:
            return await self._execute_read_only_ticket(ticket)
        if ticket.kind == TicketKind.INVESTIGATE:
            return await self._execute_investigate_ticket(ticket)
        return await self._execute_mutating_ticket(ticket)

    async def _attempt_conflict_remediation(
        self,
        conflict_ticket: Ticket,
        initial_result: IntegrationResult,
        orig_run_id: str | None,
    ) -> tuple[Ticket, IntegrationResult, TicketVerificationResult | None, int]:
        remediator = self._remediator_fn or (
            self._worker_fn if self._allow_worker_remediation else None
        )
        if remediator is None or self._max_conflict_remediations <= 0:
            return conflict_ticket, initial_result, None, 0

        source_patch = self._ticket_patches.get(conflict_ticket.ticket_id, "")
        conflict_ctx = ConflictContext(
            target_branch=initial_result.target_branch,
            source_branch=initial_result.branch,
            conflicted_files=tuple(initial_result.conflicted_files),
            detail=initial_result.detail,
            source_patch=source_patch,
        )

        last_result = initial_result
        last_verification: TicketVerificationResult | None = None
        attempts_made = 0

        for rem_idx in range(1, self._max_conflict_remediations + 1):
            attempts_made = rem_idx
            rem_run_id = f"{conflict_ticket.ticket_id}-remed-{rem_idx}"
            try:
                worker_res, finalized = await self._run_in_isolated_worktree(
                    conflict_ticket,
                    run_id=rem_run_id,
                    attempt=conflict_ticket.attempts + rem_idx,
                    conflict_context=conflict_ctx,
                    worker_callable=remediator,
                )
            except asyncio.CancelledError:
                self._delete_branch_safely(orig_run_id, conflict_ticket.branch)
                self._mark_cancelled_sync(conflict_ticket.ticket_id)
                raise
            except Exception as exc:  # noqa: BLE001
                last_result = IntegrationResult(
                    run_id=rem_run_id,
                    branch="",
                    target_branch=initial_result.target_branch,
                    strategy=self._merge_strategy,
                    status="error",
                    conflicted_files=list(initial_result.conflicted_files),
                    detail=f"Conflict remediation raised error: {exc}",
                )
                continue

            if not worker_res.success or finalized is None or not finalized.has_changes:
                await self.worktree_manager.remove(rem_run_id, delete_branch=True)
                last_result = IntegrationResult(
                    run_id=rem_run_id,
                    branch="",
                    target_branch=initial_result.target_branch,
                    strategy=self._merge_strategy,
                    status="conflict",
                    conflicted_files=list(initial_result.conflicted_files),
                    detail=worker_res.error or "Conflict remediation produced no changes.",
                )
                continue

            verification = await verify_patch_independently(
                repo_root=self.repo_root,
                base_revision=finalized.base_revision,
                patch=finalized.patch,
                ticket=conflict_ticket,
                verifier_fn=self._verifier_fn,
                verify_command=self._verify_command,
                sandbox_config=self._sandbox_config,
                thread_network=self._thread_network,
                granted_hosts=_granted_hosts(worker_res),
                sandbox_factory=self._sandbox_factory,
                active_sandboxes=self._active_verification_sandboxes,
            )
            last_verification = verification
            if not verification.passed:
                await self.worktree_manager.remove(rem_run_id, delete_branch=True)
                last_result = IntegrationResult(
                    run_id=rem_run_id,
                    branch="",
                    target_branch=initial_result.target_branch,
                    strategy=self._merge_strategy,
                    status="conflict",
                    conflicted_files=list(initial_result.conflicted_files),
                    detail=f"Remediation verification failed: {verification.summary}",
                )
                continue

            rem_integration = await self.worktree_manager.integrate(
                rem_run_id,
                target_branch=self._target_branch,
                strategy=self._merge_strategy,
                delete_branch_on_success=True,
            )
            if rem_integration.status in {"merged", "no_changes"}:
                self._delete_branch_safely(orig_run_id, conflict_ticket.branch)
                integrated = self.ledger.transition_ticket(
                    conflict_ticket.ticket_id,
                    TicketState.INTEGRATED,
                    branch="",
                    verification_summary=verification.summary,
                    metadata_update={
                        "merged_revision": rem_integration.merged_revision,
                        "remediated": True,
                        "remediation_attempts": rem_idx,
                    },
                )
                await self._publish(
                    EventType.WORKTREE_INTEGRATED,
                    rem_run_id,
                    {"branch": rem_integration.branch, "revision": rem_integration.merged_revision},
                )
                await self._emit_ticket_state(
                    EventType.SUPER_TICKET_INTEGRATED,
                    integrated,
                    {"merged_revision": rem_integration.merged_revision, "remediated": True},
                )
                return integrated, rem_integration, verification, rem_idx

            await self.worktree_manager.remove(rem_run_id, delete_branch=True)
            last_result = rem_integration

        return conflict_ticket, last_result, last_verification, attempts_made

    def _should_integrate(
        self, ticket: Ticket, parent_input_id: str | None, chosen: set[str] | None
    ) -> bool:
        """Whether *ticket* is a ready, mergeable candidate for this integration pass."""
        if parent_input_id is not None and ticket.parent_input_id != parent_input_id:
            return False
        if ticket.state != TicketState.READY_FOR_REVIEW or ticket.kind in _ANSWER_KINDS:
            return False
        if chosen is not None and ticket.ticket_id not in chosen:
            return False
        if chosen is None and is_unverified(ticket):
            return False
        return all(self.ledger._dependency_satisfied(dep) for dep in ticket.depends_on)

    async def _needs_person(self, ticket: Ticket) -> bool:
        """Only a person naming the ticket lands a risk lane that needs one (#841)."""
        if self.lanes is None:
            return False
        return await needs_person_to_land(
            self.lanes, self.ledger, ticket, self.repo_root, self._target_branch
        )

    async def integrate_ready_tickets(
        self,
        *,
        parent_input_id: str | None = None,
        ticket_ids: Sequence[str] | None = None,
        in_flight: Collection[str] = (),
    ) -> list[TicketDispatchOutcome]:
        """Integrate ``READY_FOR_REVIEW`` tickets in topological dependency order.

        Args:
            parent_input_id: Only integrate tickets planned from this input.
            ticket_ids: Only integrate these tickets. Naming a ticket is how a
                reviewer accepts one that no verifier checked; without this
                argument, unchecked tickets are skipped.
            in_flight: Tickets whose dispatch has not returned yet. They are left
                for a later pass, even when their work is already checked.

        Returns:
            One outcome per ticket that integration was attempted for.
        """
        chosen = set(ticket_ids) if ticket_ids is not None else None
        async with self._integration_lock:
            ordered = self.ledger.topological_order()
            outcomes: list[TicketDispatchOutcome] = []
            held: list[Ticket] = []
            for ticket in ordered:
                if ticket.ticket_id in in_flight:
                    continue
                if not self._should_integrate(ticket, parent_input_id, chosen):
                    continue
                if chosen is None and await self._needs_person(ticket):
                    held.append(ticket)
                    continue

                run_id = self._ticket_run_ids.get(ticket.ticket_id) or str(
                    ticket.metadata.get("worktree_run_id", "")
                )
                repo_root = getattr(self.worktree_manager, "repo_root", None)
                if ticket.branch and repo_root is not None:
                    # Keep the change viewable after the merge deletes its branch.
                    with contextlib.suppress(Exception):
                        await asyncio.to_thread(
                            keep_ticket_change,
                            repo_root,
                            ticket.ticket_id,
                            ticket.branch,
                            self._target_branch,
                        )
                if run_id and self.worktree_manager.get_lease(run_id) is not None:
                    int_result = await self.worktree_manager.integrate(
                        run_id,
                        target_branch=self._target_branch,
                        strategy=self._merge_strategy,
                        delete_branch_on_success=True,
                    )
                else:
                    int_result = await self.worktree_manager.integrate_branch(
                        ticket.branch,
                        run_id=ticket.ticket_id,
                        target_branch=self._target_branch,
                        strategy=self._merge_strategy,
                        delete_branch_on_success=True,
                    )

                if int_result.status in {"merged", "no_changes"}:
                    integrated = self.ledger.transition_ticket(
                        ticket.ticket_id,
                        TicketState.INTEGRATED,
                        branch="",
                        metadata_update={
                            "merged_revision": int_result.merged_revision,
                            "integration_status": int_result.status,
                        },
                    )
                    await self._publish(
                        EventType.WORKTREE_INTEGRATED,
                        run_id or ticket.ticket_id,
                        {"branch": int_result.branch, "revision": int_result.merged_revision},
                    )
                    await self._emit_ticket_state(
                        EventType.SUPER_TICKET_INTEGRATED,
                        integrated,
                        {"merged_revision": int_result.merged_revision},
                    )
                    outcomes.append(
                        TicketDispatchOutcome(ticket=integrated, integration=int_result)
                    )
                    continue

                if int_result.status == "conflict":
                    conflict_ticket = self.ledger.transition_ticket(
                        ticket.ticket_id,
                        TicketState.CONFLICT,
                        metadata_update={
                            "conflict_files": list(int_result.conflicted_files),
                            "conflict_detail": int_result.detail,
                        },
                    )
                    await self._publish(
                        EventType.WORKTREE_CONFLICT,
                        run_id or ticket.ticket_id,
                        {
                            "branch": int_result.branch,
                            "conflicted_files": int_result.conflicted_files,
                        },
                    )
                    await self._emit_ticket_state(
                        EventType.SUPER_TICKET_CONFLICT,
                        conflict_ticket,
                        {"conflicted_files": int_result.conflicted_files},
                    )

                    (
                        final_ticket,
                        final_int,
                        rem_verif,
                        rem_attempts,
                    ) = await self._attempt_conflict_remediation(
                        conflict_ticket, int_result, run_id or None
                    )
                    if final_ticket.state == TicketState.INTEGRATED:
                        outcomes.append(
                            TicketDispatchOutcome(
                                ticket=final_ticket,
                                verification=rem_verif,
                                integration=final_int,
                                remediation_attempts=rem_attempts,
                            )
                        )
                        continue

                    self._delete_branch_safely(run_id or None, conflict_ticket.branch)
                    files_str = ", ".join(int_result.conflicted_files) or conflict_ticket.branch
                    patch_preview = self._ticket_patches.get(ticket.ticket_id, "")[:1200]
                    blocked = await self._escalate_to_human(
                        conflict_ticket,
                        kind="conflict",
                        blocked_reason=f"Merge conflict on {files_str}",
                        summary=f"{conflict_ticket.title}: merge conflict on {files_str}",
                        detail="\n".join(
                            part
                            for part in (final_int.detail or int_result.detail, patch_preview)
                            if part
                        ),
                        metadata_update={
                            "conflict_files": list(int_result.conflicted_files),
                            "remediation_attempts": rem_attempts,
                        },
                    )
                    outcomes.append(
                        TicketDispatchOutcome(
                            ticket=blocked,
                            verification=rem_verif,
                            integration=final_int,
                            remediation_attempts=rem_attempts,
                        )
                    )
                    continue

                # Uncommitted changes in the user's folder, or a repository
                # problem, block the merge but say nothing about the ticket's
                # work. Keep the branch and the ticket as they are, so the
                # reviewer can fix the folder and integrate again.
                outcomes.append(TicketDispatchOutcome(ticket=ticket, integration=int_result))
            ask_person_to_land(self.attention_budget, self.ledger, held)
        merged_inputs = dict.fromkeys(
            o.ticket.parent_input_id
            for o in outcomes
            if o.ticket.state == TicketState.INTEGRATED and o.ticket.parent_input_id
        )
        for input_id in merged_inputs:
            await self.check_whole_input(input_id)
        return outcomes

    async def check_whole_input(self, input_id: str) -> TicketVerificationResult | None:
        """Check an input's merged result once every ticket that changes files has merged.

        Each ticket was checked on its own base, and a part's ``check_command`` runs
        only that part's tests. So once the last ticket merges, the folder's verify
        command runs once on the target branch. The result is stored under
        ``input_check`` on the input's metadata. A failure goes to the inbox with the
        end of the check output.

        Returns:
            The check result, or ``None`` when no check is due: a ticket is still
            open, the input changed nothing or was one ticket checked with the
            folder command, no verify command is set, or this revision was checked.
        """
        tickets = self.ledger.list_tickets(parent_input_id=input_id)
        changing = [t for t in tickets if t.kind not in _ANSWER_KINDS]
        if not changing or any(t.state != TicketState.INTEGRATED for t in changing):
            return None
        own_checks = any(CHECK_COMMAND_KEY in t.metadata for t in changing)
        if len(changing) < 2 and not own_checks:
            return None
        command = self._verify_command.strip()
        if not command and self._verifier_fn is None:
            return None
        try:
            revision = await self.worktree_manager.revision(self._target_branch or "HEAD")
        except Exception:  # noqa: BLE001 — no target to check
            return None
        try:
            recorded = self.ledger.get_input(input_id).metadata.get(INPUT_CHECK_KEY)
        except KeyError:
            return None
        if isinstance(recorded, dict) and recorded.get("revision") == revision:
            return None
        try:
            result = await verify_patch_independently(
                repo_root=self.repo_root,
                base_revision=revision,
                patch="",
                ticket=changing[-1],
                verifier_fn=self._verifier_fn,
                verify_command=command,
                sandbox_config=self._sandbox_config,
                thread_network=self._thread_network,
                sandbox_factory=self._sandbox_factory,
                active_sandboxes=self._active_verification_sandboxes,
                allow_empty=True,
            )
        except Exception as exc:  # noqa: BLE001 — a check that cannot run fails closed
            result = TicketVerificationResult(
                passed=False,
                summary=f"The whole check could not run: {exc}",
                stderr=str(exc),
                reason="verification_error",
            )
        self.ledger.update_input_metadata(
            input_id,
            {
                INPUT_CHECK_KEY: {
                    "passed": result.passed,
                    "revision": revision,
                    "command": result.command,
                    "exit_code": result.exit_code,
                    "summary": result.summary,
                }
            },
        )
        if not result.passed:
            parts = len(changing)
            item = self.attention_budget.enqueue_escalation(
                self.ledger,
                kind="input_check",
                ticket_ids=[t.ticket_id for t in changing],
                summary=(
                    f"All {parts} ticket{'s' if parts != 1 else ''} merged, "
                    "but the whole check failed on the merged result"
                ),
                detail=_failure_detail(result),
            )
            await self._publish(
                EventType.SUPER_INBOX_UPDATED,
                input_id,
                {"item_id": item.item_id, "ticket_ids": item.ticket_ids, "kind": item.kind},
            )
        return result

    def _select_dispatchable_tickets(
        self,
        *,
        parent_input_id: str | None,
        active_tasks: dict[asyncio.Task[TicketDispatchOutcome], Ticket],
    ) -> list[Ticket]:
        active_ids = {t.ticket_id for t in active_tasks.values()}
        active_mutating_scopes = [
            t.scope_globs for t in active_tasks.values() if t.kind not in _ANSWER_KINDS
        ]
        slots = max(0, self._max_concurrent_workers - len(active_tasks))
        if slots <= 0:
            return []

        selected: list[Ticket] = []
        for candidate in self.ledger.ready_to_dispatch():
            if parent_input_id is not None and candidate.parent_input_id != parent_input_id:
                continue
            if candidate.ticket_id in active_ids:
                continue
            if candidate.kind not in _ANSWER_KINDS and any(
                scopes_overlap(candidate.scope_globs, active_globs)
                for active_globs in active_mutating_scopes
            ):
                continue
            selected.append(candidate)
            if candidate.kind not in _ANSWER_KINDS:
                active_mutating_scopes.append(candidate.scope_globs)
            if len(selected) >= slots:
                break
        return selected

    async def _cleanup_in_flight(
        self,
        active_tasks: dict[asyncio.Task[TicketDispatchOutcome], Ticket],
    ) -> None:
        for task in list(active_tasks):
            if not task.done():
                task.cancel()
        if active_tasks:
            with contextlib.suppress(BaseException):
                await asyncio.gather(*active_tasks.keys(), return_exceptions=True)
        for rid in list(self._active_worktree_runs):
            self.worktree_manager._abort_sync(rid)
            self._active_worktree_runs.discard(rid)
        for sb in list(self._active_verification_sandboxes):
            with contextlib.suppress(Exception):
                await sb.stop()
            self._active_verification_sandboxes.discard(sb)
        cleanup_fn = getattr(self._worker_fn, "cleanup_active_sandboxes", None)
        if callable(cleanup_fn):
            with contextlib.suppress(Exception):
                await cleanup_fn()

    async def _drain_dispatch_loop(
        self,
        active_tasks: dict[asyncio.Task[TicketDispatchOutcome], Ticket],
        outcomes_by_id: dict[str, TicketDispatchOutcome],
        *,
        parent_input_id: str | None,
    ) -> None:
        while True:
            to_launch = self._select_dispatchable_tickets(
                parent_input_id=parent_input_id,
                active_tasks=active_tasks,
            )
            for ticket in to_launch:
                task = asyncio.create_task(self._execute_ticket(ticket))
                active_tasks[task] = ticket

            if not active_tasks:
                return

            done, _ = await asyncio.wait(
                active_tasks.keys(),
                return_when=asyncio.FIRST_COMPLETED,
            )
            for done_task in done:
                ticket = active_tasks.pop(done_task)
                outcomes_by_id[ticket.ticket_id] = done_task.result()

            if self._auto_integrate:
                # A ticket is ready in the ledger just before its dispatch returns. Merging it
                # in between would let its older "ready" outcome replace the merged one.
                integrated_outcomes = await self.integrate_ready_tickets(
                    parent_input_id=parent_input_id,
                    in_flight={t.ticket_id for t in active_tasks.values()},
                )
                for int_outcome in integrated_outcomes:
                    prev = outcomes_by_id.get(int_outcome.ticket.ticket_id)
                    outcomes_by_id[int_outcome.ticket.ticket_id] = TicketDispatchOutcome(
                        ticket=int_outcome.ticket,
                        worker_result=prev.worker_result if prev else None,
                        verification=int_outcome.verification
                        or (prev.verification if prev else None),
                        integration=int_outcome.integration,
                        remediation_attempts=int_outcome.remediation_attempts,
                    )

    async def run_until_idle(
        self,
        *,
        parent_input_id: str | None = None,
    ) -> DispatchBatchResult:
        """Dispatch, verify, and integrate ready tickets until no runnable work remains."""
        active_tasks: dict[asyncio.Task[TicketDispatchOutcome], Ticket] = {}
        outcomes_by_id: dict[str, TicketDispatchOutcome] = {}

        try:
            await self._drain_dispatch_loop(
                active_tasks,
                outcomes_by_id,
                parent_input_id=parent_input_id,
            )
        except BaseException:
            await self._cleanup_in_flight(active_tasks)
            raise

        if not self._auto_integrate:
            ready_tickets = [
                t
                for t in self.ledger.list_tickets(
                    state=TicketState.READY_FOR_REVIEW, parent_input_id=parent_input_id
                )
            ]
            if ready_tickets:
                summary_lines = [
                    f"- {t.ticket_id} ({t.title}): {t.verification_summary or 'checked'}"
                    for t in ready_tickets
                ]
                bundle_item = self.attention_budget.enqueue_escalation(
                    self.ledger,
                    kind="review_bundle",
                    ticket_ids=[t.ticket_id for t in ready_tickets],
                    summary=_review_bundle_summary(ready_tickets),
                    detail="\n".join(summary_lines),
                )
                await self._publish(
                    EventType.SUPER_INBOX_UPDATED,
                    parent_input_id or ready_tickets[0].parent_input_id,
                    {
                        "item_id": bundle_item.item_id,
                        "ticket_ids": bundle_item.ticket_ids,
                        "kind": "review_bundle",
                    },
                )

        ordered_outcomes = tuple(
            outcomes_by_id[t.ticket_id]
            for t in self.ledger.list_tickets(parent_input_id=parent_input_id)
            if t.ticket_id in outcomes_by_id
        )
        integrated_ids = tuple(
            o.ticket.ticket_id for o in ordered_outcomes if o.ticket.state == TicketState.INTEGRATED
        )
        ready_ids = tuple(
            o.ticket.ticket_id
            for o in ordered_outcomes
            if o.ticket.state == TicketState.READY_FOR_REVIEW
        )
        blocked_ids = tuple(
            o.ticket.ticket_id
            for o in ordered_outcomes
            if o.ticket.state == TicketState.BLOCKED_ON_HUMAN
        )
        failed_ids = tuple(
            o.ticket.ticket_id for o in ordered_outcomes if o.ticket.state == TicketState.FAILED
        )

        await self._publish(
            EventType.SUPER_RUN_COMPLETED,
            parent_input_id or "super-agent",
            {
                "integrated": len(integrated_ids),
                "ready_for_review": len(ready_ids),
                "blocked": len(blocked_ids),
                "failed": len(failed_ids),
            },
        )
        return DispatchBatchResult(
            outcomes=ordered_outcomes,
            integrated_ids=integrated_ids,
            ready_for_review_ids=ready_ids,
            blocked_ids=blocked_ids,
            failed_ids=failed_ids,
            inbox_items=tuple(self.ledger.list_inbox(unresolved_only=True)),
            input_check=self._recorded_input_check(parent_input_id),
        )

    def _recorded_input_check(self, input_id: str | None) -> dict[str, Any] | None:
        if input_id is None:
            return None
        try:
            recorded = self.ledger.get_input(input_id).metadata.get(INPUT_CHECK_KEY)
        except KeyError:
            return None
        return dict(recorded) if isinstance(recorded, dict) else None


__all__ = [
    "FOLLOW_UPS_KEY",
    "NO_VERIFIER_SUMMARY",
    "UNVERIFIED_REASON",
    "ConflictContext",
    "ConflictRemediatorFn",
    "DispatchBatchResult",
    "SubagentTicketWorker",
    "SuperAgentDispatcher",
    "TicketDispatchOutcome",
    "TicketExecutionContext",
    "TicketVerificationResult",
    "TicketVerifierFn",
    "TicketWorkerFn",
    "WorkerExecutionResult",
    "is_unverified",
    "verify_patch_independently",
    "worker_session_id",
]
