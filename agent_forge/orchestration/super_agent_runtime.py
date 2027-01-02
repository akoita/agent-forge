"""Build a Super-Agent dispatcher with real subagent workers from resolved config.

The CLI (``agent-forge super run``) and the Studio workspace server share this
composition root so both surfaces run admitted tickets the same way.
"""

from __future__ import annotations

from typing import TYPE_CHECKING, Any, Literal

from agent_forge.agent.runner import build_agent_config, build_sandbox_config
from agent_forge.llm.credentials import missing_key_message, resolve_api_key
from agent_forge.llm.factory import create_provider, provider_kwargs_from_settings
from agent_forge.llm.qualification import is_api_key_required
from agent_forge.orchestration.events import EventBus
from agent_forge.orchestration.super_agent import AttentionBudget
from agent_forge.orchestration.super_agent_dispatcher import (
    SubagentTicketWorker,
    SuperAgentDispatcher,
    TicketExecutionContext,
    WorkerExecutionResult,
)

if TYPE_CHECKING:
    from collections.abc import Callable
    from pathlib import Path

    from agent_forge.agent.approvals import ApprovalGate
    from agent_forge.agent.session import SessionStore
    from agent_forge.config import ForgeConfig
    from agent_forge.orchestration.super_agent import TicketLedger


def resolve_worker_api_key(cfg: ForgeConfig, provider_name: str) -> str:
    """Return the API key for *provider_name*, or raise when one is required and missing.

    Raises:
        RuntimeError: The provider needs a key and neither its environment variable
            nor the local key file has one.
    """
    prov_cfg = cfg.providers.get(provider_name)
    env_name = prov_cfg.api_key_env if prov_cfg is not None else ""
    base_url = prov_cfg.base_url if prov_cfg is not None else ""
    api_key = resolve_api_key(env_name).value
    if is_api_key_required(cfg, provider_name, base_url=base_url) and not api_key:
        raise RuntimeError(missing_key_message(provider_name, env_name))
    return api_key


def build_super_dispatcher(
    repo: str | Path,
    ledger: TicketLedger,
    cfg: ForgeConfig,
    *,
    approval_gate: ApprovalGate | None = None,
    max_workers: int | None = None,
    verify_command: str | Callable[[], str] | None = None,
    auto_integrate: bool | None = None,
    merge_strategy: Literal["merge", "rebase"] | None = None,
    target_branch: str | None = None,
    provider_override: str | None = None,
    build_worker: bool = True,
    session_store: SessionStore | None = None,
) -> tuple[SuperAgentDispatcher, EventBus]:
    """Construct a :class:`SuperAgentDispatcher` and its event bus from *cfg*.

    Args:
        repo: Repository the tickets run against.
        ledger: Durable ticket ledger to dispatch from.
        cfg: Resolved Agent Forge configuration.
        approval_gate: Gate for destructive worker actions. ``None`` builds a
            non-interactive gate from ``cfg.super_agent.approval_mode``.
        max_workers: Override for concurrent workers.
        verify_command: Override for the verification command, or a callable
            that returns it when a ticket is checked.
        auto_integrate: Override for automatic integration of verified tickets.
        merge_strategy: Override for the integration merge strategy.
        target_branch: Branch that verified tickets integrate into.
        provider_override: Provider for workers instead of the configured default.
        build_worker: ``False`` builds a dispatcher that only integrates.
        session_store: Where workers save their conversations, so a client can
            show each ticket's steps later. ``None`` keeps them in memory only.

    Returns:
        The dispatcher and the event bus it publishes ticket updates on.

    Raises:
        RuntimeError: Workers need an API key that is not set.
    """
    from pathlib import Path

    from agent_forge.agent.approvals import ApprovalGate
    from agent_forge.agent.permission_levels import WORKSPACE_REVERSIBLE_CATEGORIES
    from agent_forge.sandbox.factory import create_sandbox
    from agent_forge.tools import create_default_registry

    repo_str = str(repo)
    sa = cfg.super_agent
    event_bus = EventBus()

    async def _noop_worker(_ctx: TicketExecutionContext) -> WorkerExecutionResult:
        return WorkerExecutionResult(success=False, error="No worker execution configured")

    worker_fn: Any = _noop_worker
    if build_worker:
        provider_name = provider_override or cfg.agent.default_provider
        api_key = resolve_worker_api_key(cfg, provider_name)
        # All of the provider's settings, not only its address: without them a thread
        # used another API or ignored OpenRouter's data-collection choice.
        llm_kwargs = provider_kwargs_from_settings(provider_name, cfg.providers.get(provider_name))
        agent_cfg = build_agent_config(cfg, provider_name, repo_path=repo_str)
        sb_cfg = build_sandbox_config(cfg, repo_path=repo_str)
        worker_fn = SubagentTicketWorker(
            parent_config=agent_cfg,
            sandbox_config=sb_cfg,
            llm_factory=lambda: create_provider(provider_name, api_key=api_key, **llm_kwargs),
            sandbox_factory=create_sandbox,
            parent_tools=create_default_registry(),
            event_bus=event_bus,
            session_store=session_store,
            thread_network=sa.thread_network,
            repo_root=Path(repo_str),
            context=cfg.context,
        )

    if approval_gate is None:
        mode = sa.approval_mode if isinstance(sa.approval_mode, str) else "auto"
        # Workers delete only in their own worktree, and the diff is reviewed
        # before it reaches the user's files: the rule Auto uses with checkpoints (#754).
        approval_gate = ApprovalGate(mode=mode, allowed_categories=WORKSPACE_REVERSIBLE_CATEGORIES)
    attention = AttentionBudget(
        max_active_interrupts=sa.max_active_interrupts,
        window_seconds=sa.interrupt_window_seconds,
        max_interrupts_per_window=sa.max_interrupts_per_window,
    )
    from agent_forge.orchestration.lanes import lane_policy_for

    dispatcher = SuperAgentDispatcher(
        lanes=lane_policy_for(Path(repo_str).resolve(), enabled=sa.risk_lanes),
        repo_path=repo_str,
        ledger=ledger,
        worker_fn=worker_fn,
        attention_budget=attention,
        event_bus=event_bus,
        approval_gate=approval_gate,
        max_concurrent_workers=max_workers or sa.max_concurrent_workers,
        max_verification_retries=sa.max_verification_retries,
        max_conflict_remediations=sa.max_conflict_remediations,
        merge_strategy=merge_strategy or sa.merge_strategy,
        target_branch=target_branch,
        auto_integrate=sa.auto_integrate if auto_integrate is None else auto_integrate,
        verify_command=verify_command if verify_command is not None else sa.verify_command,
        sandbox_config=build_sandbox_config(cfg, repo_path=repo_str) if build_worker else None,
        verify_rules=cfg.verify,
        worktree_root=sa.worktree_root or None,
        worktree_branch_prefix=sa.worktree_branch_prefix,
        thread_network=sa.thread_network,
    )
    return dispatcher, event_bus


__all__ = ["build_super_dispatcher", "resolve_worker_api_key"]
