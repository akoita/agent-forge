"""Failure paths of the Super-Agent dispatcher: a broken worker never leaks state.

Each test asserts the ticket's end state and that the user's checkout, its
branches and its worktrees are left exactly as they were.
"""

from __future__ import annotations

import asyncio
import os
import subprocess
from typing import TYPE_CHECKING, Any

import pytest

from agent_forge.orchestration import (
    SuperAgentDispatcher,
    SuperAgentRouter,
    TicketDraft,
    TicketExecutionContext,
    TicketKind,
    TicketLedger,
    TicketState,
    TicketVerificationResult,
    WorkerExecutionResult,
)

if TYPE_CHECKING:
    from collections.abc import Awaitable, Callable
    from pathlib import Path

    from agent_forge.orchestration import DispatchBatchResult, Ticket

    WorkerFn = Callable[[TicketExecutionContext], Awaitable[WorkerExecutionResult]]


def _git(cwd: Path, *args: str) -> str:
    env = {
        "PATH": os.environ.get("PATH", os.defpath),
        "GIT_CONFIG_NOSYSTEM": "1",
        "GIT_CONFIG_GLOBAL": os.devnull,
        "GIT_TERMINAL_PROMPT": "0",
    }
    proc = subprocess.run(  # noqa: S603
        ["git", "-c", f"core.hooksPath={os.devnull}", *args],  # noqa: S607
        cwd=cwd,
        env=env,
        capture_output=True,
        text=True,
        check=True,
        timeout=15,
    )
    return proc.stdout.strip()


def _init_repo(path: Path) -> Path:
    path.mkdir(parents=True)
    _git(path, "init", "-b", "main")
    _git(path, "config", "user.name", "Test User")
    _git(path, "config", "user.email", "test@example.com")
    (path / "README.md").write_text("hello\n", encoding="utf-8")
    _git(path, "add", ".")
    _git(path, "commit", "-m", "initial")
    return path


def _assert_checkout_untouched(repo: Path, head_before: str) -> None:
    assert _git(repo, "rev-parse", "HEAD") == head_before
    assert _git(repo, "status", "--porcelain") == ""
    assert _git(repo, "branch", "--list", "agent-forge/super/*") == ""
    worktrees = [
        line
        for line in _git(repo, "worktree", "list", "--porcelain").splitlines()
        if line.startswith("worktree ")
    ]
    assert len(worktrees) == 1


async def _dispatch_one(
    tmp_path: Path, kind: TicketKind, worker: WorkerFn
) -> tuple[Path, str, Ticket, DispatchBatchResult]:
    repo = _init_repo(tmp_path / "repo")
    head_before = _git(repo, "rev-parse", "HEAD")
    ledger = TicketLedger(tmp_path / "ledger")

    async def _planner(*_args: Any) -> list[TicketDraft]:
        return [TicketDraft(title="One part", goal="Do the part", kind=kind)]

    router = SuperAgentRouter(repo_path=repo, ledger=ledger, planner_fn=_planner)
    route = await router.route_input("Do the part")
    dispatcher = SuperAgentDispatcher(
        repo_path=repo,
        ledger=ledger,
        worker_fn=worker,
        worktree_root=tmp_path / "wts",
    )
    batch = await dispatcher.run_until_idle(parent_input_id=route.project_input.input_id)
    return repo, head_before, ledger.list_tickets()[0], batch


async def _raising_worker(ctx: TicketExecutionContext) -> WorkerExecutionResult:
    # Leave a stray file behind first, as a crashing worker might.
    (ctx.worktree_path / "half-done.txt").write_text("partial\n", encoding="utf-8")
    msg = "model provider exploded"
    raise RuntimeError(msg)


class TestWorkerExceptions:
    """A worker that raises fails its ticket and cleans up after itself."""

    @pytest.mark.parametrize(
        "kind", [TicketKind.IMPLEMENT, TicketKind.INVESTIGATE, TicketKind.RESEARCH]
    )
    @pytest.mark.asyncio
    async def test_raising_worker_fails_ticket_and_leaks_nothing(
        self, tmp_path: Path, kind: TicketKind
    ) -> None:
        worktree_paths: list[Path] = []

        async def _worker(ctx: TicketExecutionContext) -> WorkerExecutionResult:
            worktree_paths.append(ctx.worktree_path)
            if kind == TicketKind.RESEARCH:
                # A read-only worker shares the user's checkout and must not write.
                msg = "model provider exploded"
                raise RuntimeError(msg)
            return await _raising_worker(ctx)

        repo, head_before, ticket, batch = await _dispatch_one(tmp_path, kind, _worker)

        assert ticket.state == TicketState.FAILED
        assert ticket.blocked_reason == "model provider exploded"
        assert batch.failed_ids == (ticket.ticket_id,)
        assert not batch.integrated_ids
        _assert_checkout_untouched(repo, head_before)
        if kind != TicketKind.RESEARCH:
            assert worktree_paths[0] != repo
            assert not worktree_paths[0].exists()


class TestUnsuccessfulWorkers:
    """A worker that reports failure ends its ticket as failed, with its error."""

    @pytest.mark.parametrize("kind", [TicketKind.RESEARCH, TicketKind.INVESTIGATE])
    @pytest.mark.asyncio
    async def test_answer_ticket_failure_keeps_the_error(
        self, tmp_path: Path, kind: TicketKind
    ) -> None:
        async def _worker(_ctx: TicketExecutionContext) -> WorkerExecutionResult:
            return WorkerExecutionResult(success=False, summary="", error="ran out of budget")

        repo, head_before, ticket, batch = await _dispatch_one(tmp_path, kind, _worker)

        assert ticket.state == TicketState.FAILED
        assert ticket.blocked_reason == "ran out of budget"
        assert batch.failed_ids == (ticket.ticket_id,)
        _assert_checkout_untouched(repo, head_before)

    @pytest.mark.asyncio
    async def test_answer_ticket_failure_without_error_gets_a_default_reason(
        self, tmp_path: Path
    ) -> None:
        async def _worker(_ctx: TicketExecutionContext) -> WorkerExecutionResult:
            return WorkerExecutionResult(success=False, summary="")

        _repo, _head, ticket, _batch = await _dispatch_one(tmp_path, TicketKind.REVIEW, _worker)

        assert ticket.state == TicketState.FAILED
        assert ticket.blocked_reason == "Read-only worker failed."

    @pytest.mark.asyncio
    async def test_failed_implement_worker_discards_its_worktree(self, tmp_path: Path) -> None:
        async def _worker(ctx: TicketExecutionContext) -> WorkerExecutionResult:
            (ctx.worktree_path / "broken.py").write_text("x = (\n", encoding="utf-8")
            return WorkerExecutionResult(success=False, summary="", error="tests failed")

        repo, head_before, ticket, batch = await _dispatch_one(
            tmp_path, TicketKind.IMPLEMENT, _worker
        )

        assert ticket.state == TicketState.FAILED
        assert batch.failed_ids == (ticket.ticket_id,)
        assert not (repo / "broken.py").exists()
        _assert_checkout_untouched(repo, head_before)


class TestInvestigations:
    """An investigation keeps its answer and throws its changes away."""

    @pytest.mark.asyncio
    async def test_investigation_answer_is_kept_and_changes_discarded(self, tmp_path: Path) -> None:
        seen: list[TicketExecutionContext] = []

        async def _worker(ctx: TicketExecutionContext) -> WorkerExecutionResult:
            seen.append(ctx)
            (ctx.worktree_path / "probe.py").write_text("print('probe')\n", encoding="utf-8")
            return WorkerExecutionResult(
                success=True, summary="The flaky test depends on wall-clock time."
            )

        repo, head_before, ticket, batch = await _dispatch_one(
            tmp_path, TicketKind.INVESTIGATE, _worker
        )

        assert ticket.state == TicketState.READY_FOR_REVIEW
        assert ticket.metadata["worker_answer"] == "The flaky test depends on wall-clock time."
        assert ticket.verification_summary == (
            "Investigation finished; its changes were discarded."
        )
        assert batch.ready_for_review_ids == (ticket.ticket_id,)
        assert not batch.integrated_ids
        assert seen[0].worktree_path != repo
        assert not seen[0].worktree_path.exists()
        assert not (repo / "probe.py").exists()
        _assert_checkout_untouched(repo, head_before)

    @pytest.mark.asyncio
    async def test_research_runs_on_the_checkout_and_keeps_a_bounded_answer(
        self, tmp_path: Path
    ) -> None:
        seen: list[TicketExecutionContext] = []

        async def _worker(ctx: TicketExecutionContext) -> WorkerExecutionResult:
            seen.append(ctx)
            return WorkerExecutionResult(success=True, summary="a" * 100_000)

        repo, head_before, ticket, _batch = await _dispatch_one(
            tmp_path, TicketKind.RESEARCH, _worker
        )

        assert ticket.state == TicketState.READY_FOR_REVIEW
        assert seen[0].worktree_path == repo
        assert seen[0].branch == ""
        assert seen[0].base_revision == head_before
        assert seen[0].approval_gate.mode == "auto"
        assert 0 < len(ticket.metadata["worker_answer"]) < 100_000
        _assert_checkout_untouched(repo, head_before)


def test_max_concurrent_workers_must_be_positive(tmp_path: Path) -> None:
    repo = _init_repo(tmp_path / "repo")

    async def _worker(_ctx: TicketExecutionContext) -> WorkerExecutionResult:
        return WorkerExecutionResult(success=True, summary="")

    with pytest.raises(ValueError, match="max_concurrent_workers"):
        SuperAgentDispatcher(
            repo_path=repo,
            ledger=TicketLedger(tmp_path / "ledger"),
            worker_fn=_worker,
            max_concurrent_workers=0,
        )


class TestConflictRemediationFailures:
    """Every failed remediation attempt is cleaned up and the conflict reaches a person."""

    @pytest.mark.asyncio
    async def test_raise_then_no_change_then_rejected_fix_escalates(self, tmp_path: Path) -> None:
        repo = _init_repo(tmp_path / "repo")
        (repo / "shared.py").write_text("LINE_1 = 'base'\n", encoding="utf-8")
        _git(repo, "add", ".")
        _git(repo, "commit", "-m", "shared")
        ledger = TicketLedger(tmp_path / "ledger")

        async def _planner(*_args: Any) -> list[TicketDraft]:
            # Disjoint scopes so both run at once, then collide on shared.py.
            return [
                TicketDraft(title="Edit one", goal="Edit shared.py", scope_globs=["one/*"]),
                TicketDraft(title="Edit two", goal="Edit shared.py", scope_globs=["two/*"]),
            ]

        router = SuperAgentRouter(repo_path=repo, ledger=ledger, planner_fn=_planner)
        route = await router.route_input("Two conflicting edits")
        first_id = route.tickets[0].ticket_id
        barrier = asyncio.Barrier(2)

        async def _worker(ctx: TicketExecutionContext) -> WorkerExecutionResult:
            await barrier.wait()
            value = "ONE" if ctx.ticket.ticket_id == first_id else "TWO"
            (ctx.worktree_path / "shared.py").write_text(f"LINE_1 = '{value}'\n", encoding="utf-8")
            return WorkerExecutionResult(success=True, summary=value)

        calls = 0

        async def _remediator(ctx: TicketExecutionContext) -> WorkerExecutionResult:
            nonlocal calls
            calls += 1
            if calls == 1:
                msg = "remediator crashed"
                raise RuntimeError(msg)
            if calls == 2:
                return WorkerExecutionResult(success=True, summary="nothing to do")
            (ctx.worktree_path / "shared.py").write_text("REMEDIATED = 1\n", encoding="utf-8")
            return WorkerExecutionResult(success=True, summary="rewrote the file")

        async def _verifier(
            _ticket: Ticket, _verifier_dir: Path, patch: str, _base: str
        ) -> TicketVerificationResult:
            if "REMEDIATED" in patch:
                return TicketVerificationResult(
                    passed=False, summary="tests fail after the fix", reason="failed"
                )
            return TicketVerificationResult(passed=True, summary="ok", reason="verified")

        dispatcher = SuperAgentDispatcher(
            repo_path=repo,
            ledger=ledger,
            worker_fn=_worker,
            verifier_fn=_verifier,
            remediator_fn=_remediator,
            worktree_root=tmp_path / "wts",
            max_concurrent_workers=2,
            max_conflict_remediations=3,
        )
        batch = await dispatcher.run_until_idle()

        assert calls == 3
        assert len(batch.integrated_ids) == 1
        assert len(batch.blocked_ids) == 1
        blocked = ledger.get_ticket(batch.blocked_ids[0])
        assert blocked.state == TicketState.BLOCKED_ON_HUMAN
        assert "shared.py" in blocked.metadata["conflict_files"]
        assert any(
            item.kind == "conflict" and blocked.ticket_id in item.ticket_ids
            for item in batch.inbox_items
        )
        # The target holds the winner's edit only, and nothing leaked.
        content = (repo / "shared.py").read_text(encoding="utf-8")
        assert content in {"LINE_1 = 'ONE'\n", "LINE_1 = 'TWO'\n"}
        assert _git(repo, "status", "--porcelain") == ""
        assert _git(repo, "branch", "--list", "agent-forge/super/*-remed-*") == ""
        worktrees = [
            line
            for line in _git(repo, "worktree", "list", "--porcelain").splitlines()
            if line.startswith("worktree ")
        ]
        assert len(worktrees) == 1
