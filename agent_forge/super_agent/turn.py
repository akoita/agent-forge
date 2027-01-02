"""One Super-Agent turn, the same in every interface."""

from __future__ import annotations

import asyncio
from pathlib import Path
from typing import TYPE_CHECKING, Any

from agent_forge.super_agent.shadow_repo import thread_root
from agent_forge.super_agent.supervisor import (
    build_supervisor_prompt,
    create_supervisor_registry,
    null_sandbox_factory,
    supervisor_web_access,
    with_supervisor_web_tools,
)
from agent_forge.super_agent.turn_roles import landing_needs_answer, supervisor_shared_chat_note

if TYPE_CHECKING:
    from agent_forge.agent.approvals import ApprovalGate
    from agent_forge.agent.budget import CancellationToken
    from agent_forge.agent.models import AgentConfig, AgentRun
    from agent_forge.agent.session import DevSession
    from agent_forge.config import ForgeConfig
    from agent_forge.connections import ConnectionOptions
    from agent_forge.orchestration.events import EventBus
    from agent_forge.super_agent.super_swarms import SwarmService
    from agent_forge.super_agent.super_threads import ThreadService


def super_agent_approval_mode(mode: str) -> str:
    """The approval mode of a Super-Agent turn in a chat whose own mode is *mode*.

    Landing a thread always asks, whatever the access level.
    """
    return "deny" if mode == "deny" else "prompt"


async def run_super_agent_turn(
    prompt: str,
    dev: DevSession,
    cfg: ForgeConfig,
    agent_cfg: AgentConfig,
    provider_name: str,
    api_key: str,
    *,
    folder: str,
    chat_id: str,
    default_role: str,
    threads: ThreadService,
    swarms: SwarmService | None,
    full_access: bool,
    separate_copy: bool,
    provider_factory: Any,
    event_bus: EventBus,
    approval_gate: ApprovalGate,
    cancellation_token: CancellationToken,
    images: list[Any] | None = None,
    connections: ConnectionOptions | None = None,
) -> AgentRun:
    """Run one turn with thread tools only: no sandbox and no repository context.

    Args:
        prompt: What the user asked.
        dev: The chat, shared with the Agent.
        cfg: Loaded configuration; it is copied, not changed.
        agent_cfg: Run settings of this turn.
        provider_name: Provider of this turn.
        api_key: Its key.
        folder: The user's folder. Threads run on its repository.
        chat_id: Marks the threads this chat starts.
        default_role: Who took the turns that recorded no role.
        threads: Starts and lands threads.
        swarms: Runs swarms, when the folder has them on. ``None`` in an interface
            that cannot show a swarm to approve.
        full_access: Lets the turn read the web.
        separate_copy: Whether the Agent works in another folder than *folder*.
        provider_factory: Builds the model client.
        event_bus: Receives the turn's events.
        approval_gate: Asks before work lands.
        cancellation_token: Stops the turn.
        images: Images attached to the prompt.
        connections: The user's connected services.
    """
    from agent_forge.agent.memory import notes_for_prompt
    from agent_forge.agent.runner import run_agent_task
    from agent_forge.tools.suggest_note import notes_enabled

    sup_cfg = cfg.model_copy(deep=True)
    sup_cfg.context.enabled = False
    sup_cfg.subagents.enabled = False
    sup_cfg.mcp.servers = {}
    sup_cfg.plugins.enabled = False
    agent_cfg.context_enabled = False
    # It has no sandbox to run code in, and no workspace tools to hook.
    agent_cfg.execution_mode = "tool_calling"
    agent_cfg.hooks = []
    root = await asyncio.to_thread(thread_root, Path(folder))
    try:
        swarms_on = swarms is not None and swarms.enabled(root)
    except Exception:  # noqa: BLE001 — a bad config must not break the supervisor
        swarms_on = False
    provider, model = agent_cfg.provider, agent_cfg.model
    web = supervisor_web_access(cfg, full_access=full_access)
    notes = await asyncio.to_thread(notes_for_prompt, folder, cfg.context)
    return await run_agent_task(
        prompt,
        folder,
        sup_cfg,
        agent_cfg,
        provider_name,
        api_key,
        event_bus=event_bus,
        cancellation_token=cancellation_token,
        approval_gate=approval_gate,
        dev_session=dev,
        sandbox_factory=null_sandbox_factory,
        provider_factory=provider_factory,
        tools_factory=lambda: with_supervisor_web_tools(
            create_supervisor_registry(
                threads,
                root,
                provider=provider,
                model=model,
                swarms=swarms if swarms_on else None,
                chat_id=chat_id,
                # Text from outside could steer this turn, so landing work asks each time.
                confirm_landing=lambda: landing_needs_answer(dev, default_role),
            ),
            cfg,
            web,
        ),
        discover_extensions=False,
        stream_tokens=True,
        task_images=images or None,
        system_prompt=build_supervisor_prompt(
            folder, swarms=swarms_on, on_ready=threads.on_ready(root), web=web, notes=notes
        )
        + supervisor_shared_chat_note(dev, separate_copy=separate_copy),
        connections=connections,
        notes_folder=folder if notes_enabled(cfg) else None,
    )
