"""Land finished Super-Agent threads: merge, pull requests, apply and pull."""

from __future__ import annotations

import asyncio
import logging
from typing import TYPE_CHECKING, Any, Literal

from agent_forge.agent.command_names import NAMED_LIKE_COMMAND_KEY, NamedLikeCommand
from agent_forge.connections import ConnectionSetupError
from agent_forge.connections.github_sign_in import SignInSource, sign_in, sign_in_offer
from agent_forge.orchestration.super_agent import (
    START_SNAPSHOT_KEY,
    TicketState,
)
from agent_forge.orchestration.super_agent_dispatcher import (
    FOLLOW_UPS_KEY,
    SuperAgentDispatcher,
    TicketExecutionContext,
    WorkerExecutionResult,
)
from agent_forge.orchestration.super_agent_store import (
    close_settled_inbox_items,
    keep_ticket_change,
    ticket_diff_revisions,
)
from agent_forge.sandbox.base import PROTECTED_WORKSPACE_PATHS, protected_workspace_path
from agent_forge.sandbox.protected_links import holds, lies_in, linked_places
from agent_forge.super_agent.checkout_snapshot import SnapshotError, rebase_onto_head
from agent_forge.super_agent.cut_threads import thread_worktrees
from agent_forge.super_agent.ownership import acts_on_threads, runs_elsewhere
from agent_forge.super_agent.result_facts import changed_lines, review_policy
from agent_forge.super_agent.shadow_repo import (
    is_private_copy,
    user_folder,
)
from agent_forge.super_agent.super_thread_earlier import EARLIER_RESULT_KEY, earlier_result
from agent_forge.super_agent.super_thread_state import (
    _NOT_GIT_DETAIL,
    _RESOLVE_NOTE,
    _STATUS_BY_STATE,
    REPLACED_BRANCH_KEY,
    ThreadError,
    ThreadSignInError,
    _files_phrase,
    _git_out,
    _merge_blocked_detail,
    _ThreadServiceState,
)
from agent_forge.super_agent.thread_apply import (
    ApplyError,
    apply_change,
    changed_files,
    prepare_resolution,
)
from agent_forge.super_agent.thread_pr import (
    GitHubSignInError,
    PullRequestError,
    github_repo,
    pull_current_branch,
)
from agent_forge.super_agent.thread_pr_text import PullRequestText, pull_request_text

if TYPE_CHECKING:
    from collections.abc import Sequence
    from pathlib import Path

    from agent_forge.orchestration.super_agent import Ticket, TicketLedger


_logger = logging.getLogger(__name__)


class ThreadLandingMixin(_ThreadServiceState):
    """Land finished Super-Agent threads: merge, pull requests, apply and pull."""

    @acts_on_threads
    async def integrate_thread(
        self,
        root: Path,
        ticket_id: str,
        *,
        strategy: Literal["merge", "rebase"] = "merge",
    ) -> dict[str, Any]:
        """Merge a ready thread's branch into the current branch with git.

        Uncommitted changes that the branch does not touch stay as they are.
        Studio never stashes or rewrites them: when they overlap the branch,
        nothing merges, the thread keeps its committed branch, and the result's
        ``integration`` says why.

        Raises:
            ThreadError: The thread is not ready.
        """
        if is_private_copy(root):
            raise ThreadError(_NOT_GIT_DETAIL)
        async with self._integrate_lock:
            return await self._integrate_locked(root, ticket_id, strategy=strategy)

    async def _integrate_locked(
        self,
        root: Path,
        ticket_id: str,
        *,
        strategy: Literal["merge", "rebase"],
    ) -> dict[str, Any]:
        ledger = await asyncio.to_thread(self._load, root)
        ticket = self._get(ledger, ticket_id)
        if ticket.state not in (TicketState.READY_FOR_REVIEW, TicketState.CONFLICT):
            status = _STATUS_BY_STATE.get(ticket.state, ticket.state.value)
            raise ThreadError(f"Only a ready thread can be integrated; this one is {status}.")
        ticket = await self._off_snapshot(root, ledger, ticket)

        async def _noop(_ctx: TicketExecutionContext) -> WorkerExecutionResult:
            return WorkerExecutionResult(success=False, error="No worker execution configured")

        dispatcher = SuperAgentDispatcher(
            repo_path=root, ledger=ledger, worker_fn=_noop, merge_strategy=strategy
        )
        outcomes = await dispatcher.integrate_ready_tickets(ticket_ids=[ticket.ticket_id])
        await asyncio.to_thread(close_settled_inbox_items, ledger)
        final = ledger.get_ticket(ticket.ticket_id)
        rt = self._rt(ticket.ticket_id)
        integration = outcomes[0].integration if outcomes else None
        blocked: dict[str, Any] | None = None
        if final.state == TicketState.INTEGRATED:
            rt.add("state", "Merged into your branch")
        elif integration is not None and integration.status in ("dirty", "error"):
            # The work is intact and committed on its branch; only the folder blocked the merge.
            blocked = {
                "status": integration.status,
                "detail": _merge_blocked_detail(integration.detail, final.branch),
                "files": list(integration.conflicted_files),
            }
            rt.add("blocked", f"Not merged: {integration.detail}")
        else:
            reason = final.blocked_reason or (integration.detail if integration else "")
            rt.add("error", f"Merge did not complete: {reason or final.state.value}")
        rt.integration = blocked
        self._changed.set()
        return self._summary(final)

    def _pr_ticket(self, root: Path, ticket_id: str) -> tuple[TicketLedger, Ticket]:
        """The thread a pull request can be opened for.

        Raises:
            ThreadError: The thread has no committed work to open one for.
        """
        if is_private_copy(root):
            raise ThreadError(_NOT_GIT_DETAIL)
        ledger = self._load(root)
        ticket = self._get(ledger, ticket_id)
        if ticket.state not in (TicketState.READY_FOR_REVIEW, TicketState.CONFLICT):
            raise ThreadError("Only a thread with committed work can open a pull request.")
        if not ticket.branch:
            raise ThreadError("This thread has no branch to open a pull request for.")
        return ledger, ticket

    def _pr_text(self, root: Path, ticket: Ticket) -> PullRequestText:
        """The text the user last wrote for this commit, else one from the thread's results."""
        written = self._rt(ticket.ticket_id).pr_text
        if written is not None and written[0] == ticket.metadata.get("commit_sha"):
            return written[1]
        return pull_request_text(
            ticket,
            report=self._worker_report(ticket),
            project_folder=root,
            policy=review_policy(root),
            lines=changed_lines(root, ticket.branch),
        )

    def _worker_report(self, ticket: Ticket) -> str:
        """The message the worker ended its last run with, or empty when it was cut short."""
        messages = [m for m in self._worker_messages(ticket) if m.content or m.tool_calls]
        if not messages or messages[-1].tool_calls:
            return ""
        last = messages[-1]
        role = getattr(last.role, "value", str(last.role))
        return str(last.content or "").strip() if role == "assistant" else ""

    async def pull_request_text(self, root: Path, ticket_id: str) -> PullRequestText:
        """What the thread's pull request would say, for the user to read first.

        Raises:
            ThreadError: The thread has no committed work to open one for.
        """
        _ledger, ticket = await asyncio.to_thread(self._pr_ticket, root, ticket_id)
        return await asyncio.to_thread(self._pr_text, root, ticket)

    @acts_on_threads
    async def open_thread_pr(
        self, root: Path, ticket_id: str, *, text: PullRequestText | None = None
    ) -> dict[str, Any]:
        """Push a ready thread's branch and open a pull request into the current branch.

        The user's working tree is not touched. The thread stays ready with its
        pull request linked; merging happens on GitHub.

        Args:
            root: The user's repository.
            ticket_id: The thread.
            text: What the user wants it to say. Kept until it is open, so a sign-in
                or a failure in between does not lose it. Defaults to
                :meth:`pull_request_text`.

        Raises:
            ThreadError: The thread is not ready, or the pull request could not be opened.
        """
        async with self._integrate_lock:
            ledger, ticket = await asyncio.to_thread(self._pr_ticket, root, ticket_id)
            existing = str(ticket.metadata.get("pr_url") or "")
            if existing:
                return self._summary(ticket)
            ticket = await self._off_snapshot(root, ledger, ticket)
            rt = self._rt(ticket.ticket_id)
            if text is not None:
                if not text.title.strip():
                    raise ThreadError("The pull request needs a title.", status_code=400)
                rt.pr_text = (ticket.metadata.get("commit_sha"), text)
            said = await asyncio.to_thread(self._pr_text, root, ticket)
            try:
                url = await self._open_pr(
                    root, branch=ticket.branch, title=said.title, body=said.body
                )
            except GitHubSignInError as exc:
                offer = await asyncio.to_thread(sign_in_offer, exc.repo)
                rt.integration = {
                    "status": "sign_in",
                    "detail": str(exc),
                    "files": [],
                    "sign_in": offer.as_dict(),
                }
                rt.add("blocked", f"No pull request: {exc}")
                self._changed.set()
                raise ThreadSignInError(str(exc), offer) from exc
            except PullRequestError as exc:
                rt.integration = {"status": "error", "detail": str(exc), "files": []}
                rt.add("blocked", f"No pull request: {exc}")
                self._changed.set()
                raise ThreadError(str(exc)) from exc
            ledger.update_ticket_metadata(ticket.ticket_id, {"pr_url": url})
            rt.integration = None
            rt.pr_text = None
            rt.add("state", f"Opened a pull request: {url}")
            self._changed.set()
            return self._summary(ledger.get_ticket(ticket.ticket_id))

    async def sign_in_and_open_pr(
        self, root: Path, ticket_id: str, *, source: SignInSource, token: str = ""
    ) -> dict[str, Any]:
        """Sign in to GitHub the way the user chose, then open the thread's pull request.

        Only a person may choose: no agent tool calls this.

        Raises:
            ThreadError: The sign-in cannot be used, or the pull request could not be opened.
        """
        try:
            repo = await asyncio.to_thread(github_repo, root)
            await sign_in(repo, source=source, token=token)
        except (ConnectionSetupError, PullRequestError) as exc:
            raise ThreadError(str(exc), status_code=400) from exc
        return await self.open_thread_pr(root, ticket_id)

    @acts_on_threads
    async def apply_thread(
        self,
        root: Path,
        ticket_id: str,
        *,
        paths: list[str] | None = None,
        markers: bool = False,
    ) -> dict[str, Any]:
        """Apply a thread's change to the user's files as uncommitted edits.

        Each file merges three ways with the user's own edits; nothing is
        written unless every file merges cleanly. With *markers*, clashing
        lines are written with conflict markers for the user to fix instead.
        Applying the whole change marks the thread as landed; applying some
        files leaves it ready.

        Raises:
            ThreadError: The thread has no committed change to apply.
        """
        async with self._integrate_lock:
            ledger = await asyncio.to_thread(self._load, root)
            ticket = self._get(ledger, ticket_id)
            if ticket.state not in (TicketState.READY_FOR_REVIEW, TicketState.CONFLICT):
                status = _STATUS_BY_STATE.get(ticket.state, ticket.state.value)
                raise ThreadError(
                    f"Only a thread with committed work can be applied; this one is {status}."
                )
            revisions = await asyncio.to_thread(self._apply_revisions, root, ticket)
            try:
                result = await asyncio.to_thread(
                    apply_change,
                    user_folder(root),
                    revisions[0],
                    revisions[1],
                    paths=paths,
                    git_cwd=root,
                    markers=markers,
                )
            except ApplyError as exc:
                raise ThreadError(str(exc)) from exc
            rt = self._rt(ticket.ticket_id)
            if result.conflicts:
                files = ", ".join(result.conflicts[:4])
                more = len(result.conflicts) - 4
                files += f" and {more} more" if more > 0 else ""
                rt.integration = {
                    "status": "conflict",
                    "detail": (
                        f"Not applied: your edits to {files} change the same lines as this "
                        "thread. Nothing was written. Let the thread resolve it against your "
                        "files, or apply it with conflict markers and fix them yourself."
                    ),
                    "files": list(result.conflicts),
                }
                rt.add("blocked", f"Not applied: lines clash in {files}")
                self._changed.set()
                return self._summary(ledger.get_ticket(ticket.ticket_id))
            rt.integration = None
            touched = result.applied or result.unchanged
            if paths is not None:
                rt.add("state", f"Applied {', '.join(touched) or 'nothing'} to your files")
                self._changed.set()
                return self._summary(ledger.get_ticket(ticket.ticket_id))
            final = await self._mark_applied(root, ledger, ticket, touched, list(result.marked))
            await asyncio.to_thread(close_settled_inbox_items, ledger)
            if result.marked:
                rt.add(
                    "state",
                    f"Applied with conflict markers in {_files_phrase(result.marked)}: "
                    "fix the marked lines, then commit",
                )
            else:
                rt.add("state", "Applied to your files, not committed")
            self._changed.set()
            return self._summary(final)

    async def _mark_applied(
        self,
        root: Path,
        ledger: TicketLedger,
        ticket: Ticket,
        files: list[str],
        marked: list[str],
    ) -> Ticket:
        """Record that a thread's whole change is in the user's files, and drop its branch."""
        if ticket.branch:
            kept = await asyncio.to_thread(
                lambda: keep_ticket_change(
                    root,
                    ticket.ticket_id,
                    ticket.branch,
                    start=str(ticket.metadata.get(START_SNAPSHOT_KEY) or ""),
                )
            )
            if kept:
                await self._drop_thread_branch(root, ticket.branch)
        return ledger.transition_ticket(
            ticket.ticket_id,
            TicketState.INTEGRATED,
            metadata_update={
                "integration_status": "applied",
                "applied_files": files,
                "marked_files": marked,
            },
        )

    async def _off_snapshot(self, root: Path, ledger: TicketLedger, ticket: Ticket) -> Ticket:
        """Move a thread that started from the user's uncommitted files onto ``HEAD``.

        A merge or pull request must carry only the thread's own change, never
        the user's uncommitted edits it started from (#633).

        Raises:
            ThreadError: The change needs those edits, which ``HEAD`` lacks.
        """
        snapshot = str(ticket.metadata.get(START_SNAPSHOT_KEY) or "")
        if not snapshot or not ticket.branch:
            return ticket
        try:
            await asyncio.to_thread(rebase_onto_head, root, snapshot, ticket.branch)
        except SnapshotError as exc:
            raise ThreadError(str(exc), status_code=409) from exc
        return ledger.update_ticket_metadata(ticket.ticket_id, {START_SNAPSHOT_KEY: ""})

    @staticmethod
    def _apply_revisions(root: Path, ticket: Ticket) -> tuple[str, str]:
        """The (base, tip) to apply: from the user's files after a resolution, else the branch."""
        base = str(ticket.metadata.get("apply_base") or "")
        branch = ticket.branch.strip()
        if (
            base
            and branch
            and _git_out(root, "cat-file", "-e", f"{base}^{{commit}}").returncode == 0
            and _git_out(
                root, "rev-parse", "--verify", "--quiet", f"refs/heads/{branch}"
            ).returncode
            == 0
        ):
            return base, f"refs/heads/{branch}"
        revisions = ticket_diff_revisions(root, ticket)
        if revisions is None:
            raise ThreadError("This thread's change is no longer available to apply.")
        return revisions

    async def host_run_files(self, root: Path, ticket_ids: Sequence[str]) -> list[str]:
        """Files in these threads' changes that the user's own programs may run.

        Editor tasks, hooks and plugins run outside the sandbox, so such a
        change lands only when the user says so.
        """

        def _read() -> list[str]:
            ledger = self._load(root)
            found: set[str] = set()
            # Programs also run what a link at such a path leads to.
            linked = linked_places(root, PROTECTED_WORKSPACE_PATHS)
            # A file or link in place of a folder above one decides what is there.
            above = (*PROTECTED_WORKSPACE_PATHS, *linked)
            for ticket_id in ticket_ids:
                old, new = self._apply_revisions(root, self._get(ledger, ticket_id))
                found |= {
                    p
                    for p in changed_files(root, old, new)
                    if protected_workspace_path(p) or lies_in(p, linked) or holds(p, above)
                }
            return sorted(found)

        try:
            return await asyncio.to_thread(_read)
        except ApplyError as exc:
            raise ThreadError(str(exc)) from exc

    async def held_for_person(self, root: Path, ticket_ids: Sequence[str]) -> list[str]:
        """Say, for each of these threads that waits for a person to look, what it adds.

        A thread waits when its check listed new files named like a word of its
        check command, or could not list them.
        """

        def _read() -> list[str]:
            ledger = self._load(root)
            held: list[str] = []
            for ticket_id in ticket_ids:
                record = self._get(ledger, ticket_id).metadata.get(NAMED_LIKE_COMMAND_KEY)
                alike = NamedLikeCommand.from_record(record or None)
                if alike is not None and alike.waits_for_person:
                    held.append(f"{ticket_id}: {alike.summary()}")
            return held

        return await asyncio.to_thread(_read)

    @acts_on_threads
    async def resolve_thread(self, root: Path, ticket_id: str) -> dict[str, Any]:
        """Have the thread resolve its clash with the user's current files.

        The thread runs again from its own work, with the user's version of each
        clashing file merged in and conflict markers where lines clash. It
        resolves them in its worktree and commits. Applying it afterwards merges
        cleanly as long as those files do not change again. The user's files
        and index are not touched.

        Raises:
            ThreadError: The thread has no committed change, or nothing clashes.
        """
        async with self._integrate_lock:
            ledger = await asyncio.to_thread(self._load, root)
            ticket = self._get(ledger, ticket_id)
            if ticket.state not in (TicketState.READY_FOR_REVIEW, TicketState.CONFLICT):
                status = _STATUS_BY_STATE.get(ticket.state, ticket.state.value)
                raise ThreadError(
                    f"Only a thread with committed work can be resolved; this one is {status}."
                )
            revisions = await asyncio.to_thread(self._apply_revisions, root, ticket)
            try:
                resolution = await asyncio.to_thread(
                    prepare_resolution, user_folder(root), *revisions, git_cwd=root
                )
            except ApplyError as exc:
                raise ThreadError(str(exc)) from exc
            if resolution is None:
                raise ThreadError(
                    "Nothing clashes with your files any more. You can apply it now.",
                    status_code=409,
                )
            # Keep the user's snapshot reachable while the thread works.
            _git_out(
                root,
                "update-ref",
                f"refs/agent-forge/tickets/{ticket.ticket_id}/yours",
                resolution.yours,
            )
            files = _files_phrase(resolution.files)
            note = _RESOLVE_NOTE.format(files=", ".join(resolution.files))
            notes = [*list(ticket.metadata.get(FOLLOW_UPS_KEY) or []), note]
            ledger.transition_ticket(
                ticket.ticket_id,
                TicketState.BLOCKED_ON_HUMAN,
                blocked_reason="Resolving against your files.",
                metadata_update={
                    FOLLOW_UPS_KEY: notes,
                    **earlier_result(ticket),
                    "resume_from": resolution.marked,
                    "apply_base": resolution.yours,
                },
            )
            ticket = ledger.transition_ticket(
                ticket.ticket_id, TicketState.ADMITTED, blocked_reason="", verification_summary=""
            )
            rt = self._rt(ticket.ticket_id)
            rt.add("state", f"Resolving the clash with your files in {files}")
            self._launch(root, ticket.ticket_id, ticket.parent_input_id, None, None)
            self._changed.set()
            return {**self._summary(ledger.get_ticket(ticket.ticket_id)), "outcome": "resolving"}

    async def refresh_pull_requests(self, root: Path) -> list[dict[str, Any]]:
        """Check open pull requests on GitHub; mark the merged ones as landed.

        Returns:
            The threads whose pull request changed state.
        """
        if runs_elsewhere(root):
            return []  # the program that runs the threads follows their pull requests
        ledger = await asyncio.to_thread(self._load, root)
        changed: list[dict[str, Any]] = []
        for ticket in ledger.list_tickets():
            url = str(ticket.metadata.get("pr_url") or "")
            if (
                not url
                or not self._is_thread(ticket)
                or ticket.state not in (TicketState.READY_FOR_REVIEW, TicketState.CONFLICT)
            ):
                continue
            try:
                state = await self._pr_state(url)
            except PullRequestError as exc:
                _logger.info("Could not read pull request %s: %s", url, exc)
                continue
            if state["state"] == str(ticket.metadata.get("pr_state") or "open"):
                continue
            if state["state"] == "merged":
                if ticket.branch:
                    kept = await asyncio.to_thread(
                        keep_ticket_change, root, ticket.ticket_id, ticket.branch
                    )
                    if kept:
                        await self._drop_thread_branch(root, ticket.branch)
                updated = ledger.transition_ticket(
                    ticket.ticket_id,
                    TicketState.INTEGRATED,
                    metadata_update={
                        "integration_status": "pr_merged",
                        "pr_state": "merged",
                        "merged_revision": state.get("merge_commit", ""),
                    },
                )
                self._rt(ticket.ticket_id).add("state", "Pull request merged on GitHub")
            else:
                updated = ledger.update_ticket_metadata(
                    ticket.ticket_id, {"pr_state": state["state"]}
                )
                self._rt(ticket.ticket_id).add("state", f"Pull request {state['state']}")
            changed.append(self._summary(updated))
        if changed:
            await asyncio.to_thread(close_settled_inbox_items, ledger)
            self._changed.set()
        return changed

    async def _drop_thread_branch(self, root: Path, branch: str) -> None:
        """Delete a thread's local branch that no longer holds anything to land.

        Called once the change is kept under private refs (its diff stays
        viewable) or a newer run replaced it. Only branches under the thread
        prefix are touched, so the user's own branches are never deleted, and
        nothing is pushed or deleted on a remote.
        """
        manager = thread_worktrees(root, self._config())
        try:
            await manager.remove_branch(branch)
        except Exception as exc:  # noqa: BLE001 — cleanup is best effort, logged
            _logger.warning("Could not delete thread branch %s: %s", branch, exc)

    async def _drop_replaced_branch(
        self, root: Path, ledger: TicketLedger, ticket: Ticket
    ) -> Ticket:
        """Delete the branch an earlier run left, once a re-run committed a new one.

        A re-run starts again from the user's files, so the earlier branch is
        superseded. It is deleted only after the new run produced its own
        branch: a re-run that fails keeps the earlier work.
        """
        if ticket.state == TicketState.READY_FOR_REVIEW and ticket.metadata.get(EARLIER_RESULT_KEY):
            # This run committed its own result, so the earlier one is no longer needed.
            ticket = ledger.update_ticket_metadata(ticket.ticket_id, {EARLIER_RESULT_KEY: {}})
        replaced = str(ticket.metadata.get(REPLACED_BRANCH_KEY) or "")
        if (
            not replaced
            or not ticket.branch
            or ticket.state
            not in (
                TicketState.READY_FOR_REVIEW,
                TicketState.CONFLICT,
            )
        ):
            return ticket
        if replaced != ticket.branch:
            await self._drop_thread_branch(root, replaced)
        return await asyncio.to_thread(
            ledger.update_ticket_metadata, ticket.ticket_id, {REPLACED_BRANCH_KEY: ""}
        )

    @acts_on_threads
    async def pull(self, root: Path) -> str:
        """Fast-forward the user's branch from ``origin``, after a pull request merged.

        Threads that waited for this update start on the updated files.

        Raises:
            ThreadError: Git could not fast-forward; the message says why.
        """
        if is_private_copy(root):
            raise ThreadError(_NOT_GIT_DETAIL)
        async with self._integrate_lock:
            try:
                summary = await asyncio.to_thread(pull_current_branch, root)
            except PullRequestError as exc:
                raise ThreadError(str(exc)) from exc
            started = await self._release_held(root)
        self._changed.set()
        if started:
            summary += " The waiting thread starts." if started == 1 else " Waiting threads start."
        return summary
