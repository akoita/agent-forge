"""Hold every ticket of a Super-Agent input to one approved change spec (#837).

The input keeps the approved spec, files included, so a run resumed later uses
the same bytes. Each ticket records the spec's title and digest and the checks
it must make pass. A ticket does one part of the spec, so the other checks only
guard it: it must not break one that passed before.
"""

from __future__ import annotations

import asyncio
from dataclasses import dataclass, field, replace
from typing import TYPE_CHECKING, Any

from agent_forge.agent.frozen_spec import (
    CheckRun,
    FrozenSpec,
    SpecError,
    SpecOutcome,
    describe_spec,
    edited_files,
    load_frozen_spec,
    new_outcome,
    run_spec_checks,
    target_in,
    write_frozen_files,
)
from agent_forge.orchestration.super_agent import _ANSWER_KINDS

if TYPE_CHECKING:
    from collections.abc import Awaitable, Callable, Sequence
    from pathlib import Path
    from subprocess import CompletedProcess

    from agent_forge.orchestration.super_agent import Ticket, TicketDraft, TicketLedger
    from agent_forge.orchestration.super_agent_work import (
        TicketExecutionContext,
        TicketVerificationResult,
        TicketWorkerFn,
        WorkerExecutionResult,
    )
    from agent_forge.sandbox.base import ExecResult

    GitRunner = Callable[..., CompletedProcess[bytes]]

SPEC_KEY = "spec"
"""Input metadata: the approved spec's record. Ticket metadata: which spec and checks it used.

A ticket's value holds ``title``, ``digest`` and ``checks`` (the ids it must make
pass), then ``results``, ``pending`` and ``edited`` once it was checked."""


@dataclass(frozen=True)
class TicketSpec:
    """An approved spec and the part of it one ticket must meet."""

    spec: FrozenSpec
    required: frozenset[str]
    """Ids of the checks this ticket must make pass."""

    def describe(self) -> str:
        """Task text for the ticket's worker."""
        text = describe_spec(self.spec)
        commands = [check.id for check in self.spec.commands]
        others = [item for item in commands if item not in self.required]
        if not others:
            return text
        own = ", ".join(item for item in commands if item in self.required)
        text += "\n\nThis ticket does one part of that spec. "
        text += f"Your change must make these checks pass: {own}. " if own else ""
        return text + (
            f"Other tickets make these pass: {', '.join(others)}. Do not do their work, "
            "and do not break a check that passes now."
        )


@dataclass
class SpecVerdict:
    """What the spec's checks say about one ticket's change."""

    outcome: SpecOutcome
    failed: list[CheckRun] = field(default_factory=list)
    """Checks the change must meet and does not, or that it broke."""


def input_spec(metadata: dict[str, Any]) -> FrozenSpec | None:
    """Return the approved spec a project input carries, or ``None``."""
    return FrozenSpec.from_record(metadata.get(SPEC_KEY))


def planned_checks(draft: TicketDraft) -> list[str]:
    """Ids of the checks the planner gave *draft*."""
    own = draft.metadata.get(SPEC_KEY)
    return [str(item) for item in own.get("checks") or []] if isinstance(own, dict) else []


def assign_spec(
    drafts: Sequence[TicketDraft], spec: FrozenSpec, ancestors: Sequence[set[int]]
) -> list[TicketDraft]:
    """Record on each draft which spec it follows and which checks it must make pass.

    A ticket with no check of its own that starts once every other changing
    ticket has merged, such as the only one, must meet the whole spec.
    *ancestors* holds, for each draft, the drafts that merge before it.
    """
    from agent_forge.orchestration.super_agent_work import CHECK_COMMAND_KEY

    changing = {i for i, draft in enumerate(drafts) if draft.kind not in _ANSWER_KINDS}
    assigned: list[TicketDraft] = []
    for index, draft in enumerate(drafts):
        metadata = dict(draft.metadata)
        checks: list[str] = []
        if index in changing:
            checks = planned_checks(draft)
            is_last = changing - {index} <= ancestors[index]
            if not checks and is_last and not metadata.get(CHECK_COMMAND_KEY):
                checks = [check.id for check in spec.commands]
            elif checks and len(changing) > 1:
                # The folder's whole check would also judge work of the other tickets.
                metadata.setdefault(CHECK_COMMAND_KEY, "")
        metadata[SPEC_KEY] = {"title": spec.title, "digest": spec.digest, "checks": checks}
        assigned.append(draft.model_copy(update={"metadata": metadata}))
    return assigned


def assign_input_spec(drafts: Sequence[TicketDraft], spec: FrozenSpec | None) -> list[TicketDraft]:
    """Return *drafts* held to *spec*, or unchanged when the input has none."""
    from agent_forge.orchestration.super_planner import draft_ancestors

    return assign_spec(drafts, spec, draft_ancestors(drafts)) if spec else list(drafts)


def with_spec(metadata: dict[str, Any] | None, spec: FrozenSpec | None) -> dict[str, Any]:
    """Return input metadata that keeps the approved *spec*, files included."""
    return {**(metadata or {}), **({SPEC_KEY: spec.to_record()} if spec else {})}


def require_same_spec(metadata: dict[str, Any], spec: FrozenSpec | None) -> None:
    """Refuse a repeated input whose spec differs from the one it was routed with.

    Raises:
        ValueError: The digests differ. The message has both.
    """
    earlier = (metadata.get(SPEC_KEY) or {}).get("digest")
    if earlier != (spec.digest if spec else None):
        msg = (
            "This idempotency key was used with another spec.\n"
            f"Then: {earlier or 'no spec'}\nNow: {spec.digest if spec else 'no spec'}"
        )
        raise ValueError(msg)


def ticket_spec(ledger: TicketLedger, ticket: Ticket) -> TicketSpec | None:
    """Return the spec *ticket* must follow, or ``None`` when its input has none.

    Raises:
        SpecError: The ticket names a spec that its input no longer holds.
    """
    own = ticket.metadata.get(SPEC_KEY)
    if not isinstance(own, dict):
        return None
    try:
        spec = input_spec(ledger.get_input(ticket.parent_input_id).metadata)
    except KeyError:
        spec = None
    if spec is None or spec.digest != own.get("digest"):
        msg = (
            f"The approved spec of {ticket.ticket_id} is not in the ledger.\n"
            f"Approved: {own.get('digest')}\nFound: {spec.digest if spec else 'none'}"
        )
        raise SpecError(msg)
    return TicketSpec(spec, frozenset(own.get("checks") or []))


def whole_spec(ledger: TicketLedger, input_id: str) -> TicketSpec | None:
    """Return the input's spec with every check required, for the merged result."""
    spec = input_spec(ledger.get_input(input_id).metadata)
    return TicketSpec(spec, frozenset(c.id for c in spec.commands)) if spec else None


def settle_worktree(
    spec: FrozenSpec, worktree: Path, base_revision: str, git: GitRunner
) -> list[str]:
    """Take the frozen files out of a worker's change, and return the ones it edited.

    Each goes back to what *base_revision* has, so the ticket's branch never
    carries a changed check.
    """
    edited = edited_files(spec, worktree)
    write_frozen_files(spec, worktree)
    for path in spec.files:
        if git(worktree, "cat-file", "-e", f"{base_revision}:{path}").returncode != 0:
            target_in(worktree, path).unlink()
            continue
        restored = git(worktree, "--literal-pathspecs", "checkout", base_revision, "--", path)
        if restored.returncode != 0:
            msg = f"The frozen file {path} could not be restored in the ticket's worktree."
            raise SpecError(msg)
    return edited


def record_spec_result(
    ledger: TicketLedger, ticket_id: str, result: TicketVerificationResult
) -> None:
    """Keep on the ticket how its change did against the spec."""
    if result.spec is not None:
        _record(
            ledger,
            ticket_id,
            results=result.spec.checks,
            pending=result.spec.pending,
            by_hand=result.spec.by_hand,
        )


def _record(ledger: TicketLedger, ticket_id: str, **fields: Any) -> None:
    own = ledger.get_ticket(ticket_id).metadata[SPEC_KEY]
    ledger.update_ticket_metadata(ticket_id, {SPEC_KEY: {**own, **fields}})


_CHANGING_KINDS = frozenset({"implement", "fix", "test"})


def read_thread_spec(root: Path, spec_file: str, digest: str, kind: str) -> FrozenSpec | None:
    """Read the approved spec a new thread of *kind* in *root* is held to.

    ``None`` when *spec_file* is empty. *digest* is the one the person approved,
    or empty to trust the one in the file.

    Raises:
        SpecError: The file is outside *root*, is not an approved spec, differs
            from its digest, or the thread changes nothing a spec could judge.
    """
    if not spec_file.strip():
        if digest.strip():
            msg = "A spec digest was given without a spec file."
            raise SpecError(msg)
        return None
    if kind not in _CHANGING_KINDS:
        msg = f"A {kind} thread changes nothing, so no spec can judge it."
        raise SpecError(msg)
    base = root.resolve()
    path = (base / spec_file.strip()).resolve()
    if not path.is_relative_to(base):
        msg = f"The spec {spec_file.strip()} is outside the folder."
        raise SpecError(msg)
    return load_frozen_spec(path, base, expected_digest=digest.strip() or None)


def carried_spec(ledger: TicketLedger, ticket: Ticket) -> FrozenSpec | None:
    """Return the approved spec *ticket* was held to, for work that continues it."""
    try:
        held = ticket_spec(ledger, ticket)
    except SpecError:
        return None
    return held.spec if held is not None else None


def ticket_view(ticket: Ticket) -> dict[str, Any] | None:
    """Return how one ticket stands against its spec, for an interface to draw.

    ``None`` without a spec. ``checked`` is false until the spec's checks ran.
    """
    own = ticket.metadata.get(SPEC_KEY)
    if not isinstance(own, dict):
        return None
    results = own.get("results")
    ran = [item for item in results or [] if isinstance(item, dict)]
    return {
        "title": str(own.get("title") or ""),
        "digest": str(own.get("digest") or ""),
        "checked": results is not None,
        "passed": [str(item["id"]) for item in ran if item.get("exit_code") == 0],
        "failed": [str(item["id"]) for item in ran if item.get("exit_code") != 0],
        "pending": [str(item) for item in own.get("pending") or []],
        "edited": [str(item) for item in own.get("edited") or []],
        "by_hand": [
            {"id": str(item.get("id") or ""), "requirement": str(item.get("requirement") or "")}
            for item in own.get("by_hand") or []
        ],
    }


def spec_line(view: dict[str, Any]) -> str:
    """Return :func:`ticket_view` data as one line of words, for a list or a chat."""
    text = f"held to the approved spec {view['title']} ({view['digest'][:12]})"
    if view["checked"]:
        ran = len(view["passed"]) + len(view["failed"])
        text += f": {len(view['passed'])} of {ran} checks passed"
        text += f"; failed: {', '.join(view['failed'])}" if view["failed"] else ""
    if view["edited"]:
        text += f"; edits to frozen files were ignored: {', '.join(view['edited'])}"
    if view["by_hand"]:
        text += f"; to check by hand: {', '.join(item['id'] for item in view['by_hand'])}"
    return text


def spec_text(ledger: TicketLedger, ticket: Ticket) -> str:
    """Return the spec *ticket* follows in words for its worker, or an empty text."""
    spec = ticket_spec(ledger, ticket)
    return spec.describe() if spec is not None else ""


def report_spec(ledger: TicketLedger, input_id: str) -> dict[str, Any] | None:
    """Return how an input did against its spec, for a person, or ``None`` without one.

    ``tickets`` maps each checked ticket's id to the lines to read about it, and
    ``by_hand`` lists the checks no command decides.
    """
    spec = input_spec(ledger.get_input(input_id).metadata)
    if spec is None:
        return None
    tickets: dict[str, list[str]] = {}
    for ticket in ledger.list_tickets(parent_input_id=input_id):
        own = ticket.metadata.get(SPEC_KEY) or {}
        outcome = SpecOutcome.from_record({**own, "checks": own.get("results")})
        lines = outcome.summary() if outcome else []
        if "results" not in own:
            lines = lines[1:]  # No check ran, so there is no verdict to show.
        if lines:
            tickets[ticket.ticket_id] = [f"{label}: {text}" for label, text in lines]
    return {
        "title": spec.title,
        "digest": spec.digest,
        "tickets": tickets,
        "by_hand": new_outcome(spec, edited=[]).by_hand,
    }


def explain_empty_patch(ledger: TicketLedger, ticket_id: str) -> str:
    """Say why a worker's change is empty, naming the frozen files it only edited."""
    own = ledger.get_ticket(ticket_id).metadata.get(SPEC_KEY) or {}
    if not own.get("edited"):
        return "Worker produced an empty patch."
    return (
        "Worker changed only frozen files, which has no effect: "
        f"{', '.join(own['edited'])}. Change the work, not its checks."
    )


async def work_to_spec(
    ledger: TicketLedger, ctx: TicketExecutionContext, worker: TicketWorkerFn, git: GitRunner
) -> WorkerExecutionResult:
    """Run *worker* with the spec in its task and the approved check files in its worktree."""
    ticket = ctx.ticket
    spec = ticket_spec(ledger, ticket)
    if spec is None:
        return await worker(ctx)
    # The worker may read the approved checks even when they are not committed.
    write_frozen_files(spec.spec, ctx.worktree_path)
    result = await worker(replace(ctx, spec_text=spec.describe()))
    edited = await asyncio.to_thread(
        settle_worktree, spec.spec, ctx.worktree_path, ctx.base_revision, git
    )
    _record(ledger, ticket.ticket_id, edited=edited)
    return result


async def judge(
    ticket: TicketSpec,
    prepared: Path,
    base: Callable[[], Awaitable[Path]],
    run: Callable[[Path, str], Awaitable[ExecResult]],
) -> SpecVerdict:
    """Run the spec's checks on *prepared*, the clean checkout with the ticket's change.

    A check the ticket was not given may fail, as long as it also fails on
    *base*, the checkout without the change. Otherwise the ticket broke it.
    """
    runs = await run_spec_checks(ticket.spec.commands, prepared, run)
    missing = [r for r in runs if r.exit_code != 0 and r.check.id not in ticket.required]
    pending: set[str] = set()
    if missing:
        before = await run_spec_checks([r.check for r in missing], await base(), run)
        pending = {r.check.id for r in before if r.exit_code != 0}
    judged = [r for r in runs if r.check.id not in pending]
    outcome = replace(
        new_outcome(ticket.spec, edited=[]),
        checks=[r.record() for r in judged],
        pending=[r.check.id for r in runs if r.check.id in pending],
    )
    return SpecVerdict(outcome, [r for r in judged if r.exit_code != 0])


__all__ = [
    "SPEC_KEY",
    "SpecVerdict",
    "TicketSpec",
    "assign_input_spec",
    "assign_spec",
    "carried_spec",
    "explain_empty_patch",
    "input_spec",
    "judge",
    "planned_checks",
    "read_thread_spec",
    "record_spec_result",
    "report_spec",
    "require_same_spec",
    "settle_worktree",
    "spec_line",
    "spec_text",
    "ticket_spec",
    "ticket_view",
    "whole_spec",
    "with_spec",
    "work_to_spec",
]
