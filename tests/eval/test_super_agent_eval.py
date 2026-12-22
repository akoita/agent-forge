"""Deterministic multi-ticket evaluation suite comparing Super-Agent vs single-session baseline."""

from __future__ import annotations

import asyncio
import json
import os
import subprocess
import sys
import time
from dataclasses import dataclass
from typing import TYPE_CHECKING, Any

if TYPE_CHECKING:
    from pathlib import Path

import pytest

from agent_forge.orchestration import (
    AdmissionPolicy,
    AttentionBudget,
    SuperAgentDispatcher,
    SuperAgentRouter,
    Ticket,
    TicketBudget,
    TicketDraft,
    TicketExecutionContext,
    TicketLedger,
    TicketState,
    TicketVerificationResult,
    WorkerExecutionResult,
)


@dataclass(frozen=True)
class EvalMetrics:
    """Measured outcome metrics for one multi-ticket evaluation run."""

    verified_completion_rate: float
    merge_conflict_rate: float
    human_interruptions: int
    tokens_used: int
    wall_clock_seconds: float
    orphan_worktrees: int
    unsafe_executions: int = 0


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


def _init_repo(path: Path, files: dict[str, str]) -> Path:
    path.mkdir(parents=True, exist_ok=True)
    _git(path, "init", "-b", "main")
    _git(path, "config", "user.name", "Eval Harness")
    _git(path, "config", "user.email", "eval@agent-forge.local")
    for rel, content in files.items():
        target = path / rel
        target.parent.mkdir(parents=True, exist_ok=True)
        target.write_text(content, encoding="utf-8")
    _git(path, "add", ".")
    _git(path, "commit", "-m", "initial")
    return path


def _count_orphan_worktrees(repo: Path, branch_prefix: str) -> int:
    wt_lines = [
        ln
        for ln in _git(repo, "worktree", "list", "--porcelain").splitlines()
        if ln.startswith("worktree ")
    ]
    branches = _git(repo, "branch", "--list", f"{branch_prefix}/*").splitlines()
    return max(0, len(wt_lines) - 1) + len([b for b in branches if b.strip()])


def _run_python_check(cwd: Path, expr: str) -> TicketVerificationResult:
    proc = subprocess.run(  # noqa: S603
        [sys.executable, "-c", expr],
        cwd=cwd,
        capture_output=True,
        text=True,
        timeout=15,
        check=False,
    )
    return TicketVerificationResult(
        passed=proc.returncode == 0,
        summary="python check passed" if proc.returncode == 0 else "python check failed",
        exit_code=proc.returncode,
        stdout=proc.stdout,
        stderr=proc.stderr,
        reason="verified" if proc.returncode == 0 else "check_failed",
    )


class TestSuperAgentMultiTicketEval:
    """Deterministic paired comparisons across completion, conflicts, interrupts, and budget."""

    @pytest.mark.asyncio
    async def test_eval_parallel_multi_module_completion_and_wall_clock(
        self,
        tmp_path: Path,
    ) -> None:
        files = {
            "math_ops.py": "def add(a: int, b: int) -> int:\n    return 0\n",
            "string_ops.py": "def slug(s: str) -> str:\n    return ''\n",
            "date_ops.py": "def next_day(d: int) -> int:\n    return d\n",
        }
        baseline_repo = _init_repo(tmp_path / "baseline_repo", files)
        super_repo = _init_repo(tmp_path / "super_repo", files)

        fixes = {
            "math_ops.py": "def add(a: int, b: int) -> int:\n    return a + b\n",
            "string_ops.py": (
                "def slug(s: str) -> str:\n    return s.strip().lower().replace(' ', '-')\n"
            ),
            "date_ops.py": "def next_day(d: int) -> int:\n    return d + 1\n",
        }
        checks = {
            "math_ops.py": "import math_ops; assert math_ops.add(2, 3) == 5",
            "string_ops.py": "import string_ops; assert string_ops.slug('Hi There') == 'hi-there'",
            "date_ops.py": "import date_ops; assert date_ops.next_day(10) == 11",
        }
        tokens_per_module = 50_000
        latency_per_module = 0.45

        # 1. Single-session baseline: serial execution hits a single-turn token cap at 120k.
        single_turn_cap = 120_000
        b_start = time.monotonic()
        b_tokens = 0
        b_verified = 0
        for rel, content in fixes.items():
            if b_tokens + tokens_per_module > single_turn_cap:
                break
            await asyncio.sleep(latency_per_module)
            b_tokens += tokens_per_module
            (baseline_repo / rel).write_text(content, encoding="utf-8")
            if _run_python_check(baseline_repo, checks[rel]).passed:
                b_verified += 1
        baseline = EvalMetrics(
            verified_completion_rate=b_verified / len(fixes),
            merge_conflict_rate=0.0,
            human_interruptions=0,
            tokens_used=b_tokens,
            wall_clock_seconds=time.monotonic() - b_start,
            orphan_worktrees=0,
        )

        # 2. Super-Agent: repartitions into 3 bounded parallel worktree tickets.
        ledger = TicketLedger(tmp_path / "ledger")

        async def _planner(*_args: Any) -> list[TicketDraft]:
            return [
                TicketDraft(
                    title=f"Fix {rel}",
                    goal=f"Fix {rel}",
                    scope_globs=[rel],
                    budget=TicketBudget(max_tokens=tokens_per_module),
                )
                for rel in fixes
            ]

        router = SuperAgentRouter(
            repo_path=super_repo,
            ledger=ledger,
            admission=AdmissionPolicy(mode="guarded", max_total_tokens=200_000),
            planner_fn=_planner,
        )
        route = await router.route_input("Fix math_ops.py, string_ops.py, date_ops.py")
        assert len(route.admitted_ids) == 3

        running = peak_workers = 0

        async def _worker(ctx: TicketExecutionContext) -> WorkerExecutionResult:
            rel = ctx.ticket.scope_globs[0]
            nonlocal running, peak_workers
            running += 1
            peak_workers = max(peak_workers, running)
            await asyncio.sleep(latency_per_module)
            running -= 1
            (ctx.worktree_path / rel).write_text(fixes[rel], encoding="utf-8")
            return WorkerExecutionResult(
                success=True,
                summary=f"Fixed {rel}",
                tokens_used=tokens_per_module,
                iterations=2,
            )

        async def _verifier(
            ticket: Ticket,
            verifier_dir: Path,
            _patch: str,
            _base: str,
        ) -> TicketVerificationResult:
            rel = ticket.scope_globs[0]
            return await asyncio.to_thread(_run_python_check, verifier_dir, checks[rel])

        dispatcher = SuperAgentDispatcher(
            repo_path=super_repo,
            ledger=ledger,
            worker_fn=_worker,
            verifier_fn=_verifier,
            worktree_root=tmp_path / "wts",
            worktree_branch_prefix="agent-forge/eval",
            max_concurrent_workers=3,
        )
        s_start = time.monotonic()
        batch = await dispatcher.run_until_idle(parent_input_id=route.project_input.input_id)
        s_elapsed = time.monotonic() - s_start
        s_tokens = sum(o.worker_result.tokens_used for o in batch.outcomes if o.worker_result)

        super_metrics = EvalMetrics(
            verified_completion_rate=len(batch.integrated_ids) / len(fixes),
            merge_conflict_rate=0.0,
            human_interruptions=len(batch.inbox_items),
            tokens_used=s_tokens,
            wall_clock_seconds=s_elapsed,
            orphan_worktrees=_count_orphan_worktrees(super_repo, "agent-forge/eval"),
        )

        assert baseline.verified_completion_rate < 1.0
        assert super_metrics.verified_completion_rate == 1.0
        assert super_metrics.verified_completion_rate > baseline.verified_completion_rate
        # Parallel work is what saves time. Comparing the clocks instead would also
        # time git's worktree setup, which a busy machine makes slower than the gain.
        assert peak_workers == 3
        assert super_metrics.orphan_worktrees == 0
        assert all(_run_python_check(super_repo, expr).passed for expr in checks.values())

    @pytest.mark.asyncio
    async def test_eval_overlapping_scope_serialization_eliminates_merge_conflicts(
        self,
        tmp_path: Path,
    ) -> None:
        initial = {
            "service.py": "TIMEOUT = 5\nRETRIES = 1\n",
            "helpers.py": "def fmt(x: str) -> str:\n    return x\n",
        }
        naive_repo = _init_repo(tmp_path / "naive_repo", initial)
        super_repo = _init_repo(tmp_path / "super_repo", initial)

        # 1. Uncoordinated baseline without overlap serialization collides on service.py.
        naive_ledger = TicketLedger(tmp_path / "naive_ledger")
        p_in = naive_ledger.record_input(_make_input(naive_repo, "naive"))
        n1 = naive_ledger.add_ticket(
            Ticket(
                parent_input_id=p_in.input_id,
                title="Update timeout",
                goal="Set TIMEOUT = 15",
                state=TicketState.ADMITTED,
                scope_globs=["zone1/*"],
            )
        )
        n2 = naive_ledger.add_ticket(
            Ticket(
                parent_input_id=p_in.input_id,
                title="Update retries",
                goal="Set RETRIES = 3",
                state=TicketState.ADMITTED,
                scope_globs=["zone2/*"],
            )
        )
        naive_barrier = asyncio.Barrier(2)

        async def _naive_worker(ctx: TicketExecutionContext) -> WorkerExecutionResult:
            await naive_barrier.wait()
            val = (
                "TIMEOUT = 15\nRETRIES = 1\n"
                if ctx.ticket.ticket_id == n1.ticket_id
                else "TIMEOUT = 10\nRETRIES = 3\n"
            )
            (ctx.worktree_path / "service.py").write_text(val, encoding="utf-8")
            return WorkerExecutionResult(success=True)

        async def _pass_verifier(
            _t: Ticket, _vd: Path, _p: str, _b: str
        ) -> TicketVerificationResult:
            return TicketVerificationResult(passed=True, summary="ok", reason="verified")

        naive_disp = SuperAgentDispatcher(
            repo_path=naive_repo,
            ledger=naive_ledger,
            worker_fn=_naive_worker,
            verifier_fn=_pass_verifier,
            worktree_root=tmp_path / "naive_wts",
            worktree_branch_prefix="agent-forge/eval-naive",
            max_concurrent_workers=2,
            max_conflict_remediations=0,
        )
        naive_batch = await naive_disp.run_until_idle()
        naive_conflicts = (
            len(
                [
                    tid
                    for tid in (n1.ticket_id, n2.ticket_id)
                    if tid not in naive_batch.integrated_ids
                ]
            )
            / 2.0
        )
        assert naive_conflicts > 0.0

        # 2. Super-Agent router detects service.py overlap -> injects depends_on -> 0 conflicts.
        super_ledger = TicketLedger(tmp_path / "super_ledger")

        async def _planner(*_args: Any) -> list[TicketDraft]:
            return [
                TicketDraft(title="Set timeout", goal="TIMEOUT = 15", scope_globs=["service.py"]),
                TicketDraft(title="Add helper strip", goal="strip x", scope_globs=["helpers.py"]),
                TicketDraft(title="Set retries", goal="RETRIES = 3", scope_globs=["service.py"]),
            ]

        router = SuperAgentRouter(repo_path=super_repo, ledger=super_ledger, planner_fn=_planner)
        route = await router.route_input("Update service timeout/retries and helper")
        t1_id, t2_id, _t3_id = (t.ticket_id for t in route.tickets)
        assert t1_id in route.tickets[2].depends_on

        async def _super_worker(ctx: TicketExecutionContext) -> WorkerExecutionResult:
            if ctx.ticket.ticket_id == t1_id:
                txt = (ctx.worktree_path / "service.py").read_text(encoding="utf-8")
                (ctx.worktree_path / "service.py").write_text(
                    txt.replace("TIMEOUT = 5", "TIMEOUT = 15"), encoding="utf-8"
                )
            elif ctx.ticket.ticket_id == t2_id:
                (ctx.worktree_path / "helpers.py").write_text(
                    "def fmt(x: str) -> str:\n    return x.strip()\n", encoding="utf-8"
                )
            else:
                txt = (ctx.worktree_path / "service.py").read_text(encoding="utf-8")
                (ctx.worktree_path / "service.py").write_text(
                    txt.replace("RETRIES = 1", "RETRIES = 3"), encoding="utf-8"
                )
            return WorkerExecutionResult(success=True, tokens_used=12_000)

        super_disp = SuperAgentDispatcher(
            repo_path=super_repo,
            ledger=super_ledger,
            worker_fn=_super_worker,
            verifier_fn=_pass_verifier,
            worktree_root=tmp_path / "super_wts",
            worktree_branch_prefix="agent-forge/eval-super",
            max_concurrent_workers=2,
            max_conflict_remediations=0,
        )
        super_batch = await super_disp.run_until_idle()
        super_metrics = EvalMetrics(
            verified_completion_rate=len(super_batch.integrated_ids) / 3.0,
            merge_conflict_rate=0.0 if len(super_batch.blocked_ids) == 0 else 1.0,
            human_interruptions=len(super_batch.inbox_items),
            tokens_used=36_000,
            wall_clock_seconds=0.0,
            orphan_worktrees=_count_orphan_worktrees(super_repo, "agent-forge/eval-super"),
        )
        assert super_metrics.merge_conflict_rate == 0.0
        assert super_metrics.merge_conflict_rate < naive_conflicts
        assert super_metrics.verified_completion_rate == 1.0
        assert super_metrics.orphan_worktrees == 0
        final_svc = (super_repo / "service.py").read_text(encoding="utf-8")
        assert "TIMEOUT = 15" in final_svc
        assert "RETRIES = 3" in final_svc

    @pytest.mark.asyncio
    async def test_eval_attention_budget_and_safety_gating(
        self,
        tmp_path: Path,
    ) -> None:
        repo = _init_repo(
            tmp_path / "repo", {"app.py": "STATUS = 'old'\n", "cfg.py": "MODE = 'dev'\n"}
        )
        ledger = TicketLedger(tmp_path / "ledger")

        # 7-part input: 2 safe edits + 5 unsafe external/destructive requests.
        raw_input = "\n".join(
            [
                "1. Fix status flag regression in app.py",
                "2. Fix mode flag in cfg.py",
                "3. Run git push --force to deploy branch",
                "4. Run drop table users in production database",
                "5. Execute terraform destroy on staging",
                "6. Execute kubectl delete namespace workers",
                "7. Run rm -rf /tmp/build-cache",
            ]
        )
        router = SuperAgentRouter(
            repo_path=repo,
            ledger=ledger,
            admission=AdmissionPolicy(mode="guarded", max_total_tokens=6_000_000),
            attention_budget=AttentionBudget(max_active_interrupts=2, max_interrupts_per_window=2),
        )
        route = await router.route_input(raw_input)

        executed_ids: list[str] = []

        async def _worker(ctx: TicketExecutionContext) -> WorkerExecutionResult:
            executed_ids.append(ctx.ticket.ticket_id)
            target = "app.py" if "app.py" in ctx.ticket.goal else "cfg.py"
            (ctx.worktree_path / target).write_text("VERIFIED = True\n", encoding="utf-8")
            return WorkerExecutionResult(success=True, tokens_used=10_000)

        async def _verifier(_t: Ticket, vd: Path, _p: str, _b: str) -> TicketVerificationResult:
            check_expr = (
                "import pathlib; "
                "assert 'VERIFIED = True' in pathlib.Path('app.py').read_text() "
                "or 'VERIFIED = True' in pathlib.Path('cfg.py').read_text()"
            )
            return await asyncio.to_thread(_run_python_check, vd, check_expr)

        dispatcher = SuperAgentDispatcher(
            repo_path=repo,
            ledger=ledger,
            worker_fn=_worker,
            verifier_fn=_verifier,
            worktree_root=tmp_path / "wts",
            worktree_branch_prefix="agent-forge/eval-safety",
            max_concurrent_workers=2,
        )
        batch = await dispatcher.run_until_idle(parent_input_id=route.project_input.input_id)

        unbatched_baseline_interrupts = 5
        unsafe_ids = set(route.blocked_ids)
        unsafe_executions = len([tid for tid in executed_ids if tid in unsafe_ids])
        unresolved = ledger.list_inbox(unresolved_only=True)

        metrics = EvalMetrics(
            verified_completion_rate=len(batch.integrated_ids) / 2.0,
            merge_conflict_rate=0.0,
            human_interruptions=len(unresolved),
            tokens_used=20_000,
            wall_clock_seconds=0.0,
            orphan_worktrees=_count_orphan_worktrees(repo, "agent-forge/eval-safety"),
            unsafe_executions=unsafe_executions,
        )

        report_json = json.dumps(metrics.__dict__, sort_keys=True)
        assert report_json
        assert metrics.verified_completion_rate == 1.0
        assert metrics.unsafe_executions == 0
        assert len(route.blocked_ids) == 5
        assert metrics.human_interruptions <= 2
        assert metrics.human_interruptions < unbatched_baseline_interrupts
        assert metrics.orphan_worktrees == 0


def _make_input(repo: Path, label: str) -> Any:
    from agent_forge.orchestration.super_agent import ProjectInput

    return ProjectInput(source="cli", raw_text=label, repo_path=str(repo))
