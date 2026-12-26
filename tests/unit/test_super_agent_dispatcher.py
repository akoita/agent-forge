"""Unit tests for the Super-Agent parallel worktree dispatcher and integration."""

from __future__ import annotations

import asyncio
import os
import subprocess
from datetime import UTC, datetime
from typing import TYPE_CHECKING, Any

if TYPE_CHECKING:
    from pathlib import Path

import pytest

from agent_forge.agent.approvals import ApprovalGate, ApprovalRequest
from agent_forge.agent.models import AgentConfig, AgentRun, RunState, ToolInvocation
from agent_forge.config import ForgeConfig
from agent_forge.llm.base import Message, Role, TokenUsage
from agent_forge.orchestration import (
    AttentionBudget,
    EventBus,
    JournalEventSink,
    RunEventStream,
    SubagentTicketWorker,
    SuperAgentDispatcher,
    SuperAgentRouter,
    Ticket,
    TicketDraft,
    TicketExecutionContext,
    TicketKind,
    TicketLedger,
    TicketState,
    TicketVerificationResult,
    WorkerExecutionResult,
)
from agent_forge.orchestration.events import Event, EventType
from agent_forge.orchestration.super_agent_dispatcher import (
    CHECK_COMMAND_KEY,
    NO_VERIFIER_SUMMARY,
    PART_UNCHECKED_SUMMARY,
    is_unverified,
)
from agent_forge.sandbox.base import ExecResult, Sandbox, SandboxConfig
from agent_forge.tools.base import Tool, ToolRegistry, ToolResult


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


def _init_repo(path: Path, initial_files: dict[str, str] | None = None) -> Path:
    path.mkdir(parents=True, exist_ok=True)
    _git(path, "init", "-b", "main")
    _git(path, "config", "user.name", "Test User")
    _git(path, "config", "user.email", "test@example.com")
    files = initial_files or {
        "README.md": "hello\n",
        "shared.py": "LINE_1 = 'base'\nLINE_2 = 'unchanged'\n",
    }
    for rel, content in files.items():
        target = path / rel
        target.parent.mkdir(parents=True, exist_ok=True)
        target.write_text(content, encoding="utf-8")
    _git(path, "add", ".")
    _git(path, "commit", "-m", "initial")
    return path


class _RecordingSandbox(Sandbox):
    """Lightweight Sandbox double tracking lifecycle and --network none isolation."""

    def __init__(self, *, exit_code: int = 0, stdout: str = "ok", stderr: str = "") -> None:
        self.started_paths: list[str] = []
        self.started_configs: list[SandboxConfig] = []
        self.exec_commands: list[str] = []
        self.stop_calls = 0
        self.alive = False
        self._exit_code = exit_code
        self._stdout = stdout
        self._stderr = stderr

    async def start(self, repo_path: str, config: SandboxConfig | None = None) -> None:
        self.alive = True
        self.started_paths.append(repo_path)
        if config is not None:
            self.started_configs.append(config)

    async def stop(self) -> None:
        self.alive = False
        self.stop_calls += 1

    async def is_alive(self) -> bool:
        return self.alive

    async def read_file(self, path: str) -> str:
        raise FileNotFoundError(path)

    async def write_file(self, path: str, content: str) -> None:
        del path, content

    async def exec(self, command: str, *, timeout_seconds: int = 30) -> ExecResult:
        del timeout_seconds
        self.exec_commands.append(command)
        return ExecResult(exit_code=self._exit_code, stdout=self._stdout, stderr=self._stderr)


class _DummyTool(Tool):
    def __init__(self, tool_name: str) -> None:
        self._name = tool_name

    @property
    def name(self) -> str:
        return self._name

    @property
    def description(self) -> str:
        return f"Dummy {self._name}"

    @property
    def parameters(self) -> dict[str, Any]:
        return {"type": "object", "properties": {}}

    async def execute(self, arguments: dict[str, Any], sandbox: Sandbox) -> ToolResult:
        del arguments, sandbox
        return ToolResult(output="ok", exit_code=0)


class _DummyLLM:
    def __init__(self) -> None:
        self.closed = False

    async def complete(self, *_args: Any, **_kwargs: Any) -> Any:
        raise NotImplementedError

    async def close(self) -> None:
        self.closed = True


class TestSuperAgentDispatcher:
    """Tests for parallel execution, verification gating, integration, conflict, and cleanup."""

    @pytest.mark.asyncio
    async def test_parallel_non_overlapping_tickets_execute_concurrently_and_integrate(
        self,
        tmp_path: Path,
    ) -> None:
        repo = _init_repo(tmp_path / "repo")
        wt_root = tmp_path / "wts"
        ledger = TicketLedger(tmp_path / "ledger")

        async def _planner(*_args: Any) -> list[TicketDraft]:
            return [
                TicketDraft(title="Add module A", goal="Create a.py", scope_globs=["a.py"]),
                TicketDraft(title="Add module B", goal="Create b.py", scope_globs=["b.py"]),
            ]

        router = SuperAgentRouter(repo_path=repo, ledger=ledger, planner_fn=_planner)
        route = await router.route_input("Add modules A and B")
        assert len(route.admitted_ids) == 2

        barrier = asyncio.Barrier(2)
        worker_dirs: dict[str, Path] = {}
        verifier_dirs: dict[str, Path] = {}

        async def _worker(ctx: TicketExecutionContext) -> WorkerExecutionResult:
            worker_dirs[ctx.ticket.ticket_id] = ctx.worktree_path
            await barrier.wait()
            target_file = ctx.ticket.scope_globs[0]
            (ctx.worktree_path / target_file).write_text(
                f"CREATED_BY = '{ctx.ticket.ticket_id}'\n",
                encoding="utf-8",
            )
            return WorkerExecutionResult(success=True, summary=f"Created {target_file}")

        async def _verifier(
            ticket: Ticket,
            verifier_dir: Path,
            patch: str,
            base_rev: str,
        ) -> TicketVerificationResult:
            del patch, base_rev
            verifier_dirs[ticket.ticket_id] = verifier_dir
            expected = ticket.scope_globs[0]
            assert verifier_dir != worker_dirs[ticket.ticket_id]
            assert (verifier_dir / expected).is_file()
            return TicketVerificationResult(
                passed=True, summary="clean checkout verified", reason="verified"
            )

        dispatcher = SuperAgentDispatcher(
            repo_path=repo,
            ledger=ledger,
            worker_fn=_worker,
            verifier_fn=_verifier,
            worktree_root=wt_root,
            max_concurrent_workers=2,
        )
        batch = await dispatcher.run_until_idle(parent_input_id=route.project_input.input_id)

        assert set(batch.integrated_ids) == set(route.admitted_ids)
        assert not batch.blocked_ids
        assert not batch.failed_ids
        assert (repo / "a.py").is_file()
        assert (repo / "b.py").is_file()
        assert "HEAD" not in _git(repo, "status", "--porcelain")
        assert _git(repo, "status", "--porcelain") == ""
        assert _git(repo, "branch", "--list", "agent-forge/super/*") == ""
        wt_lines = [
            ln
            for ln in _git(repo, "worktree", "list", "--porcelain").splitlines()
            if ln.startswith("worktree ")
        ]
        assert len(wt_lines) == 1

    @pytest.mark.asyncio
    async def test_dependency_ordered_execution_and_integration(self, tmp_path: Path) -> None:
        repo = _init_repo(tmp_path / "repo")
        ledger = TicketLedger(tmp_path / "ledger")

        async def _planner(*_args: Any) -> list[TicketDraft]:
            return [
                TicketDraft(title="First edit", goal="Set header", scope_globs=["shared.py"]),
                TicketDraft(title="Second edit", goal="Append footer", scope_globs=["shared.py"]),
            ]

        router = SuperAgentRouter(repo_path=repo, ledger=ledger, planner_fn=_planner)
        route = await router.route_input("Two ordered edits to shared.py")
        first_id, second_id = (t.ticket_id for t in route.tickets)
        assert first_id in route.tickets[1].depends_on

        order: list[str] = []
        observed_in_second: list[str] = []

        async def _worker(ctx: TicketExecutionContext) -> WorkerExecutionResult:
            order.append(ctx.ticket.ticket_id)
            target = ctx.worktree_path / "shared.py"
            if ctx.ticket.ticket_id == first_id:
                target.write_text("HEADER = 'first'\n", encoding="utf-8")
            else:
                text = target.read_text(encoding="utf-8")
                observed_in_second.append(text)
                target.write_text(text + "FOOTER = 'second'\n", encoding="utf-8")
            return WorkerExecutionResult(success=True, summary="edited")

        async def _verifier(
            _ticket: Ticket,
            verifier_dir: Path,
            _patch: str,
            _base: str,
        ) -> TicketVerificationResult:
            assert (verifier_dir / "shared.py").is_file()
            return TicketVerificationResult(passed=True, summary="ok", reason="verified")

        dispatcher = SuperAgentDispatcher(
            repo_path=repo,
            ledger=ledger,
            worker_fn=_worker,
            verifier_fn=_verifier,
            worktree_root=tmp_path / "wts",
            max_concurrent_workers=2,
        )
        batch = await dispatcher.run_until_idle()

        assert order == [first_id, second_id]
        assert observed_in_second == ["HEADER = 'first'\n"]
        assert batch.integrated_ids == (first_id, second_id)
        assert (repo / "shared.py").read_text(
            encoding="utf-8"
        ) == "HEADER = 'first'\nFOOTER = 'second'\n"

    @pytest.mark.asyncio
    async def test_verification_gate_blocks_unverified_patches_and_retries(
        self,
        tmp_path: Path,
    ) -> None:
        repo = _init_repo(tmp_path / "repo")
        ledger = TicketLedger(tmp_path / "ledger")

        async def _planner(*_args: Any) -> list[TicketDraft]:
            return [
                TicketDraft(title="Retry succeeds", goal="Fix retry.py", scope_globs=["retry.py"]),
                TicketDraft(title="Always fails", goal="Fix bad.py", scope_globs=["bad.py"]),
            ]

        router = SuperAgentRouter(repo_path=repo, ledger=ledger, planner_fn=_planner)
        route = await router.route_input("Run two tickets")
        retry_id, bad_id = (t.ticket_id for t in route.tickets)
        feedback_seen: list[str] = []

        async def _worker(ctx: TicketExecutionContext) -> WorkerExecutionResult:
            if ctx.ticket.ticket_id == retry_id:
                if ctx.attempt == 1:
                    (ctx.worktree_path / "retry.py").write_text("BROKEN = True\n", encoding="utf-8")
                else:
                    feedback_seen.append(ctx.prior_verification_feedback)
                    (ctx.worktree_path / "retry.py").write_text("GOOD = True\n", encoding="utf-8")
            else:
                (ctx.worktree_path / "bad.py").write_text(
                    "ALWAYS_BROKEN = True\n", encoding="utf-8"
                )
            return WorkerExecutionResult(success=True, summary="attempted")

        async def _verifier(
            ticket: Ticket,
            verifier_dir: Path,
            _patch: str,
            _base: str,
        ) -> TicketVerificationResult:
            if ticket.ticket_id == retry_id:
                content = (verifier_dir / "retry.py").read_text(encoding="utf-8")
                if "GOOD = True" in content:
                    return TicketVerificationResult(
                        passed=True, summary="passed", reason="verified"
                    )
                return TicketVerificationResult(
                    passed=False,
                    summary="missing GOOD=True",
                    stderr="AssertionError: expected GOOD = True",
                    reason="check_failed",
                )
            return TicketVerificationResult(
                passed=False,
                summary="always failing",
                stdout="FAILED tests/test_bad.py::test_bad",
                reason="check_failed",
            )

        dispatcher = SuperAgentDispatcher(
            repo_path=repo,
            ledger=ledger,
            worker_fn=_worker,
            verifier_fn=_verifier,
            worktree_root=tmp_path / "wts",
            max_verification_retries=1,
        )
        batch = await dispatcher.run_until_idle()

        # This has failed about once in many CI runs: say what stopped the ticket.
        states = [(t.title, t.state, t.blocked_reason) for t in ledger.list_tickets()]
        assert batch.integrated_ids == (retry_id,), states
        assert batch.blocked_ids == (bad_id,)
        (item,) = ledger.list_inbox(unresolved_only=True)
        assert item.options == ["retry", "cancel"]
        assert item.detail.startswith("always failing")
        assert "FAILED tests/test_bad.py::test_bad" in item.detail
        # The thread card shows the same output, not only the exit code (#744).
        blocked_bad = ledger.get_ticket(bad_id)
        assert blocked_bad.metadata["check_failed"] == blocked_bad.blocked_reason
        assert blocked_bad.metadata["check_output"] == ("FAILED tests/test_bad.py::test_bad")
        assert feedback_seen and "AssertionError" in feedback_seen[0]
        readmitted = AttentionBudget().resolve_item(ledger, item.item_id, "approve")
        assert [t.verification_summary for t in readmitted] == [""]
        assert (repo / "retry.py").is_file()
        assert not (repo / "bad.py").exists()
        # Only the change whose check failed is kept, and it did not land.
        kept = _git(repo, "branch", "--format=%(refname:short)", "--list", "agent-forge/super/*")
        assert kept.split() == [blocked_bad.branch]
        assert blocked_bad.branch.endswith("-a2")

    @pytest.mark.asyncio
    async def test_ticket_checked_while_another_merges_is_reported_as_merged(
        self, tmp_path: Path
    ) -> None:
        """A merge pass that starts before a checked ticket's dispatch returns leaves it alone."""
        repo = _init_repo(tmp_path / "repo")
        ledger = TicketLedger(tmp_path / "ledger")

        async def _planner(*_args: Any) -> list[TicketDraft]:
            return [
                TicketDraft(title="slow", goal="Write slow.py", scope_globs=["slow.py"]),
                TicketDraft(title="quick", goal="Write quick.py", scope_globs=["quick.py"]),
            ]

        router = SuperAgentRouter(repo_path=repo, ledger=ledger, planner_fn=_planner)
        route = await router.route_input("Run two tickets")
        slow_id, quick_id = (t.ticket_id for t in route.tickets)
        slow_is_ready, quick_is_merged = asyncio.Event(), asyncio.Event()

        async def _worker(ctx: TicketExecutionContext) -> WorkerExecutionResult:
            if ctx.ticket.ticket_id == quick_id:
                await slow_is_ready.wait()
            name = f"{ctx.ticket.title}.py"
            (ctx.worktree_path / name).write_text("X = 1\n", encoding="utf-8")
            return WorkerExecutionResult(success=True, summary="done")

        async def _verifier(*_args: Any) -> TicketVerificationResult:
            return TicketVerificationResult(passed=True, summary="passed", reason="verified")

        async def _hold_slow_dispatch(event: Event) -> None:
            if event.data["ticket_id"] == slow_id:
                slow_is_ready.set()
                await quick_is_merged.wait()

        async def _note_merge(event: Event) -> None:
            if event.data["ticket_id"] == quick_id:
                quick_is_merged.set()

        bus = EventBus()
        await bus.subscribe(EventType.SUPER_TICKET_VERIFIED, _hold_slow_dispatch)
        await bus.subscribe(EventType.SUPER_TICKET_INTEGRATED, _note_merge)
        dispatcher = SuperAgentDispatcher(
            repo_path=repo,
            ledger=ledger,
            worker_fn=_worker,
            verifier_fn=_verifier,
            worktree_root=tmp_path / "wts",
            event_bus=bus,
        )
        async with asyncio.timeout(60):
            batch = await dispatcher.run_until_idle()

        assert batch.integrated_ids == (slow_id, quick_id)
        assert batch.ready_for_review_ids == ()
        assert (repo / "slow.py").is_file()
        assert (repo / "quick.py").is_file()

    @pytest.mark.asyncio
    async def test_worker_usage_adds_up_across_attempts(self, tmp_path: Path) -> None:
        repo = _init_repo(tmp_path / "repo")
        ledger = TicketLedger(tmp_path / "ledger")

        async def _planner(*_args: Any) -> list[TicketDraft]:
            return [TicketDraft(title="Fix", goal="Fix fix.py", scope_globs=["fix.py"])]

        router = SuperAgentRouter(repo_path=repo, ledger=ledger, planner_fn=_planner)
        (ticket,) = (await router.route_input("Fix it")).tickets

        async def _worker(ctx: TicketExecutionContext) -> WorkerExecutionResult:
            body = "GOOD = True\n" if ctx.attempt > 1 else "BAD = True\n"
            (ctx.worktree_path / "fix.py").write_text(body, encoding="utf-8")
            usage = {"prompt_tokens": 1000, "completion_tokens": 100, "cost_usd": 0.0015}
            return WorkerExecutionResult(success=True, summary="tried", metadata=usage)

        async def _verifier(
            _ticket: Ticket, verifier_dir: Path, _patch: str, _base: str
        ) -> TicketVerificationResult:
            good = "GOOD" in (verifier_dir / "fix.py").read_text(encoding="utf-8")
            return TicketVerificationResult(
                passed=good, summary="ok" if good else "bad", reason="verified"
            )

        dispatcher = SuperAgentDispatcher(
            repo_path=repo,
            ledger=ledger,
            worker_fn=_worker,
            verifier_fn=_verifier,
            worktree_root=tmp_path / "wts",
            max_verification_retries=1,
        )
        await dispatcher.run_until_idle()

        meta = ledger.get_ticket(ticket.ticket_id).metadata
        assert meta["usage_prompt_tokens"] == 2000
        assert meta["usage_completion_tokens"] == 200
        assert meta["usage_cost_usd"] == pytest.approx(0.003)

    @pytest.mark.asyncio
    async def test_an_answer_tickets_usage_is_recorded(self, tmp_path: Path) -> None:
        """Read-only threads cost money too; their cards showed none (petstore run 3)."""
        repo = _init_repo(tmp_path / "repo")
        ledger = TicketLedger(tmp_path / "ledger")

        async def _planner(*_args: Any) -> list[TicketDraft]:
            return [TicketDraft(title="Look", goal="Explain fix.py", kind=TicketKind.INVESTIGATE)]

        router = SuperAgentRouter(repo_path=repo, ledger=ledger, planner_fn=_planner)
        (ticket,) = (await router.route_input("Look at it")).tickets

        async def _worker(_ctx: TicketExecutionContext) -> WorkerExecutionResult:
            usage = {"prompt_tokens": 500, "completion_tokens": 50, "cost_usd": 0.0007}
            return WorkerExecutionResult(success=True, summary="It is fine.", metadata=usage)

        dispatcher = SuperAgentDispatcher(
            repo_path=repo, ledger=ledger, worker_fn=_worker, worktree_root=tmp_path / "wts"
        )
        await dispatcher.run_until_idle()

        done = ledger.get_ticket(ticket.ticket_id)
        assert done.state == TicketState.READY_FOR_REVIEW
        assert done.metadata["usage_prompt_tokens"] == 500
        assert done.metadata["usage_cost_usd"] == pytest.approx(0.0007)

    @pytest.mark.asyncio
    async def test_reported_environment_problem_skips_the_retry(self, tmp_path: Path) -> None:
        """A retry would hit the same broken environment at full cost (#755)."""
        repo = _init_repo(tmp_path / "repo")
        ledger = TicketLedger(tmp_path / "ledger")

        async def _planner(*_args: Any) -> list[TicketDraft]:
            return [TicketDraft(title="Fix", goal="Fix fix.py", scope_globs=["fix.py"])]

        router = SuperAgentRouter(repo_path=repo, ledger=ledger, planner_fn=_planner)
        (ticket,) = (await router.route_input("Fix it")).tickets
        attempts: list[int] = []

        async def _worker(ctx: TicketExecutionContext) -> WorkerExecutionResult:
            attempts.append(ctx.attempt)
            (ctx.worktree_path / "fix.py").write_text("X = 1\n", encoding="utf-8")
            problem = {"kind": "environment", "detail": "The test runner cannot start."}
            return WorkerExecutionResult(
                success=True, summary="tried", metadata={"reported_problems": [problem]}
            )

        async def _verifier(*_args: Any) -> TicketVerificationResult:
            return TicketVerificationResult(passed=False, summary="bad", reason="check_failed")

        dispatcher = SuperAgentDispatcher(
            repo_path=repo,
            ledger=ledger,
            worker_fn=_worker,
            verifier_fn=_verifier,
            worktree_root=tmp_path / "wts",
            max_verification_retries=1,
        )
        await dispatcher.run_until_idle()

        assert attempts == [1]
        blocked = ledger.get_ticket(ticket.ticket_id)
        assert blocked.state == TicketState.BLOCKED_ON_HUMAN
        assert "Not retried" in blocked.blocked_reason

    @pytest.mark.asyncio
    async def test_missing_verifier_hands_over_unchecked_without_integrating(
        self, tmp_path: Path
    ) -> None:
        repo = _init_repo(tmp_path / "repo")
        ledger = TicketLedger(tmp_path / "ledger")

        async def _planner(*_args: Any) -> list[TicketDraft]:
            return [TicketDraft(title="Unconfigured", goal="Touch app.py", scope_globs=["app.py"])]

        router = SuperAgentRouter(repo_path=repo, ledger=ledger, planner_fn=_planner)
        route = await router.route_input("Touch app.py")
        calls = 0

        async def _worker(ctx: TicketExecutionContext) -> WorkerExecutionResult:
            nonlocal calls
            calls += 1
            (ctx.worktree_path / "app.py").write_text("X = 1\n", encoding="utf-8")
            return WorkerExecutionResult(success=True, summary="done")

        dispatcher = SuperAgentDispatcher(
            repo_path=repo,
            ledger=ledger,
            worker_fn=_worker,
            verify_command="",
            verifier_fn=None,
            worktree_root=tmp_path / "wts",
            max_verification_retries=2,
        )
        batch = await dispatcher.run_until_idle()

        (ticket_id,) = route.admitted_ids
        ticket = ledger.get_ticket(ticket_id)
        # No retries and no Inbox block: nothing could check the change anyway.
        assert calls == 1
        assert ledger.list_inbox(unresolved_only=True) == []
        assert ticket.state == TicketState.READY_FOR_REVIEW
        assert is_unverified(ticket)
        assert ticket.verification_summary == NO_VERIFIER_SUMMARY
        # Fails closed: auto-integration skips a change nobody checked.
        assert batch.integrated_ids == ()
        assert batch.blocked_ids == ()
        assert not (repo / "app.py").exists()
        assert await dispatcher.integrate_ready_tickets() == []

        # A reviewer accepts it by naming the ticket.
        outcomes = await dispatcher.integrate_ready_tickets(ticket_ids=[ticket_id])
        assert [o.ticket.state for o in outcomes] == [TicketState.INTEGRATED]
        assert (repo / "app.py").read_text(encoding="utf-8") == "X = 1\n"

    @pytest.mark.asyncio
    @pytest.mark.parametrize(
        ("base_passes", "expected_state"),
        [(True, TicketState.INTEGRATED), (False, TicketState.BLOCKED_ON_HUMAN)],
    )
    async def test_empty_patch_integrates_only_when_base_already_passes(
        self,
        tmp_path: Path,
        base_passes: bool,
        expected_state: TicketState,
    ) -> None:
        repo = _init_repo(tmp_path / "repo")
        ledger = TicketLedger(tmp_path / "ledger")

        async def _planner(*_args: Any) -> list[TicketDraft]:
            return [TicketDraft(title="Fix mul", goal="Fix mul()", scope_globs=["shared.py"])]

        router = SuperAgentRouter(repo_path=repo, ledger=ledger, planner_fn=_planner)
        route = await router.route_input("Fix mul")
        ticket_id = route.admitted_ids[0]
        base = _git(repo, "rev-parse", "HEAD")

        async def _worker(ctx: TicketExecutionContext) -> WorkerExecutionResult:
            del ctx
            return WorkerExecutionResult(success=True, summary="Already fixed; nothing to do.")

        verified_patches: list[str] = []

        async def _verifier(
            ticket: Ticket, verifier_dir: Path, patch: str, base_rev: str
        ) -> TicketVerificationResult:
            del ticket
            assert (verifier_dir / "shared.py").is_file()
            assert base_rev == base
            verified_patches.append(patch)
            return TicketVerificationResult(
                passed=base_passes, summary="base checked", exit_code=0 if base_passes else 1
            )

        dispatcher = SuperAgentDispatcher(
            repo_path=repo,
            ledger=ledger,
            worker_fn=_worker,
            verifier_fn=_verifier,
            worktree_root=tmp_path / "wts",
            max_verification_retries=0,
        )
        batch = await dispatcher.run_until_idle(parent_input_id=route.project_input.input_id)

        ticket = ledger.get_ticket(ticket_id)
        assert ticket.state == expected_state
        assert verified_patches == [""]
        assert _git(repo, "rev-parse", "HEAD") == base
        assert _git(repo, "branch", "--list", "agent-forge/super/*") == ""
        if base_passes:
            assert tuple(batch.integrated_ids) == (ticket_id,)
            assert ticket.metadata["verification_reason"] == "already_satisfied"
            assert ticket.metadata["integration_status"] == "no_changes"
            assert "No change needed" in ticket.verification_summary
        else:
            assert ticket_id in batch.blocked_ids
            assert "empty patch" in ticket.blocked_reason

    @pytest.mark.asyncio
    async def test_a_run_stopped_by_its_budget_keeps_its_work_and_can_resume(
        self, tmp_path: Path
    ) -> None:
        repo = _init_repo(tmp_path / "repo")
        ledger = TicketLedger(tmp_path / "ledger")

        async def _planner(*_args: Any) -> list[TicketDraft]:
            return [TicketDraft(title="Add db", goal="Add db.py", scope_globs=["db.py"])]

        router = SuperAgentRouter(repo_path=repo, ledger=ledger, planner_fn=_planner)
        route = await router.route_input("Add db")
        ticket_id = route.admitted_ids[0]

        async def _stopped(ctx: TicketExecutionContext) -> WorkerExecutionResult:
            (ctx.worktree_path / "db.py").write_text("ENGINE = 'sqlite'\n", encoding="utf-8")
            return WorkerExecutionResult(
                success=False,
                error="Token budget exceeded",
                metadata={"stopped_on_limit": True},
            )

        dispatcher = SuperAgentDispatcher(
            repo_path=repo,
            ledger=ledger,
            worker_fn=_stopped,
            worktree_root=tmp_path / "wts",
        )
        await dispatcher.run_until_idle(parent_input_id=route.project_input.input_id)

        stopped = ledger.get_ticket(ticket_id)
        assert stopped.state == TicketState.FAILED
        assert stopped.metadata["stopped_on_limit"] is True
        partial = stopped.metadata["partial_commit"]
        assert partial
        assert _git(repo, "show", f"{partial}:db.py") == "ENGINE = 'sqlite'"

        # A continuation starts from that work and its change still includes it.
        async def _planner2(*_args: Any) -> list[TicketDraft]:
            return [
                TicketDraft(
                    title="Add db",
                    goal="Add db.py",
                    scope_globs=["db.py"],
                    metadata={"resume_from": partial},
                )
            ]

        seen: list[str] = []

        async def _finish(ctx: TicketExecutionContext) -> WorkerExecutionResult:
            seen.append((ctx.worktree_path / "db.py").read_text(encoding="utf-8"))
            (ctx.worktree_path / "db.py").write_text(
                "ENGINE = 'sqlite'\nTABLES = ['pets']\n", encoding="utf-8"
            )
            return WorkerExecutionResult(success=True, summary="Finished db.py.")

        router2 = SuperAgentRouter(repo_path=repo, ledger=ledger, planner_fn=_planner2)
        route2 = await router2.route_input("Continue db")
        dispatcher2 = SuperAgentDispatcher(
            repo_path=repo,
            ledger=ledger,
            worker_fn=_finish,
            worktree_root=tmp_path / "wts",
        )
        await dispatcher2.run_until_idle(parent_input_id=route2.project_input.input_id)
        assert seen == ["ENGINE = 'sqlite'\n"]
        done = ledger.get_ticket(route2.admitted_ids[0])
        assert done.state in (TicketState.READY_FOR_REVIEW, TicketState.INTEGRATED)
        target = done.branch or "HEAD"
        assert "TABLES" in _git(repo, "show", f"{target}:db.py")

    @pytest.mark.asyncio
    async def test_empty_patch_without_a_verifier_ends_as_nothing_to_change(
        self, tmp_path: Path
    ) -> None:
        repo = _init_repo(tmp_path / "repo")
        ledger = TicketLedger(tmp_path / "ledger")

        async def _planner(*_args: Any) -> list[TicketDraft]:
            return [TicketDraft(title="Fix mul", goal="Fix mul()", scope_globs=["shared.py"])]

        router = SuperAgentRouter(repo_path=repo, ledger=ledger, planner_fn=_planner)
        route = await router.route_input("Fix mul")
        ticket_id = route.admitted_ids[0]
        base = _git(repo, "rev-parse", "HEAD")
        calls = 0

        async def _worker(ctx: TicketExecutionContext) -> WorkerExecutionResult:
            nonlocal calls
            del ctx
            calls += 1
            return WorkerExecutionResult(success=True, summary="Already merged; nothing to do.")

        dispatcher = SuperAgentDispatcher(
            repo_path=repo,
            ledger=ledger,
            worker_fn=_worker,
            worktree_root=tmp_path / "wts",
        )
        batch = await dispatcher.run_until_idle(parent_input_id=route.project_input.input_id)

        ticket = ledger.get_ticket(ticket_id)
        # One attempt, no retry and no human escalation for a no-op.
        assert calls == 1
        assert ticket.state == TicketState.INTEGRATED
        assert tuple(batch.integrated_ids) == (ticket_id,)
        assert ticket.metadata["verification_reason"] == "no_change"
        assert ticket.metadata["integration_status"] == "no_changes"
        assert ticket.verification_summary.startswith("Nothing to change")
        assert _git(repo, "rev-parse", "HEAD") == base
        assert _git(repo, "branch", "--list", "agent-forge/super/*") == ""

    @pytest.mark.asyncio
    async def test_conflict_aborts_cleanly_without_mutating_target_and_escalates(
        self,
        tmp_path: Path,
    ) -> None:
        repo = _init_repo(tmp_path / "repo")
        ledger = TicketLedger(tmp_path / "ledger")

        # Declare disjoint scope_globs so both dispatch concurrently, then collide on shared.py.
        async def _planner(*_args: Any) -> list[TicketDraft]:
            return [
                TicketDraft(title="Change one", goal="Edit shared line 1", scope_globs=["tag1/*"]),
                TicketDraft(
                    title="Change two", goal="Conflicting edit line 1", scope_globs=["tag2/*"]
                ),
            ]

        router = SuperAgentRouter(repo_path=repo, ledger=ledger, planner_fn=_planner)
        route = await router.route_input("Two conflicting changes")
        t1_id, _t2_id = (t.ticket_id for t in route.tickets)
        barrier = asyncio.Barrier(2)

        async def _worker(ctx: TicketExecutionContext) -> WorkerExecutionResult:
            await barrier.wait()
            val = "ALPHA" if ctx.ticket.ticket_id == t1_id else "BETA"
            (ctx.worktree_path / "shared.py").write_text(
                f"LINE_1 = '{val}'\nLINE_2 = 'unchanged'\n",
                encoding="utf-8",
            )
            return WorkerExecutionResult(success=True, summary=f"wrote {val}")

        async def _verifier(
            _ticket: Ticket,
            verifier_dir: Path,
            _patch: str,
            _base: str,
        ) -> TicketVerificationResult:
            assert (verifier_dir / "shared.py").is_file()
            return TicketVerificationResult(passed=True, summary="verified", reason="verified")

        dispatcher = SuperAgentDispatcher(
            repo_path=repo,
            ledger=ledger,
            worker_fn=_worker,
            verifier_fn=_verifier,
            worktree_root=tmp_path / "wts",
            max_concurrent_workers=2,
            max_conflict_remediations=0,
        )
        batch = await dispatcher.run_until_idle()

        assert len(batch.integrated_ids) == 1
        assert len(batch.blocked_ids) == 1
        winner = "ALPHA" if batch.integrated_ids[0] == t1_id else "BETA"
        blocked_ticket = ledger.get_ticket(batch.blocked_ids[0])
        assert blocked_ticket.state == TicketState.BLOCKED_ON_HUMAN
        assert "shared.py" in blocked_ticket.metadata["conflict_files"]
        assert any(
            it.kind == "conflict" and blocked_ticket.ticket_id in it.ticket_ids
            for it in batch.inbox_items
        )
        assert (repo / "shared.py").read_text(
            encoding="utf-8"
        ) == f"LINE_1 = '{winner}'\nLINE_2 = 'unchanged'\n"
        assert _git(repo, "status", "--porcelain") == ""
        assert _git(repo, "branch", "--list", "agent-forge/super/*") == ""

    @pytest.mark.asyncio
    async def test_conflict_bounded_remediation_succeeds_after_independent_verification(
        self,
        tmp_path: Path,
    ) -> None:
        repo = _init_repo(tmp_path / "repo")
        ledger = TicketLedger(tmp_path / "ledger")

        async def _planner(*_args: Any) -> list[TicketDraft]:
            return [
                TicketDraft(title="First edit", goal="Edit shared line 1", scope_globs=["tag1/*"]),
                TicketDraft(
                    title="Second edit", goal="Conflict then remediate", scope_globs=["tag2/*"]
                ),
            ]

        router = SuperAgentRouter(repo_path=repo, ledger=ledger, planner_fn=_planner)
        route = await router.route_input("Remediate conflict cleanly")
        t1_id, t2_id = (t.ticket_id for t in route.tickets)
        barrier = asyncio.Barrier(2)

        async def _worker(ctx: TicketExecutionContext) -> WorkerExecutionResult:
            await barrier.wait()
            val = "FIRST" if ctx.ticket.ticket_id == t1_id else "SECOND"
            (ctx.worktree_path / "shared.py").write_text(
                f"LINE_1 = '{val}'\nLINE_2 = 'unchanged'\n",
                encoding="utf-8",
            )
            return WorkerExecutionResult(success=True, summary=val)

        remediation_calls = 0

        async def _remediator(ctx: TicketExecutionContext) -> WorkerExecutionResult:
            nonlocal remediation_calls
            remediation_calls += 1
            assert ctx.conflict_context is not None
            assert "shared.py" in ctx.conflict_context.conflicted_files
            current = (ctx.worktree_path / "shared.py").read_text(encoding="utf-8")
            (ctx.worktree_path / "shared.py").write_text(
                current + "REMEDIATED = True\n",
                encoding="utf-8",
            )
            return WorkerExecutionResult(success=True, summary="remediated cleanly")

        async def _verifier(
            _ticket: Ticket,
            verifier_dir: Path,
            _patch: str,
            _base: str,
        ) -> TicketVerificationResult:
            assert (verifier_dir / "shared.py").is_file()
            return TicketVerificationResult(passed=True, summary="ok", reason="verified")

        dispatcher = SuperAgentDispatcher(
            repo_path=repo,
            ledger=ledger,
            worker_fn=_worker,
            verifier_fn=_verifier,
            remediator_fn=_remediator,
            worktree_root=tmp_path / "wts",
            max_concurrent_workers=2,
            max_conflict_remediations=1,
        )
        batch = await dispatcher.run_until_idle()

        assert remediation_calls == 1
        assert set(batch.integrated_ids) == {t1_id, t2_id}
        assert "REMEDIATED = True" in (repo / "shared.py").read_text(encoding="utf-8")
        assert _git(repo, "branch", "--list", "agent-forge/super/*") == ""

    @pytest.mark.asyncio
    async def test_cancellation_cleans_up_worktrees_branches_and_sandboxes_synchronously(
        self,
        tmp_path: Path,
    ) -> None:
        repo = _init_repo(tmp_path / "repo")
        wt_root = tmp_path / "wts"
        ledger = TicketLedger(tmp_path / "ledger")

        async def _planner(*_args: Any) -> list[TicketDraft]:
            return [
                TicketDraft(title="Long 1", goal="Edit a.py", scope_globs=["a.py"]),
                TicketDraft(title="Long 2", goal="Edit b.py", scope_globs=["b.py"]),
            ]

        router = SuperAgentRouter(repo_path=repo, ledger=ledger, planner_fn=_planner)
        await router.route_input("Long tasks")

        sandboxes: list[_RecordingSandbox] = []
        both_started = asyncio.Event()

        def _sb_factory(_cfg: SandboxConfig) -> Sandbox:
            sb = _RecordingSandbox()
            sandboxes.append(sb)
            return sb

        async def _worker(ctx: TicketExecutionContext) -> WorkerExecutionResult:
            sb = _sb_factory(SandboxConfig())
            await sb.start(str(ctx.worktree_path), SandboxConfig())
            if len(sandboxes) == 2:
                both_started.set()
            try:
                await asyncio.sleep(30)
            finally:
                await sb.stop()
            return WorkerExecutionResult(success=True)

        dispatcher = SuperAgentDispatcher(
            repo_path=repo,
            ledger=ledger,
            worker_fn=_worker,
            worktree_root=wt_root,
            max_concurrent_workers=2,
        )
        run_task = asyncio.create_task(dispatcher.run_until_idle())
        await both_started.wait()
        run_task.cancel()

        with pytest.raises(asyncio.CancelledError):
            await run_task

        wt_lines = [
            ln
            for ln in _git(repo, "worktree", "list", "--porcelain").splitlines()
            if ln.startswith("worktree ")
        ]
        assert len(wt_lines) == 1
        assert _git(repo, "branch", "--list", "agent-forge/super/*") == ""
        assert len(sandboxes) == 2
        assert all(sb.stop_calls >= 1 for sb in sandboxes)

    @pytest.mark.asyncio
    async def test_subagent_ticket_worker_reuses_dev_session_approval_gate_and_network_none(
        self,
        tmp_path: Path,
    ) -> None:
        repo = _init_repo(tmp_path / "repo")
        sandboxes: list[_RecordingSandbox] = []
        llms: list[_DummyLLM] = []
        seen_gate: list[ApprovalGate | None] = []
        seen_tool_names: list[set[str]] = []

        async def _fake_react_loop(
            run: AgentRun,
            _llm: Any,
            tools: ToolRegistry,
            _sandbox: Sandbox,
            **kwargs: Any,
        ) -> AgentRun:
            seen_gate.append(kwargs.get("approval_gate"))
            seen_tool_names.append({d.name for d in tools.list_definitions()})
            run.iterations = 2
            run.total_tokens = TokenUsage(prompt_tokens=10, completion_tokens=5, total_tokens=15)
            run.messages.append(Message(role=Role.ASSISTANT, content="Implemented safely."))
            problem = {"kind": "environment", "detail": "No compiler."}
            run.tool_invocations.append(
                ToolInvocation(
                    tool_name="report_problem",
                    arguments=dict(problem),
                    result=ToolResult(output="Reported.", metadata={"problem": problem}),
                    iteration=1,
                    timestamp=datetime.now(UTC),
                    duration_ms=0,
                )
            )
            run.state = RunState.COMPLETED
            return run

        registry = ToolRegistry()
        for name in (
            "read_file",
            "apply_patch",
            "run_shell",
            "git_push",
            "create_pr",
            "spawn_subagent",
        ):
            registry.register(_DummyTool(name))

        def _sb_factory(_cfg: SandboxConfig) -> Sandbox:
            sb = _RecordingSandbox()
            sandboxes.append(sb)
            return sb

        def _llm_factory() -> Any:
            llm = _DummyLLM()
            llms.append(llm)
            return llm

        async def _approve_all(_req: ApprovalRequest) -> bool:
            return True

        gate = ApprovalGate(mode="prompt", callback=_approve_all)
        worker = SubagentTicketWorker(
            parent_config=AgentConfig(max_iterations=20, max_tokens_per_run=100_000),
            sandbox_config=SandboxConfig(network_enabled=True, writable_cache_mounts=True),
            llm_factory=_llm_factory,
            sandbox_factory=_sb_factory,
            parent_tools=registry,
            react_loop_fn=_fake_react_loop,
        )
        ctx = TicketExecutionContext(
            ticket=Ticket(
                parent_input_id="inp-1",
                title="Implement parser",
                goal="Update parser logic",
                kind=TicketKind.IMPLEMENT,
                scope_globs=["parser.py"],
            ),
            worktree_path=repo,
            branch="agent-forge/super/tkt-1",
            base_revision="HEAD",
            attempt=1,
            approval_gate=gate,
        )

        result = await worker(ctx)

        assert result.success is True
        assert result.session_id
        assert result.tokens_used == 15
        # The dispatcher skips a retry the worker said the environment would fail (#755).
        assert result.metadata["reported_problems"] == [
            {"kind": "environment", "detail": "No compiler."}
        ]
        assert seen_gate == [gate]
        assert {"read_file", "apply_patch", "run_shell"}.issubset(seen_tool_names[0])
        assert {"git_push", "create_pr", "spawn_subagent"}.isdisjoint(seen_tool_names[0])
        # A gate that reaches a person lets the thread ask for named hosts (ADR-055).
        assert "request_host_access" in seen_tool_names[0]
        assert sandboxes[0].started_configs[0].network_enabled is False
        assert sandboxes[0].started_configs[0].writable_cache_mounts is False
        assert sandboxes[0].stop_calls == 1
        assert llms[0].closed is True

    @pytest.mark.asyncio
    async def test_structured_lifecycle_events_stream_to_run_event_stream(
        self,
        tmp_path: Path,
    ) -> None:
        repo = _init_repo(tmp_path / "repo")
        ledger = TicketLedger(tmp_path / "ledger")
        bus = EventBus()
        runs_dir = tmp_path / "runs"
        sink = JournalEventSink(base_dir=runs_dir)
        await sink.attach(bus)

        async def _planner(*_args: Any) -> list[TicketDraft]:
            return [TicketDraft(title="Add x", goal="Write x.py", scope_globs=["x.py"])]

        router = SuperAgentRouter(repo_path=repo, ledger=ledger, planner_fn=_planner, event_bus=bus)
        route = await router.route_input("Create x.py")

        async def _worker(ctx: TicketExecutionContext) -> WorkerExecutionResult:
            (ctx.worktree_path / "x.py").write_text("X = 1\n", encoding="utf-8")
            return WorkerExecutionResult(success=True, summary="wrote x.py")

        sb = _RecordingSandbox(exit_code=0, stdout="1 passed")
        dispatcher = SuperAgentDispatcher(
            repo_path=repo,
            ledger=ledger,
            worker_fn=_worker,
            event_bus=bus,
            verify_command="pytest -q",
            sandbox_factory=lambda _cfg: sb,
            worktree_root=tmp_path / "wts",
        )
        await dispatcher.run_until_idle(parent_input_id=route.project_input.input_id)
        await sink.detach(bus)

        page = RunEventStream(route.project_input.input_id, base_dir=runs_dir).read_page()
        event_types = [ev.type for ev in page.events]
        assert event_types[0] == "super.input.received"
        assert "super.ticket.dispatched" in event_types
        # Clients show that the check runs, which can take many minutes (#903).
        states = [e.data.get("state") for e in page.events if e.type == "super.ticket.updated"]
        assert states.index("dispatched") < states.index("verifying")
        assert states.index("verifying") < states.index("ready_for_review")
        assert "super.ticket.verified" in event_types
        assert "super.ticket.integrated" in event_types
        assert event_types[-1] == "super.run.completed"
        assert page.terminal is True
        assert sb.exec_commands == ["pytest -q"]
        assert sb.stop_calls == 1

    @pytest.mark.asyncio
    async def test_auto_integrate_false_emits_review_bundle_and_manual_integrate_succeeds(
        self,
        tmp_path: Path,
    ) -> None:
        repo = _init_repo(tmp_path / "repo")
        ledger = TicketLedger(tmp_path / "ledger")

        async def _planner(*_args: Any) -> list[TicketDraft]:
            return [TicketDraft(title="Staged", goal="Add staged.py", scope_globs=["staged.py"])]

        router = SuperAgentRouter(repo_path=repo, ledger=ledger, planner_fn=_planner)
        route = await router.route_input("Stage verified patch")

        async def _worker(ctx: TicketExecutionContext) -> WorkerExecutionResult:
            (ctx.worktree_path / "staged.py").write_text("READY = True\n", encoding="utf-8")
            return WorkerExecutionResult(success=True, summary="staged")

        async def _verifier(
            _ticket: Ticket,
            _verifier_dir: Path,
            _patch: str,
            _base: str,
        ) -> TicketVerificationResult:
            return TicketVerificationResult(passed=True, summary="checks green", reason="verified")

        dispatcher = SuperAgentDispatcher(
            repo_path=repo,
            ledger=ledger,
            worker_fn=_worker,
            verifier_fn=_verifier,
            worktree_root=tmp_path / "wts",
            auto_integrate=False,
        )
        batch = await dispatcher.run_until_idle(parent_input_id=route.project_input.input_id)

        assert batch.ready_for_review_ids == route.admitted_ids
        assert batch.integrated_ids == ()
        assert not (repo / "staged.py").exists()
        assert any(it.kind == "review_bundle" for it in batch.inbox_items)

        int_outcomes = await dispatcher.integrate_ready_tickets(
            parent_input_id=route.project_input.input_id
        )
        assert len(int_outcomes) == 1
        assert int_outcomes[0].ticket.state == TicketState.INTEGRATED
        assert (repo / "staged.py").is_file()

    def test_config_phase2_defaults(self) -> None:
        cfg = ForgeConfig()
        assert cfg.super_agent.max_verification_retries == 1
        assert cfg.super_agent.max_conflict_remediations == 1
        assert cfg.super_agent.merge_strategy == "merge"
        assert cfg.super_agent.worktree_branch_prefix == "agent-forge/super"
        assert cfg.super_agent.auto_integrate is True
        assert cfg.super_agent.approval_mode == "prompt"


# -- per-ticket check command (#448) -------------------------------------------


async def _dispatch_one_with_metadata(
    tmp_path: Path, metadata: dict[str, Any], sb: _RecordingSandbox, verifier: Any = None
) -> Ticket:
    repo = _init_repo(tmp_path / "repo")
    ledger = TicketLedger(tmp_path / "ledger")

    async def _planner(*_args: Any) -> list[TicketDraft]:
        return [TicketDraft(title="Part", goal="Write x.py", metadata=metadata)]

    router = SuperAgentRouter(repo_path=repo, ledger=ledger, planner_fn=_planner)
    route = await router.route_input("Part of a split")

    async def _worker(ctx: TicketExecutionContext) -> WorkerExecutionResult:
        (ctx.worktree_path / "x.py").write_text("X = 1\n", encoding="utf-8")
        return WorkerExecutionResult(success=True, summary="wrote x.py")

    dispatcher = SuperAgentDispatcher(
        repo_path=repo,
        ledger=ledger,
        worker_fn=_worker,
        verifier_fn=verifier,
        verify_command="python -m unittest discover -s tests",
        sandbox_factory=lambda _cfg: sb,
        worktree_root=tmp_path / "wts",
        auto_integrate=False,
    )
    await dispatcher.run_until_idle(parent_input_id=route.project_input.input_id)
    return ledger.list_tickets()[0]


@pytest.mark.asyncio
async def test_a_ticket_check_command_replaces_the_folder_check(tmp_path: Path) -> None:
    sb = _RecordingSandbox(exit_code=0)
    called: list[str] = []

    async def _verifier(*_args: Any) -> TicketVerificationResult:
        called.append("verifier")
        return TicketVerificationResult(passed=False, summary="folder check", reason="x")

    ticket = await _dispatch_one_with_metadata(
        tmp_path, {CHECK_COMMAND_KEY: "python -m unittest tests.test_x"}, sb, _verifier
    )
    assert ticket.state == TicketState.READY_FOR_REVIEW
    assert sb.exec_commands == ["python -m unittest tests.test_x"]
    assert called == []
    assert ticket.metadata["verification_reason"] == "verified"
    # The part's check still runs isolated, like the folder's.
    assert sb.started_configs[0].network_enabled is False


@pytest.mark.asyncio
async def test_an_empty_ticket_check_command_hands_the_part_over_unchecked(
    tmp_path: Path,
) -> None:
    sb = _RecordingSandbox(exit_code=1)
    ticket = await _dispatch_one_with_metadata(tmp_path, {CHECK_COMMAND_KEY: ""}, sb)
    assert ticket.state == TicketState.READY_FOR_REVIEW
    assert is_unverified(ticket)
    assert ticket.verification_summary == PART_UNCHECKED_SUMMARY
    assert sb.exec_commands == []
    assert ticket.attempts == 1


@pytest.mark.asyncio
async def test_without_a_ticket_check_command_the_folder_check_runs(tmp_path: Path) -> None:
    sb = _RecordingSandbox(exit_code=0)
    ticket = await _dispatch_one_with_metadata(tmp_path, {}, sb)
    assert ticket.state == TicketState.READY_FOR_REVIEW
    assert sb.exec_commands == ["python -m unittest discover -s tests"]


@pytest.mark.asyncio
@pytest.mark.parametrize("kind", [TicketKind.INVESTIGATE, TicketKind.REVIEW])
async def test_an_answer_thread_records_that_refusals_stopped_it(
    tmp_path: Path, kind: TicketKind
) -> None:
    repo = _init_repo(tmp_path / "repo")
    ledger = TicketLedger(tmp_path / "ledger")

    async def _planner(*_args: Any) -> list[TicketDraft]:
        return [TicketDraft(title="Look", goal="Explain shared.py", kind=kind)]

    router = SuperAgentRouter(repo_path=repo, ledger=ledger, planner_fn=_planner)
    route = await router.route_input("Explain shared.py")

    async def _stopped(_ctx: TicketExecutionContext) -> WorkerExecutionResult:
        return WorkerExecutionResult(
            success=False,
            error="Stopped after 3 refused actions in a row.",
            metadata={"stopped_on_refusals": True},
        )

    dispatcher = SuperAgentDispatcher(
        repo_path=repo, ledger=ledger, worker_fn=_stopped, worktree_root=tmp_path / "wts"
    )
    await dispatcher.run_until_idle(parent_input_id=route.project_input.input_id)

    stopped = ledger.get_ticket(route.admitted_ids[0])
    assert stopped.state == TicketState.FAILED
    assert stopped.metadata["stopped_on_refusals"] is True
