"""A project's first full check gets the time it needs, and a timeout loses no work."""

from __future__ import annotations

import asyncio
import subprocess
from types import SimpleNamespace
from typing import TYPE_CHECKING, Any

import pytest

from agent_forge.agent.runner import build_sandbox_config
from agent_forge.config import ForgeConfig, load_config
from agent_forge.orchestration.super_agent import (
    SuperAgentRouter,
    Ticket,
    TicketDraft,
    TicketLedger,
    TicketState,
)
from agent_forge.orchestration.super_agent_dispatcher import (
    SuperAgentDispatcher,
    TicketExecutionContext,
    WorkerExecutionResult,
    is_unverified,
)
from agent_forge.orchestration.super_agent_work import (
    _isolated_sandbox_config,
    _run_check,
    _worker_scope,
    check_timed_out,
)
from agent_forge.sandbox import limits
from agent_forge.sandbox.base import ExecResult, SandboxConfig
from agent_forge.sandbox.docker import DockerSandbox
from agent_forge.tools.run_shell import RunShellTool

if TYPE_CHECKING:
    from pathlib import Path


class _Sandbox:
    """Runs nothing: takes *seconds*, then answers, or is stopped at the limit."""

    def __init__(self, *, seconds: float = 0, exit_code: int = 0) -> None:
        self.seconds, self.exit_code = seconds, exit_code
        self.limits: list[int] = []

    async def start(self, _path: str, _config: SandboxConfig) -> None: ...

    async def stop(self) -> None: ...

    async def exec(self, _command: str, *, timeout_seconds: int = 30) -> ExecResult:
        self.limits.append(timeout_seconds)
        try:
            await asyncio.wait_for(asyncio.sleep(self.seconds), timeout_seconds)
        except TimeoutError:
            return ExecResult(exit_code=124, stdout="", stderr="Command timed out")
        return ExecResult(exit_code=self.exit_code, stdout="", stderr="")


async def _run_thread(tmp_path: Path, sandbox: _Sandbox) -> tuple[Any, Ticket, Path, int]:
    repo = tmp_path / "repo"
    repo.mkdir()
    for args in (
        ["init", "-q"],
        ["config", "user.email", "t@example.com"],
        ["config", "user.name", "T"],
        ["commit", "-q", "--allow-empty", "-m", "base"],
    ):
        subprocess.run(["git", *args], cwd=repo, check=True)  # noqa: S603, S607
    ledger = TicketLedger(tmp_path / "ledger")
    runs = 0

    async def _planner(*_args: Any) -> list[TicketDraft]:
        return [TicketDraft(title="Add x", goal="Write x.py")]

    async def _worker(ctx: TicketExecutionContext) -> WorkerExecutionResult:
        nonlocal runs
        runs += 1
        (ctx.worktree_path / "x.py").write_text("X = 1\n", encoding="utf-8")
        return WorkerExecutionResult(success=True, summary="wrote x.py")

    await SuperAgentRouter(repo_path=repo, ledger=ledger, planner_fn=_planner).route_input("Add x")
    dispatcher = SuperAgentDispatcher(
        repo_path=repo,
        ledger=ledger,
        worker_fn=_worker,
        verify_command="./check",
        sandbox_config=SandboxConfig(timeout_seconds=1, check_timeout_seconds=1),
        sandbox_factory=lambda _cfg: sandbox,  # type: ignore[arg-type,return-value]
        worktree_root=tmp_path / "wts",
        max_verification_retries=1,
    )
    batch = await dispatcher.run_until_idle()
    return batch, ledger.list_tickets()[0], repo, runs


async def test_a_check_stopped_at_its_limit_keeps_the_work_unchecked(tmp_path: Path) -> None:
    batch, ticket, repo, runs = await _run_thread(tmp_path, _Sandbox(seconds=30))

    assert ticket.state == TicketState.READY_FOR_REVIEW
    assert runs == 1  # doing the same work again would not make the check faster
    assert is_unverified(ticket)
    assert check_timed_out(ticket)
    assert "did not finish in 1 second " in ticket.verification_summary
    # The commit is there to review or to open a pull request from.
    shown = subprocess.run(  # noqa: S603
        ["git", "show", f"{ticket.branch}:x.py"],  # noqa: S607
        cwd=repo,
        check=True,
        capture_output=True,
    )
    assert shown.stdout == b"X = 1\n"
    # Nothing nobody checked lands by itself.
    assert batch.integrated_ids == ()
    assert not (repo / "x.py").exists()


async def test_a_command_that_exits_124_by_itself_still_fails_the_check(tmp_path: Path) -> None:
    _batch, ticket, _repo, runs = await _run_thread(tmp_path, _Sandbox(exit_code=124))
    assert ticket.state == TicketState.BLOCKED_ON_HUMAN
    assert ticket.metadata["verification_reason"] == "check_failed"
    assert runs == 2


async def test_the_summary_says_the_limit_in_minutes(monkeypatch: pytest.MonkeyPatch) -> None:
    clock = iter([0.0, 1800.0])
    monkeypatch.setattr(
        "agent_forge.orchestration.super_agent_work.time",
        SimpleNamespace(monotonic=lambda: next(clock)),
    )
    result = await _run_check(_Sandbox(exit_code=124), "./check", 1800)  # type: ignore[arg-type]
    assert not result.passed
    assert "did not finish in 30 minutes" in result.summary


def test_checks_get_thirty_minutes_and_other_commands_keep_their_limit() -> None:
    config = build_sandbox_config(ForgeConfig())
    assert config.timeout_seconds == 300
    assert config.check_timeout_cap_seconds == 1800
    # A thread's worker and its check share the limit: both may run the full check.
    assert _isolated_sandbox_config(config).timeout_seconds == 1800


def test_a_longer_command_limit_also_applies_to_checks() -> None:
    config = build_sandbox_config(
        ForgeConfig.model_validate({"sandbox": {"timeout_seconds": 4000}})
    )
    assert config.check_timeout_cap_seconds == 4000
    assert SandboxConfig(timeout_seconds=90).check_timeout_cap_seconds == 90


def test_a_worker_may_run_one_command_as_long_as_the_check() -> None:
    sandbox = SimpleNamespace(timeout_cap_seconds=1800)
    limit = RunShellTool().time_limit_seconds
    assert limit({"timeout_seconds": 5000}, sandbox) == 1800  # type: ignore[arg-type]
    assert limit({}, sandbox) == 30  # type: ignore[arg-type]
    scope = _worker_scope(
        is_read_only=False,
        is_investigation=False,
        thread_network="off",
        command_limit_seconds=1800,
    )
    assert "up to 1800 seconds" in scope


@pytest.mark.parametrize(("cpus", "expected"), [(1, 1.0), (2, 1.0), (4, 2.0), (16, 8.0)])
def test_auto_uses_half_of_the_computer(
    cpus: int, expected: float, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(limits, "usable_cpus", lambda: cpus)
    assert build_sandbox_config(ForgeConfig()).cpu_limit == expected
    assert limits.resolve_cpu_limit(3.0) == 3.0
    # A remote machine is not this computer, and its size can cost money.
    assert limits.resolve_cpu_limit("auto", backend="remote") == 1.0


def test_the_cpu_limit_can_be_a_number_or_auto_in_the_environment(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    paths = {"project_path": tmp_path / "none.toml", "user_path": tmp_path / "none.toml"}
    monkeypatch.setenv("AGENT_FORGE_SANDBOX_CPU_LIMIT", "2.5")
    assert load_config(**paths).sandbox.cpu_limit == 2.5
    monkeypatch.setenv("AGENT_FORGE_SANDBOX_CPU_LIMIT", "auto")
    assert load_config(**paths).sandbox.cpu_limit == "auto"
    monkeypatch.setenv("AGENT_FORGE_SANDBOX_CPU_LIMIT", "0")
    with pytest.raises(ValueError, match="cpu_limit"):
        load_config(**paths)


@pytest.mark.parametrize(("engine", "expected"), [(2, 2), (16, 8.0), (None, 8.0)])
def test_docker_is_never_asked_for_more_cpus_than_it_has(
    engine: int | None, expected: float
) -> None:
    sandbox = SimpleNamespace(_client=SimpleNamespace(info=lambda: {"NCPU": engine}))
    assert DockerSandbox._engine_cpus(sandbox, 8.0) == expected  # type: ignore[arg-type]


def test_a_shared_host_keeps_one_cpu_and_the_short_limit() -> None:
    app = pytest.importorskip("agent_forge_cloud.service.app")
    shared = app._for_shared_host(ForgeConfig()).sandbox
    assert (shared.cpu_limit, shared.check_timeout_seconds) == (1.0, 300)
    chosen = ForgeConfig.model_validate({"sandbox": {"cpu_limit": 4, "check_timeout_seconds": 900}})
    kept = app._for_shared_host(chosen).sandbox
    assert (kept.cpu_limit, kept.check_timeout_seconds) == (4, 900)
