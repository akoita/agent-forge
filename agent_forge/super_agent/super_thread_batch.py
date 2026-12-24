"""Apply every finished Super-Agent thread to the user's files in one step, and undo it."""

from __future__ import annotations

import asyncio
import contextlib
import json
import logging
import time
from dataclasses import dataclass, field
from typing import TYPE_CHECKING, Any, Literal

from agent_forge.orchestration.super_agent import TicketState
from agent_forge.orchestration.super_agent_store import (
    close_settled_inbox_items,
    resolve_ledger_dir,
)
from agent_forge.orchestration.super_agent_work import (
    CHECK_COMMAND_KEY,
    REPORTED_PROBLEMS_KEY,
    TicketVerificationResult,
    check_output_tail,
    verify_patch_independently,
)
from agent_forge.super_agent.ownership import acts_on_threads, spawn_holding
from agent_forge.super_agent.shadow_repo import (
    FolderCopyError,
    is_private_copy,
    refresh_copy,
    user_folder,
)
from agent_forge.super_agent.super_thread_landing import ThreadLandingMixin
from agent_forge.super_agent.super_thread_state import (
    ANSWER_KINDS,
    ThreadError,
    _files_phrase,
    _git_out,
)
from agent_forge.super_agent.thread_apply import ApplyError, apply_change
from agent_forge.super_agent.thread_batch import (
    BatchPlan,
    ThreadChange,
    patch_from_head,
    plan_batch,
    record_plan,
    tree_of,
    write_plan,
)

if TYPE_CHECKING:
    from collections.abc import Awaitable, Callable
    from pathlib import Path

    from agent_forge.config import ForgeConfig
    from agent_forge.orchestration.super_agent import Ticket, TicketLedger

    #: Checks a combined change in a clean copy. Tests pass a fake.
    CombinedCheck = Callable[..., Awaitable[TicketVerificationResult]]

_logger = logging.getLogger(__name__)

_BATCH_FILE = "studio-thread-batch.json"
_BATCH_REF = "refs/agent-forge/batch"
_LANDABLE = (TicketState.READY_FOR_REVIEW, TicketState.CONFLICT)
#: How often a thread resolves its own clash before "Apply as they finish" waits for the user.
_MAX_AUTO_RESOLVES = 2
#: A batch that ends sooner than this answers the request that started it.
_QUICK_SECONDS = 2.0


@dataclass
class BatchState:
    """The last batch of a folder, as Studio shows it."""

    state: Literal["working", "done", "failed"] = "done"
    detail: str = ""
    #: The end of the check's output, when the combined change failed it.
    output: str = ""
    #: The combined change failed its check, so the user may apply it anyway.
    check_failed: bool = False
    thread_ids: list[str] = field(default_factory=list)
    applied: list[str] = field(default_factory=list)
    resolving: list[str] = field(default_factory=list)
    #: Changes with each batch, so Studio knows when to reload the files.
    stamp: float = 0.0
    task: asyncio.Task[dict[str, Any]] | None = None


async def check_combined(
    *, root: Path, patch: str, command: str, ticket: Ticket, network: str, config: ForgeConfig
) -> TicketVerificationResult:
    """Run *command* on the combined change in a sandboxed, throwaway copy of the folder."""
    from agent_forge.agent.runner import build_sandbox_config

    return await verify_patch_independently(
        repo_root=root,
        base_revision="HEAD",
        patch=patch,
        ticket=ticket,
        verify_command=command,
        sandbox_config=build_sandbox_config(config, repo_path=str(root)),
        allow_empty=True,
        thread_network=network,
    )


def passed_its_check(ticket: Ticket) -> bool:
    """Whether a check proved the thread's change and its worker reported no problem."""
    reason = str(ticket.metadata.get("verification_reason") or "")
    return reason == "verified" and not ticket.metadata.get(REPORTED_PROBLEMS_KEY)


def _count(number: int) -> str:
    return f"{number} thread" if number == 1 else f"{number} threads"


class ThreadBatchMixin(ThreadLandingMixin):
    """Apply several finished threads together, with one check and one undo."""

    _batches: dict[str, BatchState]
    _combined_check: CombinedCheck

    if TYPE_CHECKING:

        def network(self, root: Path) -> str: ...

        def settings(self, root: Path) -> dict[str, Any]: ...

    # -- what Studio shows -----------------------------------------------

    def batch_view(self, root: Path) -> dict[str, Any] | None:
        """The last batch of *root*, or ``None`` when there is nothing to say about it."""
        batch = self._batches.get(str(root))
        undo = self._undo_record(root)
        if batch is None:
            if undo is None:
                return None
            batch = BatchState(applied=list(undo["tickets"]), stamp=float(undo.get("at") or 0))
            batch.detail = self._applied_text(len(batch.applied))
        return {
            "state": batch.state,
            "detail": batch.detail,
            "output": batch.output,
            "check_failed": batch.check_failed,
            "thread_ids": batch.thread_ids,
            "applied": batch.applied,
            "resolving": batch.resolving,
            "stamp": batch.stamp,
            "can_undo": undo is not None and batch.state != "working",
        }

    @staticmethod
    def _applied_text(count: int) -> str:
        return f"Applied {_count(count)} to your files, not committed."

    # -- applying ----------------------------------------------------------

    @acts_on_threads
    async def start_batch(
        self, root: Path, ticket_ids: list[str], *, skip_check: bool = False
    ) -> None:
        """Apply threads in the background; a quick batch is done when this returns.

        The check can take minutes, so Studio follows :meth:`batch_view` meanwhile.

        Raises:
            ThreadError: Another batch is running, or the threads cannot be applied.
        """
        current = self._batches.get(str(root))
        if current is not None and current.task is not None and not current.task.done():
            raise ThreadError("Studio is already applying threads. Wait for it to finish.")
        batch = self._batches[str(root)] = BatchState(
            state="working", detail="Combining the threads", thread_ids=list(ticket_ids)
        )
        task = spawn_holding(root, self._apply_into(root, ticket_ids, batch, skip_check=skip_check))
        batch.task = task
        # A background failure is shown in the batch state; do not also log it as unhandled.
        task.add_done_callback(lambda done: done.cancelled() or done.exception())
        done, _pending = await asyncio.wait({task}, timeout=_QUICK_SECONDS)
        if done:
            task.result()

    @acts_on_threads
    async def apply_threads(
        self, root: Path, ticket_ids: list[str], *, automatic: bool = False
    ) -> dict[str, Any]:
        """Apply finished threads to the user's files together, as uncommitted edits.

        The threads are combined with the user's files in a private copy, oldest
        first. The folder's check command runs once on the result. Only then are
        the files written, all at once. A thread whose lines clash is left out,
        and resolves the clash in its own worktree.

        Returns:
            The batch, as :meth:`batch_view` gives it.

        Raises:
            ThreadError: A thread is not ready, or the change could not be written.
        """
        batch = BatchState(
            state="working", detail="Combining the threads", thread_ids=list(ticket_ids)
        )
        return await self._apply_into(root, ticket_ids, batch, automatic=automatic)

    async def _apply_into(
        self,
        root: Path,
        ticket_ids: list[str],
        batch: BatchState,
        *,
        skip_check: bool = False,
        automatic: bool = False,
    ) -> dict[str, Any]:
        clashes: dict[str, list[str]] = {}
        try:
            async with self._integrate_lock:
                self._batches[str(root)] = batch
                self._changed.set()
                clashes = await self._apply_locked(root, ticket_ids, batch, skip_check=skip_check)
        except (ApplyError, FolderCopyError, ThreadError) as exc:
            self._fail(batch, str(exc))
            raise ThreadError(str(exc)) from exc
        except Exception as exc:
            _logger.warning("Applying threads failed: %s", exc)
            self._fail(batch, f"The threads could not be applied: {exc}")
            raise
        if batch.state != "failed":
            await self._resolve_clashes(root, clashes, batch, automatic=automatic)
            batch.state = "done"
            batch.detail = self._done_text(batch, clashes)
        batch.stamp = time.time()
        self._changed.set()
        return self.batch_view(root) or {}

    def _fail(self, batch: BatchState, detail: str) -> None:
        batch.state, batch.detail, batch.stamp = "failed", detail, time.time()
        self._changed.set()

    def _done_text(self, batch: BatchState, clashes: dict[str, list[str]]) -> str:
        parts = [self._applied_text(len(batch.applied))] if batch.applied else []
        if batch.resolving:
            verb = "resolves" if len(batch.resolving) == 1 else "resolve"
            parts.append(
                f"{_count(len(batch.resolving))} clashed and now {verb} it in a separate copy."
            )
        stuck = len(clashes) - len(batch.resolving)
        if stuck:
            verbs = ("clashes", "needs") if stuck == 1 else ("clash", "need")
            parts.append(f"{_count(stuck)} {verbs[0]} with your files and {verbs[1]} you.")
        return " ".join(parts)

    def _landable(self, ledger: TicketLedger, ticket_ids: list[str]) -> list[Ticket]:
        """The threads to apply, oldest first.

        Raises:
            ThreadError: None was named, or one has no finished change to apply.
        """
        tickets = [self._get(ledger, tid) for tid in dict.fromkeys(ticket_ids)]
        if not tickets:
            raise ThreadError("Choose at least one finished thread to apply.")
        for ticket in tickets:
            if ticket.state not in _LANDABLE or ticket.kind in ANSWER_KINDS or not ticket.branch:
                raise ThreadError(f"“{ticket.title}” has no finished change to apply.")
            if ticket.metadata.get("swarm_id"):
                raise ThreadError(f"“{ticket.title}” belongs to a swarm. Choose it there.")
        return sorted(tickets, key=lambda t: t.created_at)

    async def _apply_locked(
        self, root: Path, ticket_ids: list[str], batch: BatchState, *, skip_check: bool
    ) -> dict[str, list[str]]:
        """Combine, check and write; returns the clashing threads and their files."""
        ledger = await asyncio.to_thread(self._load, root)
        tickets = self._landable(ledger, ticket_ids)
        folder = user_folder(root)
        if is_private_copy(root):
            await asyncio.to_thread(refresh_copy, root)
        changes = [
            ThreadChange(t.ticket_id, *await asyncio.to_thread(self._apply_revisions, root, t))
            for t in tickets
        ]
        plan = await asyncio.to_thread(lambda: plan_batch(folder, changes, git_cwd=root))
        fitting = [t for t in tickets if t.ticket_id in plan.fits]
        if not fitting:
            return plan.clashes
        before, after = await asyncio.to_thread(record_plan, root, plan)
        if not skip_check and not await self._check_plan(root, fitting, after, batch):
            return {}
        batch.detail = "Writing your files"
        self._changed.set()
        # From here the files and the ledger must agree, so a cancelled request does not split them.
        await asyncio.shield(
            self._write_batch(root, ledger, fitting, plan, before=before, after=after)
        )
        batch.applied = [t.ticket_id for t in fitting]
        return plan.clashes

    async def _write_batch(
        self,
        root: Path,
        ledger: TicketLedger,
        tickets: list[Ticket],
        plan: BatchPlan,
        *,
        before: str,
        after: str,
    ) -> None:
        tips = {t.ticket_id: _git_out(root, "rev-parse", t.branch).stdout.strip() for t in tickets}
        await asyncio.to_thread(write_plan, user_folder(root), plan)
        self._keep_undo(root, tips, before=before, after=after)
        for ticket in tickets:
            await self._mark_applied(root, ledger, ticket, plan.fits[ticket.ticket_id], [])
            rt = self._rt(ticket.ticket_id)
            rt.integration = None
            rt.auto_resolves = 0
            rt.add("state", "Applied to your files, not committed")
        await asyncio.to_thread(close_settled_inbox_items, ledger)

    # -- the check -----------------------------------------------------------

    def _check_commands(self, root: Path, tickets: list[Ticket]) -> list[str]:
        """The folder's check command, or else the ones the threads were given."""
        command = str(self.settings(root)["effective_verify_command"] or "").strip()
        if command:
            return [command]
        own = [str(t.metadata.get(CHECK_COMMAND_KEY) or "").strip() for t in tickets]
        return list(dict.fromkeys(c for c in own if c))

    async def _check_plan(
        self, root: Path, tickets: list[Ticket], after: str, batch: BatchState
    ) -> bool:
        """Check the combined files in a clean copy. A failure is written to *batch*."""
        commands = self._check_commands(root, tickets)
        if not commands:
            return True
        combined = await asyncio.to_thread(tree_of, root, after)
        if len(tickets) == 1 and passed_its_check(tickets[0]):
            alone = await asyncio.to_thread(tree_of, root, tickets[0].branch)
            if combined and combined == alone:
                return True  # its own check ran on exactly these files
        config = self._config()
        if config is None:
            raise ThreadError("The configuration could not be read, so the check cannot run.")
        patch = await asyncio.to_thread(patch_from_head, root, after)
        for command in commands:
            batch.detail = f"Checking the combined result with {command}"
            self._changed.set()
            try:
                result = await self._combined_check(
                    root=root,
                    patch=patch,
                    command=command,
                    ticket=tickets[-1],
                    network=self.network(root),
                    config=config,
                )
            except Exception as exc:  # noqa: BLE001 — a missing sandbox is shown, never skipped
                batch.check_failed = True
                self._fail(batch, f"Nothing was applied: the check could not run. {exc}")
                return False
            if not result.passed:
                batch.output = check_output_tail(result)
                batch.check_failed = True
                together = "together " if len(tickets) > 1 else ""
                self._fail(
                    batch,
                    f"Nothing was applied: {_count(len(tickets))} {together}with your files "
                    f"did not pass {command}.",
                )
                return False
        return True

    # -- clashes -------------------------------------------------------------

    async def _resolve_clashes(
        self, root: Path, clashes: dict[str, list[str]], batch: BatchState, *, automatic: bool
    ) -> None:
        """Have each clashing thread resolve it in its own worktree, then wait to be applied."""
        for ticket_id, files in clashes.items():
            rt = self._rt(ticket_id)
            if not automatic or rt.auto_resolves < _MAX_AUTO_RESOLVES:
                try:
                    await self.resolve_thread(root, ticket_id)
                except (ThreadError, ApplyError) as exc:
                    _logger.info("Thread %s could not resolve its clash: %s", ticket_id, exc)
                else:
                    rt.auto_resolves += 1
                    batch.resolving.append(ticket_id)
                    continue
            names = _files_phrase(files)
            rt.integration = {
                "status": "conflict",
                "detail": f"Not applied: {names} changed on the same lines. Nothing of this "
                "thread was written.",
                "files": files,
            }
            rt.add("blocked", f"Not applied: lines clash in {names}")

    # -- undo ------------------------------------------------------------------

    def _batch_file(self, root: Path) -> Path:
        return resolve_ledger_dir(root, config=self._config()) / _BATCH_FILE

    def _keep_undo(self, root: Path, tips: dict[str, str], *, before: str, after: str) -> None:
        for name, sha in (("before", before), ("after", after)):
            _git_out(root, "update-ref", f"{_BATCH_REF}/{name}", sha)
        record = {
            "tickets": tips,
            "before": before,
            "after": after,
            "head": _git_out(root, "rev-parse", "HEAD").stdout.strip(),
            "at": time.time(),
        }
        path = self._batch_file(root)
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(json.dumps(record), encoding="utf-8")

    def _undo_record(self, root: Path) -> dict[str, Any] | None:
        """What Undo needs, while the last batch is still uncommitted."""
        try:
            record = json.loads(self._batch_file(root).read_text(encoding="utf-8"))
        except Exception:  # noqa: BLE001 — no batch, or an unreadable one: nothing to undo
            return None
        if not isinstance(record, dict) or not isinstance(record.get("tickets"), dict):
            return None
        if not is_private_copy(root):
            # A commit since then most likely holds the batch: git is the way back from there.
            head = _git_out(root, "rev-parse", "HEAD").stdout.strip()
            if head != record.get("head"):
                return None
        return record

    @acts_on_threads
    async def undo_batch(self, root: Path) -> None:
        """Take the last batch out of the user's files; its threads wait to be applied again.

        Edits the user made since stay. When they touch the same lines, nothing
        is undone.

        Raises:
            ThreadError: There is nothing to undo, or later edits are in the way.
        """
        async with self._integrate_lock:
            record = await asyncio.to_thread(self._undo_record, root)
            if record is None:
                raise ThreadError(
                    "There is nothing to undo. Applied work may be committed already."
                )
            try:
                result = await asyncio.to_thread(
                    lambda: apply_change(
                        user_folder(root), record["after"], record["before"], git_cwd=root
                    )
                )
            except ApplyError as exc:
                raise ThreadError(str(exc)) from exc
            if result.conflicts:
                raise ThreadError(
                    f"Not undone: you edited {_files_phrase(result.conflicts)} on the same "
                    "lines since. Your files stay as they are."
                )
            with contextlib.suppress(OSError):
                self._batch_file(root).unlink()
            restored = await asyncio.to_thread(self._reopen, root, record["tickets"])
            self._batches[str(root)] = BatchState(
                detail=f"Undone: {_count(restored)} wait to be applied again."
                if restored != 1
                else "Undone: 1 thread waits to be applied again.",
                stamp=time.time(),
            )
        self._changed.set()

    def _reopen(self, root: Path, tips: dict[str, str]) -> int:
        """Give undone threads their branch back. One that ran again since is left alone."""
        ledger = self._load(root)
        restored = 0
        for ticket_id, tip in tips.items():
            with contextlib.suppress(KeyError):
                ticket = ledger.get_ticket(ticket_id)
                kept = _git_out(
                    root, "rev-parse", f"refs/agent-forge/tickets/{ticket_id}/tip"
                ).stdout.strip()
                if (
                    ticket.state != TicketState.INTEGRATED
                    or ticket.metadata.get("integration_status") != "applied"
                    or kept != tip
                ):
                    continue
                exists = _git_out(
                    root, "rev-parse", "--verify", "-q", f"refs/heads/{ticket.branch}"
                )
                if exists.returncode != 0:
                    _git_out(root, "branch", "--", ticket.branch, tip)
                ledger.transition_ticket(
                    ticket_id,
                    TicketState.READY_FOR_REVIEW,
                    metadata_update={"integration_status": "", "applied_files": []},
                )
                self._rt(ticket_id).add("state", "Taken out of your files again")
                restored += 1
        return restored


__all__ = ["BatchState", "ThreadBatchMixin", "check_combined", "passed_its_check"]
