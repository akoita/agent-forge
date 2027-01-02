"""Work that lands must not break work that landed before it (#1042).

A ticket's own check covers its own change. Tickets that build one product also
carry the checks of the work that is finished already, under
:data:`EARLIER_CHECKS_KEY`. They run twice at most:

- after the ticket's own check, on the same clean copy of the change, so the
  worker can still repair what it broke;
- just before landing, and only when other work landed in between, on the change
  merged with that work. Checks of that other work are then included.

The list is written when the ticket is made, and completed from the ledger. A
worker can change neither. A check that fails without the change as well is
reported and holds nothing back.
"""

from __future__ import annotations

import asyncio
import tempfile
from dataclasses import replace
from pathlib import Path
from typing import TYPE_CHECKING, Any

from agent_forge.agent.original_tests import FAILED, OriginalTests
from agent_forge.orchestration.super_agent import Ticket, TicketState
from agent_forge.orchestration.super_agent_kept import KeptWork, kept_patch
from agent_forge.orchestration.super_agent_work import (
    CHECK_COMMAND_KEY,
    TicketDispatchOutcome,
    TicketVerificationResult,
    _checkout_revision,
    _git_sync,
    verify_patch_independently,
)

if TYPE_CHECKING:
    from collections.abc import Mapping

    from agent_forge.orchestration.super_agent import TicketLedger

EARLIER_CHECKS_KEY = "earlier_checks"
"""Ticket metadata: ``group``, this ticket's ``name`` in it, and ``checks``, the command
of each piece of work in the group that was finished when the ticket was made."""

BROKE_EARLIER_REASON = "broke_earlier_work"
"""``TicketVerificationResult.reason`` when the change breaks work that was finished."""

_NOT_RUN = "verification_error"
"""The reason of a check that did not run, which says nothing about the code."""


def earlier_checks(group: str, name: str, checks: Mapping[str, str]) -> dict[str, Any]:
    """Return the metadata that makes a ticket respect *checks*, by name of the work."""
    others = {other: command for other, command in checks.items() if other != name}
    return {EARLIER_CHECKS_KEY: {"group": group, "name": name, "checks": others}}


def _noted(ticket: Ticket) -> dict[str, Any] | None:
    noted = ticket.metadata.get(EARLIER_CHECKS_KEY)
    return noted if isinstance(noted, dict) else None


def _landed_since(ledger: TicketLedger, ticket: Ticket, noted: dict[str, Any]) -> dict[str, str]:
    """Return the checks of the group's work that landed after *ticket* was made."""
    found = {}
    for other in ledger.list_tickets():
        theirs = _noted(other)
        command = str(other.metadata.get(CHECK_COMMAND_KEY) or "").strip()
        if (
            theirs is not None
            and command
            and other.state == TicketState.INTEGRATED
            and theirs.get("group") == noted.get("group")
            and theirs.get("name") != noted.get("name")
            and other.updated_at >= ticket.created_at
        ):
            found[str(theirs.get("name"))] = command
    return found


async def _run(
    dispatcher: Any, base: str, patch: str, command: str, hosts: tuple[str, ...]
) -> TicketVerificationResult:
    try:
        result = await verify_patch_independently(
            repo_root=dispatcher.repo_root,
            base_revision=base,
            patch=patch,
            # A ticket of its own: the change's check mode and spec are about its own check.
            ticket=Ticket(parent_input_id="earlier", title="Earlier check", goal=command),
            verify_command=command,
            rules=dispatcher._verify_rules,
            sandbox_config=dispatcher._sandbox_config,
            thread_network=dispatcher._thread_network,
            granted_hosts=hosts,
            sandbox_factory=dispatcher._sandbox_factory,
            active_sandboxes=dispatcher._active_verification_sandboxes,
            allow_empty=True,
        )
    except Exception as exc:  # noqa: BLE001 — a check that cannot run fails closed
        return TicketVerificationResult(
            passed=False, summary=f"could not run: {exc}", reason=_NOT_RUN
        )
    compared = result.original_tests
    if result.passed and isinstance(compared, OriginalTests) and compared.status == FAILED:
        # It passes only because the change edited the tests that judge earlier work.
        summary = f"passes only with edited tests. The originals {compared.summary()}"
        return replace(result, passed=False, summary=summary, stdout=compared.output)
    return result


async def check_earlier_work(
    dispatcher: Any,
    ticket: Ticket,
    base: str,
    patch: str,
    own: TicketVerificationResult,
    *,
    hosts: tuple[str, ...] = (),
    merged: bool = False,
) -> TicketVerificationResult:
    """Return *own*, or a failed result that names the finished work the change breaks.

    Args:
        dispatcher: Supplies the ledger, the repository and the sandbox settings.
        ticket: The ticket whose change is checked.
        base: The revision the change applies to.
        patch: The change.
        own: What the ticket's own check said.
        hosts: Hosts the user allowed for the run that made the change.
        merged: The change is on top of the target as it is now, so the checks of
            work that landed since the ticket was made count too.
    """
    noted = _noted(ticket)
    if noted is None or not own.passed:
        return own
    checks = {str(k): str(v) for k, v in (noted.get("checks") or {}).items()}
    if merged:
        checks |= _landed_since(dispatcher.ledger, ticket, noted)
    broken: dict[str, TicketVerificationResult] = {}
    failed_before = []
    for name, command in checks.items():
        result = await _run(dispatcher, base, patch, command, hosts)
        if result.passed:
            continue
        if result.reason == _NOT_RUN or (await _run(dispatcher, base, "", command, hosts)).passed:
            broken[name] = result
        else:
            failed_before.append(name)
    if broken:
        first = next(iter(broken.values()))
        said = "; ".join(f"{name} (`{checks[name]}`): {r.summary}" for name, r in broken.items())
        return replace(
            first,
            summary=f"Breaks finished work. {said}",
            stdout="\n".join(r.stdout for r in broken.values() if r.stdout),
            stderr="\n".join(r.stderr for r in broken.values() if r.stderr),
            reason=BROKE_EARLIER_REASON,
        )
    notes = [own.summary.rstrip(".")]
    kept = [name for name in checks if name not in failed_before]
    if kept:
        notes.append(f"Earlier checks still pass: {', '.join(kept)}")
    if failed_before:
        notes.append(f"Fails without this change too: {', '.join(failed_before)}")
    return replace(own, summary=". ".join(notes)) if len(notes) > 1 else own


async def _merge_on(repo: Path, target: str, branch: str) -> str | None:
    """Commit *branch* merged on top of *target*, without moving any branch.

    Returns:
        The new commit, or ``None`` when the merge conflicts.

    Raises:
        RuntimeError: Git could not merge for another reason.
    """
    with tempfile.TemporaryDirectory(prefix="af-super-merge-") as tmp:
        copy = Path(tmp) / "checkout"
        failure = await _checkout_revision(repo, target, copy)
        if failure is not None:
            raise RuntimeError(failure.summary)
        tip = (await asyncio.to_thread(_git_sync, repo, "rev-parse", branch)).stdout.decode()
        identity = ("-c", "user.name=Agent Forge", "-c", "user.email=agent-forge@localhost")
        merged = await asyncio.to_thread(
            _git_sync, copy, *identity, "merge", "--squash", "--no-commit", tip.strip()
        )
        if merged.returncode != 0:
            unmerged = await asyncio.to_thread(_git_sync, copy, "ls-files", "--unmerged")
            if unmerged.stdout.strip():
                return None
            raise RuntimeError(merged.stderr.decode(errors="replace").strip())
        for where, command in (
            (copy, (*identity, "commit", "--allow-empty", "-m", f"{branch} on newer work")),
            (repo, ("fetch", "--no-tags", "--no-write-fetch-head", str(copy), "HEAD")),
        ):
            done = await asyncio.to_thread(_git_sync, where, *command)
            if done.returncode != 0:
                raise RuntimeError(done.stderr.decode(errors="replace").strip())
        head = await asyncio.to_thread(_git_sync, copy, "rev-parse", "HEAD")
        return head.stdout.decode().strip()


async def _check_merged(
    dispatcher: Any, ticket: Ticket, target: str, patch: str
) -> TicketVerificationResult:
    """Run the ticket's own check and every earlier one on the change merged into *target*."""
    command = str(ticket.metadata.get(CHECK_COMMAND_KEY) or "").strip()
    own = TicketVerificationResult(passed=True, summary=ticket.verification_summary)
    if command:
        own = await _run(dispatcher, target, patch, command, ())
        if not own.passed:
            return replace(own, summary=f"Fails once merged with newer work. {own.summary}")
    return await check_earlier_work(dispatcher, ticket, target, patch, own, merged=True)


async def hold_for_earlier_work(
    dispatcher: Any, ticket: Ticket, run_id: str
) -> TicketDispatchOutcome | None:
    """Keep *ticket* from landing when it breaks work that landed after its check ran.

    Returns:
        The outcome of a held ticket, whose change stays on its branch for another
        try. ``None`` when it may land: nothing else landed, everything passes, or
        the merge conflicts, which landing handles itself.
    """
    if _noted(ticket) is None or not ticket.branch:
        return None
    repo = dispatcher.repo_root
    target = await dispatcher.worktree_manager.revision(dispatcher._target_branch or "HEAD")
    based = await asyncio.to_thread(_git_sync, repo, "merge-base", target, ticket.branch)
    base = based.stdout.decode().strip()
    if based.returncode != 0 or base == target:
        return None
    try:
        merged = await _merge_on(repo, target, ticket.branch)
    except (RuntimeError, OSError) as exc:
        tip = await asyncio.to_thread(_git_sync, repo, "rev-parse", ticket.branch)
        kept = KeptWork(commit=tip.stdout.decode().strip(), base=base, branch=ticket.branch)
        result = TicketVerificationResult(
            passed=False, summary=f"The merge could not be checked: {exc}", reason=_NOT_RUN
        )
    else:
        if merged is None:
            return None
        # Another try starts from the newer work, with this change on top of it.
        kept = KeptWork(commit=merged, base=target, branch=ticket.branch)
        patch = await asyncio.to_thread(kept_patch, repo, kept)
        result = await _check_merged(dispatcher, ticket, target, patch)
        if result.passed:
            return None
    if run_id:
        await dispatcher.worktree_manager.remove(run_id, delete_branch=False)
    await asyncio.to_thread(_git_sync, repo, "branch", "-f", ticket.branch, kept.commit)
    dispatcher.ledger.update_ticket_metadata(ticket.ticket_id, kept.to_metadata())
    blocked = await dispatcher._ask_about_failed_check(
        ticket, result, f"Not merged. {result.summary}", kept
    )
    return TicketDispatchOutcome(ticket=blocked, verification=result)


__all__ = [
    "BROKE_EARLIER_REASON",
    "EARLIER_CHECKS_KEY",
    "check_earlier_work",
    "earlier_checks",
    "hold_for_earlier_work",
]
