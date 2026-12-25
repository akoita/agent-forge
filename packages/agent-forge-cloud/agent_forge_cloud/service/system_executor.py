"""Real agent execution for control-plane system runs (#299).

:class:`SystemRunExecutor` is the production ``executor_fn`` of
:class:`~agent_forge_cloud.service.control_plane.ControlPlaneService`. For each
dispatched run it turns every agent of the deployed revision into a ticket and
runs them with the Super-Agent dispatcher: a real :class:`SubagentTicketWorker`
per agent, in its own worktree and sandbox, and independent verification of
each patch on a clean checkout, in a sandbox with no network. Verified patches
merge into the run's workspace in dependency order.

Each agent gets the model, tools, sandbox, approval mode and budget its
revision declares. A provider key reaches a worker only through a lease the
host secret broker issued for that agent; the host environment is never read
for it. The run stops admitting work once it reaches the revision's token or
cost budget, which is what the tenant's quota reserved, and reports what it
really used so the quota counts real usage.

A dispatch with ``dry_run: true`` still runs the stub simulator, and says so.
"""

from __future__ import annotations

import asyncio
import os
import subprocess
from dataclasses import dataclass, replace
from typing import TYPE_CHECKING, Any

from agent_forge.agent.approvals import ApprovalGate
from agent_forge.config import load_config
from agent_forge.host_git import git_argv
from agent_forge.host_programs import clean_path
from agent_forge.llm.factory import create_provider, provider_kwargs_from_settings
from agent_forge.llm.qualification import is_api_key_required
from agent_forge.orchestration.super_agent import TicketState
from agent_forge.orchestration.super_agent_dispatcher import (
    SubagentTicketWorker,
    SuperAgentDispatcher,
    TicketExecutionContext,
    WorkerExecutionResult,
)
from agent_forge.orchestration.super_agent_work import CHECK_COMMAND_KEY
from agent_forge.sandbox.base import SandboxConfig
from agent_forge_cloud.systems.simulator import (
    SIMULATION_NOTICE,
    _admit_system_tickets,
    _populate_system_ledger,
    build_execution_plan,
    simulate_system,
)

if TYPE_CHECKING:
    from collections.abc import Awaitable, Callable, Mapping
    from pathlib import Path

    from agent_forge.config import ForgeConfig
    from agent_forge.llm.base import LLMProvider
    from agent_forge.orchestration.super_agent import TicketLedger
    from agent_forge.sandbox.base import Sandbox
    from agent_forge.tools.base import ToolRegistry
    from agent_forge_cloud.service.control_plane_store import SystemExecutionRecord
    from agent_forge_cloud.service.secrets_broker import HostSecretBroker, SecretLease
    from agent_forge_cloud.systems.schema import AgentSpec, MultiAgentSystemSpec

    ProviderFactory = Callable[[str, str, str], LLMProvider]
    """``(provider_name, api_key, model) -> LLMProvider``."""
    WorkspaceSeeder = Callable[[SystemExecutionRecord, Path], Awaitable[None]]

_COMPLETED_STATES = frozenset({TicketState.READY_FOR_REVIEW, TicketState.INTEGRATED})
_UNCHECKED_REASONS = frozenset({"unverified", "check_timed_out", "no_verifier", "no_change"})
"""Outcomes nothing checked: they never count as verified."""
_GIT_ENV = {
    "GIT_CONFIG_NOSYSTEM": "1",
    "GIT_TERMINAL_PROMPT": "0",
    "GIT_AUTHOR_NAME": "agent-forge",
    "GIT_AUTHOR_EMAIL": "agent-forge@localhost",
    "GIT_COMMITTER_NAME": "agent-forge",
    "GIT_COMMITTER_EMAIL": "agent-forge@localhost",
}


class SystemExecutionError(RuntimeError):
    """The revision cannot run for real: a missing key lease or an unsupported binding."""


def _git(cwd: Path, *args: str) -> str:
    env = {"PATH": clean_path(), "HOME": str(cwd), **_GIT_ENV}
    proc = subprocess.run(  # noqa: S603
        git_argv("-c", f"core.hooksPath={os.devnull}", *args, cwd=cwd, env=env),
        cwd=cwd,
        env=env,
        capture_output=True,
        text=True,
        check=True,
        timeout=60,
    )
    return proc.stdout.strip()


def ensure_git_workspace(workspace: Path) -> None:
    """Make *workspace* a git repository with at least one commit on ``main``."""
    workspace.mkdir(parents=True, exist_ok=True)
    if not (workspace / ".git").exists():
        _git(workspace, "init", "-q", "-b", "main")
    try:
        _git(workspace, "rev-parse", "--verify", "HEAD")
    except subprocess.CalledProcessError:
        _git(workspace, "add", "-A")
        _git(workspace, "commit", "-q", "--allow-empty", "-m", "Initial workspace")


@dataclass
class UsageMeter:
    """Real tokens and cost a run used, against the budget its revision declares."""

    max_tokens: int
    max_cost_usd: float | None = None
    tokens: int = 0
    cost_usd: float = 0.0

    def add(self, result: WorkerExecutionResult) -> None:
        """Count one worker result, with the weights its own budget used."""
        used = result.metadata.get("budget_tokens", result.tokens_used)
        self.tokens += max(0, int(used))
        self.cost_usd += float(result.metadata.get("cost_usd") or 0.0)

    def exhausted(self, next_tokens: int = 0) -> str:
        """Return why a run with a *next_tokens* budget may not start, or ``""``.

        A run starts only when its whole token budget still fits, so the system
        never spends past the budget its tenant's quota reserved.
        """
        if self.tokens + next_tokens > self.max_tokens:
            return (
                f"System token budget reached: {self.tokens} used, {next_tokens} more "
                f"needed, {self.max_tokens} allowed."
            )
        if self.max_cost_usd is not None and self.cost_usd >= self.max_cost_usd:
            return f"System cost budget reached (${self.cost_usd:.4f} of ${self.max_cost_usd:.4f})."
        return ""


def agent_tool_registry(agent: AgentSpec, base: ToolRegistry) -> ToolRegistry:
    """Return the built-in tools *agent* may use: its ``builtin``/``allow`` lists minus ``deny``.

    Raises:
        SystemExecutionError: The agent binds MCP servers or extensions, which
            the hosted executor does not run yet.
    """
    from agent_forge.tools.base import ToolRegistry

    if agent.tools.mcp_servers or agent.tools.extensions:
        msg = (
            f"Agent '{agent.id}' binds MCP servers or extensions; the hosted executor "
            "runs built-in tools only. Remove them or dispatch with dry_run."
        )
        raise SystemExecutionError(msg)
    wanted = set(agent.tools.builtin) | set(agent.tools.allow_tools)
    denied = set(agent.tools.deny_tools)
    registry = ToolRegistry()
    for definition in base.list_definitions():
        if wanted and definition.name not in wanted:
            continue
        if definition.name in denied:
            continue
        registry.register(base.get(definition.name))
    return registry


def agent_sandbox_config(agent: AgentSpec, base: SandboxConfig | None = None) -> SandboxConfig:
    """Return the sandbox settings *agent* declares, with no host toolchains or secrets."""
    policy = agent.sandbox
    return replace(
        base or SandboxConfig(),
        backend=policy.backend,
        image=policy.image,
        cpu_limit=policy.cpu_limit,
        memory_limit=policy.memory_limit,
        timeout_seconds=policy.timeout_seconds,
        # Workers and checks always start offline; see _isolated_sandbox_config.
        network_enabled=False,
        allowed_egress_domains=[],
        mount_host_toolchains=False,
        env_vars={},
    )


def _default_provider_factory(cfg: ForgeConfig) -> ProviderFactory:
    def _factory(provider_name: str, api_key: str, _model: str) -> LLMProvider:
        kwargs = provider_kwargs_from_settings(provider_name, cfg.providers.get(provider_name))
        return create_provider(provider_name, api_key=api_key, **kwargs)

    return _factory


class SystemRunExecutor:
    """Production ``executor_fn``: run a deployed system's agents for real.

    Args:
        broker: The control plane's host secret broker; provider keys come only
            from its leases.
        config: Agent Forge settings for provider endpoints and agent defaults.
        provider_factory: Builds a provider from ``(name, key, model)``; tests
            pass a scripted one.
        sandbox_factory: Builds sandboxes for workers and checks.
        tools_factory: Returns the built-in tool registry agents choose from.
        react_loop_fn: The agent loop; tests may replace it.
        workspace_seeder: Puts the project into the run's workspace before it
            becomes a repository; the default starts from an empty one.
        max_verification_retries: Retries per agent after a failed check.
    """

    def __init__(
        self,
        *,
        broker: HostSecretBroker,
        config: ForgeConfig | None = None,
        provider_factory: ProviderFactory | None = None,
        sandbox_factory: Callable[[SandboxConfig], Sandbox] | None = None,
        tools_factory: Callable[[], ToolRegistry] | None = None,
        react_loop_fn: Any = None,
        workspace_seeder: WorkspaceSeeder | None = None,
        max_verification_retries: int = 1,
    ) -> None:
        from agent_forge.sandbox.factory import create_sandbox
        from agent_forge.tools import create_default_registry

        self._broker = broker
        self._cfg = config or load_config()
        self._provider_factory = provider_factory or _default_provider_factory(self._cfg)
        self._sandbox_factory = sandbox_factory or create_sandbox
        self._tools_factory = tools_factory or create_default_registry
        self._react_loop_fn = react_loop_fn
        self._workspace_seeder = workspace_seeder
        self._max_verification_retries = max_verification_retries

    def _api_key(
        self, agent: AgentSpec, leases: list[SecretLease], tenant_id: str
    ) -> tuple[str, str]:
        """Return ``(env_name, key)`` for *agent*'s provider, from its brokered lease."""
        provider = agent.model.provider
        prov_cfg = self._cfg.providers.get(provider)
        env_name = prov_cfg.api_key_env if prov_cfg is not None else ""
        base_url = prov_cfg.base_url if prov_cfg is not None else ""
        if not is_api_key_required(self._cfg, provider, base_url=base_url):
            return env_name, ""
        ref = next((r for r in agent.secrets if r.env_var == env_name), None)
        if ref is None:
            msg = (
                f"Agent '{agent.id}' uses provider '{provider}' but declares no secret for "
                f"{env_name}. Add it to the agent's secrets so the broker can lease it."
            )
            raise SystemExecutionError(msg)
        lease = next((ls for ls in leases if ls.secret_name == f"{agent.id}:{ref.name}"), None)
        if lease is None:
            msg = f"No brokered lease for agent '{agent.id}' secret '{ref.name}' ({env_name})."
            raise SystemExecutionError(msg)
        return env_name, self._broker.resolve_on_host(lease.lease_id, tenant_id=tenant_id)

    def _build_workers(
        self,
        spec: MultiAgentSystemSpec,
        rec: SystemExecutionRecord,
        leases: list[SecretLease],
    ) -> dict[str, SubagentTicketWorker]:
        from agent_forge.agent.models import AgentConfig

        base_tools = self._tools_factory()
        workers: dict[str, SubagentTicketWorker] = {}
        for agent in spec.agents:
            _env, api_key = self._api_key(agent, leases, rec.tenant_id)
            model_cfg = agent.model

            def _llm(
                provider: str = model_cfg.provider, key: str = api_key, model: str = model_cfg.model
            ) -> LLMProvider:
                return self._provider_factory(provider, key, model)

            parent = AgentConfig(
                model=model_cfg.model,
                provider=model_cfg.provider,
                temperature=model_cfg.temperature,
                max_iterations=agent.budget.max_iterations,
                max_tokens_per_run=agent.budget.max_tokens,
                max_cost_usd=agent.budget.max_cost_usd,
                max_duration_seconds=agent.budget.max_duration_seconds,
                approval_mode=agent.approvals.mode,
                reasoning_effort=model_cfg.reasoning_effort,
            )
            workers[agent.id] = SubagentTicketWorker(
                parent_config=parent,
                sandbox_config=agent_sandbox_config(agent),
                llm_factory=_llm,
                sandbox_factory=self._sandbox_factory,
                parent_tools=agent_tool_registry(agent, base_tools),
                react_loop_fn=self._react_loop_fn,
            )
        return workers

    def _worker_router(
        self,
        workers: dict[str, SubagentTicketWorker],
        agents: dict[str, AgentSpec],
        meter: UsageMeter,
    ) -> Callable[[TicketExecutionContext], Awaitable[WorkerExecutionResult]]:
        async def _route(ctx: TicketExecutionContext) -> WorkerExecutionResult:
            agent_id = str(ctx.ticket.metadata.get("agent_id") or "")
            stop_reason = meter.exhausted(ctx.ticket.budget.max_tokens)
            if stop_reason:
                return WorkerExecutionResult(success=False, error=stop_reason)
            # A headless run has no one to ask: "prompt" denies destructive steps.
            gated = replace(ctx, approval_gate=ApprovalGate(mode=agents[agent_id].approvals.mode))
            result = await workers[agent_id](gated)
            meter.add(result)
            return result

        return _route

    async def __call__(
        self,
        rec: SystemExecutionRecord,
        spec: MultiAgentSystemSpec,
        workspace: Path,
        leases: list[SecretLease],
        sanitized_env: Mapping[str, str],
    ) -> dict[str, Any]:
        """Run *spec* for *rec* and return the execution report with real usage.

        *sanitized_env* is not passed on: worker and check sandboxes start from
        an empty environment, so no host variable reaches them.
        """
        del sanitized_env
        if rec.dry_run:
            report = await simulate_system(spec, goal=rec.goal, repo_path=workspace, dry_run=True)
            payload = report.to_dict()
            payload["notice"] = SIMULATION_NOTICE
            # No "usage": a simulation keeps counting its reservation, as before.
            return payload

        if self._workspace_seeder is not None and not (workspace / ".git").exists():
            await self._workspace_seeder(rec, workspace)
        await asyncio.to_thread(ensure_git_workspace, workspace)
        base_revision = await asyncio.to_thread(_git, workspace, "rev-parse", "HEAD")

        from agent_forge.orchestration.super_agent import TicketLedger

        ledger = TicketLedger()
        ticket_ids, agents = _populate_system_ledger(spec, ledger, rec.goal, workspace)
        for agent in spec.agents:
            if agent.verify_command:
                ledger.update_ticket_metadata(
                    ticket_ids[agent.id], {CHECK_COMMAND_KEY: agent.verify_command}
                )
        _admit_system_tickets(spec, ledger, agents)

        meter = UsageMeter(
            max_tokens=spec.budgets.max_total_tokens,
            max_cost_usd=spec.budgets.max_total_cost_usd,
        )
        workers = self._build_workers(spec, rec, leases)
        worktree_root = workspace.parent / f"{workspace.name}.worktrees"
        dispatcher = SuperAgentDispatcher(
            repo_path=workspace,
            ledger=ledger,
            worker_fn=self._worker_router(workers, agents, meter),
            max_concurrent_workers=spec.budgets.max_concurrent_agents,
            max_verification_retries=self._max_verification_retries,
            target_branch="main",
            auto_integrate=True,
            # Nobody answers an inbox here: the caller reviews the patch and each step's summary.
            hold_listed_changes=False,
            verify_command=spec.eval_contract.verify_command,
            sandbox_config=agent_sandbox_config(spec.agents[0]),
            sandbox_factory=self._sandbox_factory,
            worktree_root=worktree_root,
            worktree_branch_prefix="agent-forge/system",
        )
        try:
            await asyncio.wait_for(
                dispatcher.run_until_idle(), timeout=spec.budgets.max_wall_clock_seconds
            )
        finally:
            for worker in workers.values():
                await worker.cleanup_active_sandboxes()
            await dispatcher.worktree_manager.cleanup_orphans(remove_branches=True)
        return _report(spec, rec, ledger, ticket_ids, meter, base_revision, workspace)


def _report(
    spec: MultiAgentSystemSpec,
    rec: SystemExecutionRecord,
    ledger: TicketLedger,
    ticket_ids: dict[str, str],
    meter: UsageMeter,
    base_revision: str,
    workspace: Path,
) -> dict[str, Any]:
    steps: list[dict[str, Any]] = []
    verified = 0
    for agent in spec.agents:
        ticket = ledger.get_ticket(ticket_ids[agent.id])
        reason = str(ticket.metadata.get("verification_reason") or "")
        ok = ticket.state in _COMPLETED_STATES and reason not in _UNCHECKED_REASONS
        verified += ok
        steps.append(
            {
                "agent_id": agent.id,
                "role": agent.role,
                "ticket_id": ticket.ticket_id,
                "state": ticket.state.value,
                "verified": ok,
                "outcome": "verified" if ok else "unverified",
                "verification_summary": ticket.verification_summary,
                "reason": ticket.blocked_reason,
            }
        )
    total = len(spec.agents)
    rate = verified / total if total else 0.0
    interrupts = len(ledger.list_inbox(unresolved_only=True))
    contract = spec.eval_contract
    passed = rate >= contract.min_verified_rate and interrupts <= contract.max_human_interrupts
    head = _git(workspace, "rev-parse", "HEAD")
    patch = _git(workspace, "diff", base_revision, head) if head != base_revision else ""
    return {
        "valid": True,
        "simulated": False,
        "outcome": "verified" if passed else "failed",
        "contract_passed": passed,
        "verified_rate": rate,
        "human_interrupts": interrupts,
        "summary": (
            f"System '{spec.metadata.name}' ran {total} agent(s): {verified}/{total} verified, "
            f"{interrupts} inbox item(s); {meter.tokens} tokens, ${meter.cost_usd:.4f}."
        ),
        "plan": build_execution_plan(spec).to_dict(),
        "steps": steps,
        "base_revision": base_revision,
        "head_revision": head,
        "patch": patch,
        "usage": {"tokens": meter.tokens, "cost_usd": round(meter.cost_usd, 6)},
        "execution_id": rec.execution_id,
    }


__all__ = [
    "SystemExecutionError",
    "SystemRunExecutor",
    "UsageMeter",
    "agent_sandbox_config",
    "agent_tool_registry",
    "ensure_git_workspace",
]
