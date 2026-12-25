"""A change with new files named like its check command never lands unseen."""

from __future__ import annotations

import asyncio
from dataclasses import asdict
from typing import TYPE_CHECKING, Any

import pytest

from agent_forge.agent.command_names import NAMED_LIKE_COMMAND_KEY, NamedLikeCommand
from agent_forge.orchestration import (
    SuperAgentRouter,
    TicketDraft,
    TicketLedger,
    TicketState,
)
from agent_forge.orchestration.super_agent_dispatcher import (
    SuperAgentDispatcher,
    TicketExecutionContext,
    TicketVerificationResult,
    WorkerExecutionResult,
)
from agent_forge.orchestration.super_agent_store import load_super_ledger
from agent_forge.super_agent.super_threads import ThreadError, ThreadService
from agent_forge.super_agent.supervisor import _Actions
from tests.unit.test_super_agent_dispatcher import _git, _init_repo
from tests.unit.test_super_thread_batch import _Check, _start, _text, _until, _Workers
from tests.unit.test_super_thread_batch import repo as repo

if TYPE_CHECKING:
    from pathlib import Path

    from agent_forge.orchestration.super_agent import Ticket
    from agent_forge.super_agent.super_dispatch import DispatchRequest, DispatchResult

LISTED = NamedLikeCommand(["tools/make.py"])


class _ListingWorkers(_Workers):
    """Workers whose finished change has a file named like the check command."""

    async def __call__(self, request: DispatchRequest) -> DispatchResult:
        result = await super().__call__(request)
        ledger, _ = load_super_ledger(request.root)
        for tid in result["ready_for_review"]:
            ledger.update_ticket_metadata(tid, {NAMED_LIKE_COMMAND_KEY: asdict(LISTED)})
        return result


@pytest.mark.parametrize("policy", ["merge", "apply"])
async def test_a_studio_thread_with_a_listed_file_waits_for_the_user(
    repo: Path, policy: str
) -> None:
    workers = _ListingWorkers({"a.txt": _text(l1="one")})
    service = ThreadService(dispatch_fn=workers, combined_check=_Check())
    service.update_settings(repo, verify_command="make test", on_ready=policy)

    (tid,) = await _start(service, repo, "One")
    await _until(
        lambda: any(
            step["text"] == "Waits for you: it adds files named like a word of its check command"
            for step in service.detail(repo, tid)["activity"]
        )
    )

    assert service.list_threads(repo)[0]["status"] == "ready"
    assert (repo / "a.txt").read_text() == _text()
    # The Super-Agent cannot land it with any of its tools; it may open a pull request.
    actions = _Actions(service, repo, None, None)
    for act, args in (
        (actions.integrate, {"thread_id": tid}),
        (actions.apply, {"thread_id": tid}),
        (actions.apply_many, {"thread_ids": [tid]}),
    ):
        with pytest.raises(ThreadError, match=r"You cannot land this.*`tools/make\.py`"):
            await act(args)
    assert (repo / "a.txt").read_text() == _text()
    # The user can still land it.
    await service.apply_thread(repo, tid)
    assert (repo / "a.txt").read_text() == _text(l1="one")


def test_a_record_that_names_the_same_files_does_not_ask_again() -> None:
    more = NamedLikeCommand(["tools/make.py", "make.cfg"])

    assert LISTED.adds_to(None)
    assert not LISTED.adds_to(asdict(LISTED))
    assert not LISTED.adds_to(asdict(more))
    assert more.adds_to(asdict(LISTED))
    assert NamedLikeCommand(unread=["check.sh"], hidden=True).adds_to({})
    assert not NamedLikeCommand(unread=["check.sh"]).adds_to({})


async def _conflict_then_redo(
    tmp_path: Path, **settings: Any
) -> tuple[Path, TicketLedger, str, str]:
    """Two tickets edit the same line; the second is redone and then lists a new file."""
    root = _init_repo(tmp_path / "repo")
    ledger = TicketLedger(tmp_path / "ledger")

    async def _planner(*_args: Any) -> list[TicketDraft]:
        return [
            TicketDraft(title="First", goal="Edit line 1", scope_globs=["tag1/*"]),
            TicketDraft(title="Second", goal="Edit line 1 too", scope_globs=["tag2/*"]),
        ]

    router = SuperAgentRouter(repo_path=root, ledger=ledger, planner_fn=_planner)
    first, second = (t.ticket_id for t in (await router.route_input("Two edits")).tickets)
    barrier = asyncio.Barrier(2)

    async def _worker(ctx: TicketExecutionContext) -> WorkerExecutionResult:
        await barrier.wait()
        value = "FIRST" if ctx.ticket.ticket_id == first else "SECOND"
        (ctx.worktree_path / "shared.py").write_text(f"LINE_1 = '{value}'\nLINE_2 = 'unchanged'\n")
        return WorkerExecutionResult(success=True, summary=value)

    async def _redo(ctx: TicketExecutionContext) -> WorkerExecutionResult:
        (ctx.worktree_path / "make.py").write_text("REDONE = True\n")
        return WorkerExecutionResult(success=True, summary="redone")

    async def _verifier(
        _ticket: Ticket, checkout: Path, _patch: str, _base: str
    ) -> TicketVerificationResult:
        alike = LISTED if (checkout / "make.py").is_file() else None
        return TicketVerificationResult(
            passed=True, summary="ok", reason="verified", named_like_command=alike
        )

    dispatcher = SuperAgentDispatcher(
        repo_path=root,
        ledger=ledger,
        worker_fn=_worker,
        verifier_fn=_verifier,
        remediator_fn=_redo,
        worktree_root=tmp_path / "wts",
        max_concurrent_workers=2,
        **settings,
    )
    await dispatcher.run_until_idle()
    return root, ledger, first, second


async def test_a_change_redone_after_a_conflict_waits_when_it_lists_a_new_file(
    tmp_path: Path,
) -> None:
    root, ledger, first, second = await _conflict_then_redo(tmp_path)

    states = {ledger.get_ticket(first).state, ledger.get_ticket(second).state}
    assert states == {TicketState.INTEGRATED, TicketState.BLOCKED_ON_HUMAN}
    held = next(
        t
        for t in (ledger.get_ticket(first), ledger.get_ticket(second))
        if t.metadata.get("redone_branch")
    )
    assert held.state == TicketState.BLOCKED_ON_HUMAN
    assert held.metadata[NAMED_LIKE_COMMAND_KEY]["paths"] == ["tools/make.py"]
    assert not (root / "make.py").exists()
    # The redone work is kept for the person who decides.
    assert held.metadata["redone_branch"] in _git(root, "branch", "--list", "agent-forge/super/*")
    (item,) = ledger.list_inbox(unresolved_only=True)
    assert "was not merged" in item.detail and "`tools/make.py`" in item.detail


async def test_where_nobody_can_answer_the_redone_change_merges(tmp_path: Path) -> None:
    root, ledger, first, second = await _conflict_then_redo(tmp_path, hold_listed_changes=False)

    assert ledger.get_ticket(first).state == TicketState.INTEGRATED
    assert ledger.get_ticket(second).state == TicketState.INTEGRATED
    assert (root / "make.py").is_file()
