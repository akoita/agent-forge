"""Keep a ticket's change when its check fails, so the next run or check starts from it.

A failed check says that the change is not proven, not that it is worthless: the
cause can be outside the code. The commit stays on its branch, noted in the
ticket's metadata, and never counts as ready to land. A retry continues from it,
and the check alone can run on it again without a model.
"""

from __future__ import annotations

import asyncio
from dataclasses import asdict, dataclass, replace
from types import SimpleNamespace
from typing import TYPE_CHECKING, Any, Literal

from agent_forge.agent.command_names import NAMED_LIKE_COMMAND_KEY
from agent_forge.orchestration.events import EventType
from agent_forge.orchestration.passing_work import PassingWork, left_out
from agent_forge.orchestration.super_agent import TicketState
from agent_forge.orchestration.super_agent_work import (
    CHECK_FAILED_KEY,
    CHECK_OUTPUT_KEY,
    CHECK_TIMED_OUT_REASON,
    GRANTED_HOSTS_KEY,
    ORIGINAL_TESTS_KEY,
    UNVERIFIED_REASON,
    TicketDispatchOutcome,
    _failure_detail,
    _git_sync,
    check_output_tail,
)
from agent_forge.orchestration.worktree import IntegrationResult

if TYPE_CHECKING:
    from pathlib import Path

    from agent_forge.orchestration.super_agent import Ticket, TicketLedger
    from agent_forge.orchestration.super_agent_work import (
        TicketVerificationResult,
        TicketVerifierFn,
        WorkerExecutionResult,
    )
    from agent_forge.orchestration.worktree import WorktreeManager

KEPT_WORK_KEY = "kept_work"
"""Ticket metadata: the change whose check failed (see :class:`KeptWork`), or empty."""

KEPT_WORK_NOTE = "Your earlier change is already in this working tree. Continue from it."
"""What a worker is told when it starts from the change of an earlier attempt."""

RECHECK_KEY = "recheck"
"""Ticket metadata: the next run only checks the kept change; no worker runs."""

NO_KEPT_WORK: dict[str, Any] = {KEPT_WORK_KEY: {}, RECHECK_KEY: False}
"""Metadata of a ticket that holds no change with a failed check."""

NO_FAILED_CHECK: dict[str, Any] = {**NO_KEPT_WORK, CHECK_FAILED_KEY: "", CHECK_OUTPUT_KEY: ""}
"""Metadata of a ticket whose change is ready: nothing of an earlier failure is left."""


@dataclass(frozen=True)
class KeptWork:
    """A committed change whose check failed."""

    commit: str
    base: str
    branch: str
    #: Hosts the user allowed for the run and the check of this same change.
    hosts: tuple[str, ...] = ()

    def to_metadata(self) -> dict[str, Any]:
        """This change as ticket metadata."""
        return {KEPT_WORK_KEY: {**asdict(self), "hosts": list(self.hosts)}, RECHECK_KEY: False}


def kept_work(ticket: Ticket) -> KeptWork | None:
    """The change *ticket* kept after its check failed, or ``None``."""
    noted = ticket.metadata.get(KEPT_WORK_KEY)
    if not isinstance(noted, dict) or not noted.get("commit") or not noted.get("base"):
        return None
    return KeptWork(
        commit=str(noted["commit"]),
        base=str(noted["base"]),
        branch=str(noted.get("branch") or ""),
        hosts=tuple(str(host) for host in noted.get("hosts") or ()),
    )


def usable_kept_work(repo_root: Path, ticket: Ticket) -> KeptWork | None:
    """Like :func:`kept_work`, or ``None`` when the repository no longer has the commit."""
    kept = kept_work(ticket)
    if kept is None:
        return None
    found = _git_sync(repo_root, "cat-file", "-e", f"{kept.commit}^{{commit}}")
    return kept if found.returncode == 0 else None


def kept_patch(repo_root: Path, kept: KeptWork) -> str:
    """The whole kept change as a patch on its base."""
    diff = _git_sync(
        repo_root,
        "diff",
        "--binary",
        "--no-ext-diff",
        "--no-textconv",
        kept.base,
        kept.commit,
        "--",
    )
    return diff.stdout.decode(errors="surrogateescape") if diff.returncode == 0 else ""


def failed_check_feedback(ticket: Ticket) -> str:
    """What the worker is told when it continues from the kept change."""
    parts = (
        KEPT_WORK_NOTE,
        str(ticket.metadata.get(CHECK_FAILED_KEY) or ""),
        str(ticket.metadata.get(CHECK_OUTPUT_KEY) or ""),
    )
    return "\n".join(part for part in parts if part)


def granted_hosts(result: WorkerExecutionResult) -> tuple[str, ...]:
    """Hosts the user allowed for the run that gave *result*; its check reaches them too."""
    hosts = result.metadata.get(GRANTED_HOSTS_KEY)
    return tuple(str(host) for host in hosts) if isinstance(hosts, list | tuple) else ()


def delete_kept_branch(repo_root: Path, kept: KeptWork | None) -> None:
    """Delete the branch of a kept change that is replaced or discarded.

    A branch that moved since, or that is checked out somewhere, stays: someone
    else uses it.
    """
    if kept is None or not kept.branch:
        return
    tip = _git_sync(repo_root, "rev-parse", "--verify", "--quiet", f"refs/heads/{kept.branch}")
    if tip.stdout.decode(errors="replace").strip() == kept.commit:
        _git_sync(repo_root, "branch", "-D", "--", kept.branch)


def discard_kept_work(repo_root: Path, ledger: TicketLedger, ticket: Ticket) -> Ticket:
    """Drop the kept change of a ticket that the user stopped or rejected."""
    kept = kept_work(ticket)
    if kept is None:
        return ticket
    delete_kept_branch(repo_root, kept)
    return ledger.update_ticket_metadata(ticket.ticket_id, NO_KEPT_WORK)


class KeptWorkMixin:
    """The dispatcher's steps around a change whose check failed."""

    if TYPE_CHECKING:
        ledger: TicketLedger
        hold_listed_changes: bool
        repo_root: Path
        worktree_manager: WorktreeManager
        _ticket_run_ids: dict[str, str]
        _ticket_patches: dict[str, str]
        _passing_work: dict[str, PassingWork]

        def _ticket_check(self, ticket: Ticket) -> tuple[TicketVerifierFn | None, str]: ...
        def _mark_cancelled_sync(self, ticket_id: str) -> None: ...

        async def _emit_ticket_state(
            self, event_type: EventType, ticket: Ticket, extra: dict[str, Any] | None = None
        ) -> None: ...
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
            branch: str = "",
        ) -> Ticket: ...
        async def _verify_candidate(
            self,
            verifying: Ticket,
            base_revision: str,
            patch: str,
            *,
            granted_hosts: tuple[str, ...] = (),
        ) -> TicketVerificationResult: ...

    async def _keep_failed_work(
        self,
        verifying: Ticket,
        finalized: Any,
        run_id: str,
        worker_result: WorkerExecutionResult,
        kept: KeptWork | None,
    ) -> KeptWork | None:
        """Note the change whose check failed; it replaces what an earlier attempt kept.

        An attempt that changed nothing leaves the earlier change as it is.
        """
        changed = bool(finalized.has_changes and finalized.commit_sha and finalized.patch.strip())
        await self.worktree_manager.remove(run_id, delete_branch=not changed)
        if not changed:
            return kept
        now = KeptWork(
            commit=finalized.commit_sha,
            base=finalized.base_revision,
            branch=finalized.branch,
            hosts=granted_hosts(worker_result),
        )
        self.ledger.update_ticket_metadata(verifying.ticket_id, now.to_metadata())
        await asyncio.to_thread(delete_kept_branch, self.repo_root, kept)
        return now

    def _can_check_cut_run(self, ticket: Ticket, finalized: Any) -> bool:
        """Whether the work of a run cut short by a limit can be checked like finished work."""
        if not finalized.has_changes or not finalized.patch.strip():
            return False
        verifier, command = self._ticket_check(ticket)
        return verifier is not None or bool(command.strip())

    def _note_passing_work(self, ticket: Ticket, run_id: str, lease: Any) -> PassingWork:
        """Prepare to note the change of *run_id* each time the ticket's check passes in it."""
        passing = PassingWork(
            self._ticket_check(ticket)[1], lambda: self.worktree_manager.capture_diff(lease)
        )
        self._passing_work[run_id] = passing
        return passing

    async def _verify_run(
        self,
        verifying: Ticket,
        finalized: Any,
        run_id: str,
        worker_result: WorkerExecutionResult,
    ) -> tuple[Any, str, TicketVerificationResult]:
        """Check the change a run ended with, or else the last one that passed inside it.

        Returns:
            The change to go on with, the run its worktree belongs to, and what the
            check said about it.
        """
        passing = self._passing_work.pop(run_id, None)
        hosts = granted_hosts(worker_result)
        try:
            result = await self._verify_candidate(
                verifying, finalized.base_revision, finalized.patch, granted_hosts=hosts
            )
            if not result.passed and passing is not None and passing.patch.strip():
                used = await self._use_passing_work(verifying, finalized, run_id, passing, hosts)
                if used is not None:
                    finalized, run_id, result = used
        except asyncio.CancelledError:
            await self.worktree_manager.remove(run_id, delete_branch=True)
            self._mark_cancelled_sync(verifying.ticket_id)
            raise
        if result.passed and not worker_result.success:
            why = worker_result.error.rstrip(".") or "it reached a limit"
            result = replace(
                result, summary=f"{result.summary}. The agent was cut short ({why}): look it over"
            )
        return finalized, run_id, result

    async def _use_passing_work(
        self,
        verifying: Ticket,
        finalized: Any,
        run_id: str,
        passing: PassingWork,
        hosts: tuple[str, ...],
    ) -> tuple[Any, str, TicketVerificationResult] | None:
        """Return the version noted in *passing* as the run's change, when it passes."""
        if passing.patch == finalized.patch:
            return None
        result = await self._verify_candidate(
            verifying, finalized.base_revision, passing.patch, granted_hosts=hosts
        )
        if not result.passed:
            return None
        manager = self.worktree_manager
        passed_id = f"{run_id}-passed"
        lease = await manager.create(passed_id, base_ref=finalized.base_revision)
        applied = await asyncio.to_thread(
            _git_sync,
            lease.worktree_path,
            "apply",
            "-",
            input_bytes=passing.patch.encode(errors="surrogateescape"),
        )
        if applied.returncode != 0:
            await manager.remove(passed_id, delete_branch=True)
            return None
        used = await manager.finalize(
            passed_id,
            commit_message=f"super-agent({verifying.ticket_id}): {verifying.title[:60]}",
            keep_changed_worktree=False,
        )
        files = await asyncio.to_thread(
            left_out, self.repo_root, used.commit_sha or "", finalized.commit_sha or ""
        )
        await manager.remove(run_id, delete_branch=True)
        summary = (
            f"{result.summary}. This is the last version that passed inside the run. Later "
            f"edits broke the check and were left out: {', '.join(files)}"
        )
        return used, passed_id, replace(result, summary=summary)

    async def _fail_worker_run(
        self,
        ticket: Ticket,
        worker_result: WorkerExecutionResult,
        finalized: Any,
        kept: KeptWork | None,
        verification: TicketVerificationResult | None = None,
    ) -> TicketDispatchOutcome:
        """End a ticket whose worker stopped, and note the unfinished work it left.

        *verification* is what the check said about that work, when it ran.
        """
        has_work = finalized is not None and finalized.has_changes and finalized.commit_sha
        partial = finalized if has_work else None
        if partial is not None:
            await asyncio.to_thread(delete_kept_branch, self.repo_root, kept)
        reason = worker_result.error or "Worker execution failed."
        if partial is not None and verification is not None:
            reason = (
                f"{reason.rstrip('.')}. The unfinished work fails its check "
                f"({verification.summary}). It is kept on {partial.branch}"
            )
        failed = self.ledger.transition_ticket(
            ticket.ticket_id,
            TicketState.FAILED,
            blocked_reason=reason,
            branch=partial.branch if partial is not None else None,
            metadata_update={
                # Unfinished work holds what an earlier attempt kept.
                **(NO_KEPT_WORK if partial is not None else {}),
                "stopped_on_limit": bool(worker_result.metadata.get("stopped_on_limit")),
                "stopped_on_refusals": bool(worker_result.metadata.get("stopped_on_refusals")),
                "partial_commit": partial.commit_sha if partial is not None else "",
                "worker_session_id": worker_result.session_id,
            },
        )
        await self._emit_ticket_state(
            EventType.SUPER_TICKET_FAILED,
            failed,
            {"error": worker_result.error or "worker_failed"},
        )
        return TicketDispatchOutcome(
            ticket=failed, worker_result=worker_result, verification=verification
        )

    async def _ask_about_failed_check(
        self,
        verifying: Ticket,
        verification: TicketVerificationResult,
        reason: str,
        kept: KeptWork | None,
    ) -> Ticket:
        """Stop a ticket whose check failed until someone says what to do; its change stays."""
        return await self._escalate_to_human(
            verifying,
            kind="approval",
            options=["retry", "cancel"],
            blocked_reason=reason,
            summary=f"{verifying.title}: verification failed",
            detail=_failure_detail(verification),
            verification_summary=verification.summary,
            branch=kept.branch if kept is not None else "",
            # The card shows why the check failed, not only its exit code.
            metadata_update={
                "verification_reason": verification.reason,
                RECHECK_KEY: False,
                CHECK_FAILED_KEY: reason,
                CHECK_OUTPUT_KEY: check_output_tail(verification),
            },
        )

    async def _check_kept_work(self, ticket: Ticket, kept: KeptWork) -> TicketDispatchOutcome:
        """Run only the check, on the change an earlier run left. No worker and no model run."""
        self.ledger.transition_ticket(ticket.ticket_id, TicketState.DISPATCHED)
        verifying = self.ledger.transition_ticket(
            ticket.ticket_id, TicketState.VERIFYING, branch=kept.branch
        )
        await self._emit_ticket_state(EventType.SUPER_TICKET_UPDATED, verifying)
        patch = await asyncio.to_thread(kept_patch, self.repo_root, kept)
        try:
            verification = await self._verify_candidate(
                verifying, kept.base, patch, granted_hosts=kept.hosts
            )
        except asyncio.CancelledError:
            # Stopping a check takes nothing away: the change waits as it did before.
            reason = str(ticket.metadata.get(CHECK_FAILED_KEY) or "The check was stopped.")
            self.ledger.transition_ticket(
                verifying.ticket_id,
                TicketState.BLOCKED_ON_HUMAN,
                blocked_reason=reason,
                metadata_update={RECHECK_KEY: False, CHECK_FAILED_KEY: reason},
            )
            raise
        if verification.passed or verification.reason == CHECK_TIMED_OUT_REASON:
            finalized = SimpleNamespace(branch=kept.branch, commit_sha=kept.commit, patch=patch)
            return await self._hand_over(verifying, finalized, "", None, verification)
        blocked = await self._ask_about_failed_check(
            verifying,
            verification,
            f"The check failed again on the same change: {verification.summary}",
            kept,
        )
        return TicketDispatchOutcome(ticket=blocked, verification=verification)

    async def _hold_redone(
        self, ticket: Ticket, run_id: str, finalized: Any, verification: TicketVerificationResult
    ) -> IntegrationResult | None:
        """Keep a change redone after a conflict for a person, when it lists new files.

        Returns ``None`` when it may merge: nothing is listed, the run holds no
        change, or the ticket's record already names the same files, which a
        person then chose to land.
        """
        alike = verification.named_like_command
        if not self.hold_listed_changes or alike is None:
            return None
        if not alike.adds_to(ticket.metadata.get(NAMED_LIKE_COMMAND_KEY)):
            return None
        await self.worktree_manager.remove(run_id, delete_branch=False)
        self.ledger.update_ticket_metadata(
            ticket.ticket_id,
            {NAMED_LIKE_COMMAND_KEY: asdict(alike), "redone_branch": finalized.branch},
        )
        return IntegrationResult(
            run_id=run_id,
            branch=finalized.branch,
            target_branch="",
            strategy="merge",
            status="conflict",
            detail=(
                f"The change was redone after the conflict and passed its check, but it was "
                f"not merged. It is kept on the branch {finalized.branch}. {alike.summary()}. "
                "Merge that branch yourself to take it, or approve this item to have the "
                "work done again."
            ),
        )

    async def _hand_over(
        self,
        verifying: Ticket,
        finalized: Any,
        run_id: str,
        worker_result: WorkerExecutionResult | None,
        verification: TicketVerificationResult,
    ) -> TicketDispatchOutcome:
        """Move a changed ticket to review, marked unchecked when no check finished."""
        compared = verification.original_tests
        alike = verification.named_like_command
        reason = UNVERIFIED_REASON if verification.reason == "no_verifier" else verification.reason
        if run_id:
            self._ticket_run_ids[verifying.ticket_id] = run_id
        else:
            self._ticket_run_ids.pop(verifying.ticket_id, None)
        self._ticket_patches[verifying.ticket_id] = finalized.patch
        update: dict[str, Any] = {
            **NO_FAILED_CHECK,
            "commit_sha": finalized.commit_sha,
            "verification_reason": reason,
            "verification_exit_code": verification.exit_code if verification.passed else None,
            "worktree_run_id": run_id,
            ORIGINAL_TESTS_KEY: asdict(compared) if compared is not None else {},
            NAMED_LIKE_COMMAND_KEY: asdict(alike) if alike else {},
        }
        if worker_result is not None:
            update["worker_session_id"] = worker_result.session_id
        ready = self.ledger.transition_ticket(
            verifying.ticket_id,
            TicketState.READY_FOR_REVIEW,
            branch=finalized.branch,
            verification_summary=verification.summary,
            metadata_update=update,
        )
        await self._emit_ticket_state(
            EventType.SUPER_TICKET_VERIFIED
            if verification.passed
            else EventType.SUPER_TICKET_UPDATED,
            ready,
            {"verification_reason": reason},
        )
        return TicketDispatchOutcome(
            ticket=ready, worker_result=worker_result, verification=verification
        )


__all__ = [
    "KEPT_WORK_KEY",
    "KEPT_WORK_NOTE",
    "NO_FAILED_CHECK",
    "NO_KEPT_WORK",
    "RECHECK_KEY",
    "KeptWork",
    "KeptWorkMixin",
    "delete_kept_branch",
    "discard_kept_work",
    "failed_check_feedback",
    "granted_hosts",
    "kept_patch",
    "kept_work",
    "usable_kept_work",
]
