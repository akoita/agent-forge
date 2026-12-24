"""A thread whose check failed keeps its change, to check again or to continue from (#921)."""

from __future__ import annotations

import asyncio
from typing import TYPE_CHECKING, Any

import pytest

from agent_forge.orchestration.super_agent import AttentionBudget, TicketState
from agent_forge.orchestration.super_agent_dispatcher import (
    SuperAgentDispatcher,
    TicketExecutionContext,
    TicketVerificationResult,
    WorkerExecutionResult,
)
from agent_forge.orchestration.super_agent_kept import discard_kept_work, kept_work
from agent_forge.orchestration.super_agent_store import (
    load_super_ledger,
    load_ticket_diff_files,
)
from agent_forge.super_agent.super_threads import ThreadError, ThreadService

from .test_super_threads import _git, _settle, _ticket, repo  # noqa: F401

if TYPE_CHECKING:
    from pathlib import Path

    from agent_forge.super_agent.super_dispatch import DispatchRequest


class _Bench:
    """Real dispatcher and git; the worker and the check are scripted."""

    def __init__(self, *, up: bool = False, retries: int = 0) -> None:
        self.service_up = up
        self.retries = retries
        self.write = True
        self.crash = False
        self.hold: asyncio.Event | None = None
        self.checking = asyncio.Event()
        self.seen: list[TicketExecutionContext] = []
        self.found: list[bool] = []
        self.checks = 0

    async def worker(self, ctx: TicketExecutionContext) -> WorkerExecutionResult:
        self.seen.append(ctx)
        fix = ctx.worktree_path / "fix.py"
        self.found.append(fix.exists())
        if self.crash:
            return WorkerExecutionResult(success=False, error="quota is used up")
        if self.write:
            before = fix.read_text() if fix.exists() else ""
            fix.write_text(before + f"RUN = {len(self.seen)}\n")
        return WorkerExecutionResult(success=True, session_id=f"s{len(self.seen)}")

    async def verifier(
        self, _ticket: Any, checkout: Path, _patch: str, _base: str
    ) -> TicketVerificationResult:
        self.checks += 1
        self.checking.set()
        if self.hold is not None:
            await self.hold.wait()
        ok = self.service_up and (checkout / "fix.py").exists()
        return TicketVerificationResult(
            passed=ok,
            summary="passed" if ok else "exit 1",
            stdout="" if ok else "connection refused",
            reason="verified" if ok else "check_failed",
        )

    async def dispatch(self, request: DispatchRequest) -> dict[str, list[str]]:
        ledger, _ = load_super_ledger(request.root)
        dispatcher = SuperAgentDispatcher(
            repo_path=request.root,
            ledger=ledger,
            worker_fn=self.worker,
            verifier_fn=self.verifier,
            max_verification_retries=self.retries,
            auto_integrate=False,
        )
        await dispatcher.run_until_idle(parent_input_id=request.parent_input_id)
        return {}


def _thread_branches(root: Path) -> list[str]:
    listed = _git(root, "branch", "--format=%(refname:short)", "--list", "agent-forge/super/*")
    return listed.split()


async def _failed(root: Path, bench: _Bench) -> tuple[ThreadService, dict[str, Any]]:
    service = ThreadService(dispatch_fn=bench.dispatch)
    item = await service.start_thread(root, title="Fix it", instructions="Fix the bug.")
    return service, await _settle(service, root, item["id"])


async def test_a_failed_check_keeps_the_change_but_never_lands_it(repo: Path) -> None:  # noqa: F811
    service, item = await _failed(repo, _Bench())
    assert (item["status"], item["can_recheck"], item["checked"]) == ("needs_you", True, False)
    ticket = _ticket(repo, item["id"])
    assert _thread_branches(repo) == [ticket.branch]
    assert "RUN = 1" in load_ticket_diff_files(repo, ticket)["patch"]
    for land in (service.integrate_thread, service.apply_thread, service.open_thread_pr):
        with pytest.raises(ThreadError):
            await land(repo, item["id"])
    assert not (repo / "fix.py").exists()


@pytest.mark.parametrize("policy", ["merge", "apply"])
async def test_automatic_landing_waits_for_a_check_that_passes(repo: Path, policy: str) -> None:  # noqa: F811
    bench = _Bench()
    service = ThreadService(dispatch_fn=bench.dispatch)
    service.set_on_ready(repo, policy)
    item = await service.start_thread(repo, title="Fix it", instructions="Fix the bug.")
    item = await _settle(service, repo, item["id"])
    assert item["status"] == "needs_you"
    assert not (repo / "fix.py").exists()

    bench.service_up = True
    await service.recheck_thread(repo, item["id"])
    for _ in range(100):  # landing follows the check
        if service.detail(repo, item["id"])["status"] == "merged":
            break
        await asyncio.sleep(0.05)
    assert service.detail(repo, item["id"])["status"] == "merged"
    assert (repo / "fix.py").read_text() == "RUN = 1\n"


async def test_the_check_alone_runs_again_on_the_same_commit(repo: Path) -> None:  # noqa: F811
    (repo / "mine.txt").write_text("uncommitted\n")
    bench = _Bench()
    service, item = await _failed(repo, bench)
    commit = _git(repo, "rev-parse", item["branch"]).strip()

    await service.recheck_thread(repo, item["id"])
    again = await _settle(service, repo, item["id"])
    assert (again["status"], again["can_recheck"]) == ("needs_you", True)
    assert "failed again" in again["detail"]

    bench.service_up = True
    await service.recheck_thread(repo, item["id"])
    done = await _settle(service, repo, item["id"])

    assert (done["status"], done["checked"], done["can_recheck"]) == ("ready", True, False)
    assert len(bench.seen) == 1  # no worker, so no model
    assert bench.checks == 3
    assert done["attempts"] == 1
    assert _git(repo, "rev-parse", done["branch"]).strip() == commit
    assert not service.detail(repo, item["id"])["check_output"]
    waiting = load_super_ledger(repo)[0].list_inbox(unresolved_only=True)
    assert "approval" not in {entry.kind for entry in waiting}
    await service.integrate_thread(repo, item["id"])
    assert (repo / "fix.py").read_text() == "RUN = 1\n"
    assert (repo / "mine.txt").read_text() == "uncommitted\n"


async def test_a_message_continues_from_the_kept_change(repo: Path) -> None:  # noqa: F811
    (repo / "mine.txt").write_text("uncommitted\n")
    bench = _Bench()
    service, item = await _failed(repo, bench)
    bench.service_up, bench.write = True, False

    # What the user asked in #921: the worker changes nothing, and the check passes.
    await service.message_thread(repo, item["id"], "Rerun the check only.", by_user=False)
    done = await _settle(service, repo, item["id"])

    assert done["status"] == "ready"
    assert bench.found == [False, True]
    told = bench.seen[1].prior_verification_feedback
    assert "already in this working tree" in told
    assert "connection refused" in told
    assert _thread_branches(repo) == [done["branch"]]
    patch = load_ticket_diff_files(repo, _ticket(repo, item["id"]))["patch"]
    assert "fix.py" in patch
    assert "mine.txt" not in patch


async def test_a_retry_adds_to_the_change_and_leaves_one_branch(repo: Path) -> None:  # noqa: F811
    bench = _Bench(retries=1)
    service, item = await _failed(repo, bench)
    assert bench.found == [False, True]
    assert _thread_branches(repo) == [item["branch"]]
    bench.service_up = True
    await service.approve_thread(repo, item["id"])
    done = await _settle(service, repo, item["id"])
    assert done["status"] == "ready"
    await service.integrate_thread(repo, item["id"])
    assert (repo / "fix.py").read_text() == "RUN = 1\nRUN = 2\nRUN = 3\n"
    assert _thread_branches(repo) == []


async def test_stopping_the_thread_removes_its_branch(repo: Path) -> None:  # noqa: F811
    service, item = await _failed(repo, _Bench())
    stopped = await service.cancel_thread(repo, item["id"])
    assert (stopped["status"], stopped["has_diff"]) == ("cancelled", False)
    assert _thread_branches(repo) == []
    assert kept_work(_ticket(repo, item["id"])) is None


async def test_rejecting_it_removes_its_branch(repo: Path) -> None:  # noqa: F811
    service, item = await _failed(repo, _Bench())
    (question,) = load_super_ledger(repo)[0].list_inbox(unresolved_only=True)
    await service.resolve_inbox(repo, question.item_id, "reject")
    assert _ticket(repo, item["id"]).state == TicketState.CANCELLED
    assert _thread_branches(repo) == []


async def test_stopping_only_the_check_keeps_the_change(repo: Path) -> None:  # noqa: F811
    bench = _Bench()
    service, item = await _failed(repo, bench)
    bench.hold = asyncio.Event()
    bench.checking.clear()
    await service.recheck_thread(repo, item["id"])
    await asyncio.wait_for(bench.checking.wait(), 20)
    stopped = await service.cancel_thread(repo, item["id"])
    assert (stopped["status"], stopped["can_recheck"]) == ("needs_you", True)
    assert _thread_branches(repo) == [item["branch"]]


async def test_a_worker_that_fails_later_loses_nothing(repo: Path) -> None:  # noqa: F811
    bench = _Bench()
    service, item = await _failed(repo, bench)
    bench.crash = True
    await service.approve_thread(repo, item["id"])
    failed = await _settle(service, repo, item["id"])
    assert failed["status"] == "failed"
    assert _thread_branches(repo) == [item["branch"]]

    bench.crash, bench.service_up, bench.write = False, True, False
    again = await service.retry_thread(repo, item["id"])
    done = await _settle(service, repo, again["id"])
    assert done["status"] == "ready"
    assert "fix.py" in load_ticket_diff_files(repo, _ticket(repo, again["id"]))["patch"]


async def test_only_a_failed_check_can_run_again(repo: Path) -> None:  # noqa: F811
    bench = _Bench(up=True)
    service, item = await _failed(repo, bench)
    assert item["status"] == "ready"
    with pytest.raises(ThreadError, match="check failed"):
        await service.recheck_thread(repo, item["id"])


async def test_a_change_that_is_gone_says_so(repo: Path) -> None:  # noqa: F811
    service, item = await _failed(repo, _Bench())
    ledger, _ = load_super_ledger(repo)
    noted = ledger.get_ticket(item["id"]).metadata["kept_work"]
    ledger.update_ticket_metadata(item["id"], {"kept_work": {**noted, "commit": "0" * 40}})
    with pytest.raises(ThreadError, match="no longer in the repository"):
        await service.recheck_thread(repo, item["id"])


async def test_a_branch_the_user_builds_on_is_not_deleted(repo: Path) -> None:  # noqa: F811
    _service, item = await _failed(repo, _Bench())
    _git(repo, "branch", "-f", item["branch"], "main")  # it moved
    ledger, _ = load_super_ledger(repo)
    (question,) = ledger.list_inbox(unresolved_only=True)
    (ticket,) = AttentionBudget().resolve_item(ledger, question.item_id, "reject")
    discard_kept_work(repo, ledger, ticket)
    assert _thread_branches(repo) == [item["branch"]]
