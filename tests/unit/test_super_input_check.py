"""Per-ticket checks and the whole check on the merged result (#545)."""

from __future__ import annotations

import os
import shlex
import subprocess
import sys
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
    WorkerExecutionResult,
)
from agent_forge.orchestration.super_agent_dispatcher import CHECK_COMMAND_KEY, INPUT_CHECK_KEY
from agent_forge.orchestration.super_planner import (
    SPLIT_MERGED_KEY,
    merge_drafts,
    parse_planner_output,
    split_needs_one_ticket,
)
from agent_forge.sandbox.base import ExecResult, Sandbox, SandboxConfig

if TYPE_CHECKING:
    from pathlib import Path

MODULES = ("alpha", "beta", "gamma")
PY = shlex.quote(sys.executable)
WHOLE_CHECK = f"{PY} -c 'import alpha, beta, gamma; assert alpha.V == beta.V == gamma.V == 1'"


def _part_check(module: str) -> str:
    return f"{PY} -c 'import {module}; assert {module}.V == 1'"


def _git(cwd: Path, *args: str) -> None:
    env = {
        "PATH": os.environ.get("PATH", os.defpath),
        "GIT_CONFIG_NOSYSTEM": "1",
        "GIT_CONFIG_GLOBAL": os.devnull,
    }
    subprocess.run(  # noqa: S603
        ["git", "-c", f"core.hooksPath={os.devnull}", *args],  # noqa: S607
        cwd=cwd,
        env=env,
        check=True,
        capture_output=True,
        timeout=15,
    )


def _repo(path: Path) -> Path:
    path.mkdir(parents=True)
    _git(path, "init", "-b", "main")
    _git(path, "config", "user.name", "Test")
    _git(path, "config", "user.email", "test@example.com")
    for module in MODULES:
        (path / f"{module}.py").write_text("V = 0\n", encoding="utf-8")
    _git(path, "add", ".")
    _git(path, "commit", "-m", "initial")
    return path


class _LocalSandbox(Sandbox):
    """Runs each command for real in the checkout it was started on."""

    def __init__(self) -> None:
        self.root = ""
        self.commands: list[str] = []

    async def start(self, repo_path: str, config: SandboxConfig | None = None) -> None:
        del config
        self.root = repo_path

    async def stop(self) -> None:
        self.root = ""

    async def is_alive(self) -> bool:
        return bool(self.root)

    async def read_file(self, path: str) -> str:
        raise FileNotFoundError(path)

    async def write_file(self, path: str, content: str) -> None:
        del path, content

    async def exec(self, command: str, *, timeout_seconds: int = 30) -> ExecResult:
        self.commands.append(command)
        proc = subprocess.run(  # noqa: S602 — test double for the sandbox
            command,
            shell=True,
            cwd=self.root,
            capture_output=True,
            text=True,
            timeout=timeout_seconds,
            check=False,
        )
        return ExecResult(exit_code=proc.returncode, stdout=proc.stdout, stderr=proc.stderr)


def _draft(module: str, *, check: bool = True) -> TicketDraft:
    return TicketDraft(
        title=f"Fix {module}",
        goal=f"Set V to 1 in {module}.py",
        kind=TicketKind.FIX,
        scope_globs=[f"{module}.py"],
        metadata={CHECK_COMMAND_KEY: _part_check(module)} if check else {},
    )


async def _fixing_worker(ctx: TicketExecutionContext) -> WorkerExecutionResult:
    """Fix every module the ticket's goal names, like a worker that did its part."""
    for module in MODULES:
        if f"{module}.py" in ctx.ticket.goal:
            (ctx.worktree_path / f"{module}.py").write_text("V = 1\n", encoding="utf-8")
    return WorkerExecutionResult(success=True, summary="fixed")


async def _run(
    tmp_path: Path,
    drafts: list[TicketDraft],
    *,
    worker: Any = _fixing_worker,
) -> tuple[Any, TicketLedger, list[_LocalSandbox], Path]:
    repo = _repo(tmp_path / "repo")
    ledger = TicketLedger(tmp_path / "ledger")

    async def _planner(*_args: Any) -> list[TicketDraft]:
        return drafts

    router = SuperAgentRouter(
        repo_path=repo, ledger=ledger, planner_fn=_planner, verify_command=WHOLE_CHECK
    )
    route = await router.route_input("Fix alpha, beta and gamma")
    sandboxes: list[_LocalSandbox] = []

    def _factory(_cfg: SandboxConfig) -> Sandbox:
        sandboxes.append(_LocalSandbox())
        return sandboxes[-1]

    dispatcher = SuperAgentDispatcher(
        repo_path=repo,
        ledger=ledger,
        worker_fn=worker,
        verify_command=WHOLE_CHECK,
        sandbox_factory=_factory,
        worktree_root=tmp_path / "wts",
        auto_integrate=True,
        max_verification_retries=0,
    )
    batch = await dispatcher.run_until_idle(parent_input_id=route.project_input.input_id)
    return batch, ledger, sandboxes, repo


@pytest.mark.asyncio
async def test_three_independent_parts_end_verified_without_inbox_items(tmp_path: Path) -> None:
    batch, ledger, sandboxes, repo = await _run(tmp_path, [_draft(m) for m in MODULES])

    tickets = ledger.list_tickets()
    assert len(tickets) == 3
    assert {t.state for t in tickets} == {TicketState.INTEGRATED}
    assert batch.inbox_items == ()
    assert batch.input_check is not None
    assert batch.input_check["passed"] is True
    commands = [c for sb in sandboxes for c in sb.commands]
    # Each part ran its own check, then the whole check ran once on the merged result.
    assert sorted(commands[:3]) == sorted(_part_check(m) for m in MODULES)
    assert commands[3:] == [WHOLE_CHECK]
    assert all((repo / f"{m}.py").read_text() == "V = 1\n" for m in MODULES)


@pytest.mark.asyncio
async def test_a_failing_whole_check_goes_to_the_inbox(tmp_path: Path) -> None:
    # The gamma ticket leaves gamma.py as it is, and its own check is too weak to notice.
    weak = TicketDraft(
        title="Tidy gamma",
        goal="Add a comment to the gamma module",
        kind=TicketKind.FIX,
        scope_globs=["gamma.py"],
        metadata={CHECK_COMMAND_KEY: f"{PY} -c 'import gamma'"},
    )

    async def _worker(ctx: TicketExecutionContext) -> WorkerExecutionResult:
        if ctx.ticket.title == "Tidy gamma":
            (ctx.worktree_path / "gamma.py").write_text("# gamma\nV = 0\n", encoding="utf-8")
            return WorkerExecutionResult(success=True, summary="tidied")
        return await _fixing_worker(ctx)

    batch, ledger, _sandboxes, _repo_path = await _run(
        tmp_path, [_draft("alpha"), _draft("beta"), weak], worker=_worker
    )

    assert batch.input_check is not None
    assert batch.input_check["passed"] is False
    (item,) = [i for i in batch.inbox_items if i.kind == "input_check"]
    assert len(item.ticket_ids) == 3
    assert "AssertionError" in item.detail
    stored = ledger.get_input(ledger.list_tickets()[0].parent_input_id).metadata
    assert stored[INPUT_CHECK_KEY]["passed"] is False


@pytest.mark.asyncio
async def test_a_split_without_part_checks_becomes_one_ticket(tmp_path: Path) -> None:
    batch, ledger, sandboxes, _repo_path = await _run(
        tmp_path, [_draft(m, check=False) for m in MODULES]
    )

    (ticket,) = ledger.list_tickets()
    assert ticket.state == TicketState.INTEGRATED
    assert all(f"{m}.py" in ticket.goal for m in MODULES)
    assert batch.inbox_items == ()
    record = ledger.get_input(ticket.parent_input_id).metadata["planner"]
    assert record[SPLIT_MERGED_KEY] == 3
    # One ticket checked with the folder's check: no second whole check.
    assert [c for sb in sandboxes for c in sb.commands] == [WHOLE_CHECK]
    assert batch.input_check is None


def test_split_needs_one_ticket_only_when_no_merge_order_can_pass() -> None:
    a, b = _draft("alpha", check=False), _draft("beta", check=False)
    assert split_needs_one_ticket([a, b])
    # b runs after a merged, so the whole check can pass on b.
    chained = b.model_copy(update={"depends_on_indices": [0]})
    assert not split_needs_one_ticket([_draft("alpha"), chained])
    assert split_needs_one_ticket([a, chained])
    assert not split_needs_one_ticket([_draft("alpha"), _draft("beta")])
    research = TicketDraft(title="Read", goal="Read docs", kind=TicketKind.RESEARCH)
    assert not split_needs_one_ticket([a, research])


def test_merge_drafts_keeps_every_goal_and_the_widest_scope() -> None:
    merged = merge_drafts([_draft(m, check=False) for m in MODULES])
    assert merged.kind == TicketKind.FIX
    assert merged.scope_globs == [f"{m}.py" for m in MODULES]
    assert CHECK_COMMAND_KEY not in merged.metadata
    assert merged.budget.max_iterations == 3 * _draft("alpha").budget.max_iterations


def test_the_planner_reads_a_check_command_per_ticket() -> None:
    plan = (
        '{"tickets": [{"title": "a", "goal": "fix a", "check_command": " pytest tests/a "},'
        ' {"title": "b", "goal": "fix b"}]}'
    )
    first, second = parse_planner_output(plan, max_tickets=3)
    assert first.metadata == {CHECK_COMMAND_KEY: "pytest tests/a"}
    assert second.metadata == {}
