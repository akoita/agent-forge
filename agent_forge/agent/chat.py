"""Interactive multi-turn CLI chat runtime with warm session sandbox and slash commands."""

from __future__ import annotations

import inspect
import shlex
import shutil
import subprocess
import sys
import time
from dataclasses import dataclass, field, replace
from pathlib import Path
from typing import TYPE_CHECKING, Any

from agent_forge.agent.access import AccessAnswer, load_access
from agent_forge.agent.approvals import (
    CONNECTION_CHANGE_CATEGORY,
    ApprovalDecision,
    ApprovalGate,
    ApprovalRequest,
)
from agent_forge.agent.chat_access import access_command, chat_gate
from agent_forge.agent.chat_apply import format_apply_result, parse_apply_args
from agent_forge.agent.chat_cost import cost_report, format_usd, receipt_report
from agent_forge.agent.chat_help import HELP_TEXT
from agent_forge.agent.chat_input import read_entry, read_stdin
from agent_forge.agent.chat_plan import plan_command, render_for_user
from agent_forge.agent.chat_rewind import rewind_command, undo_command
from agent_forge.agent.chat_status import (
    format_tool_call_status,
    format_tool_result_status,
    truncate_value,
)
from agent_forge.agent.context import ContextAssembly, ContextEngine, estimate_messages_tokens
from agent_forge.agent.models import AgentConfig, AgentRun
from agent_forge.agent.prompt_history import PromptHistory
from agent_forge.agent.runner import (
    _attach_mcp_tools,
    _create_provider_from_config,
    _prepare_agent_run_for_task,
    _sync_context_engine_window,
    attach_skill_tool,
    attach_subagent_tool,
    build_agent_config,
    build_sandbox_config,
    execute_agent_run,
)
from agent_forge.agent.session_plan import (
    SessionPlanBoard,
    begin_plan_turn,
    finish_plan_turn,
    load_plan,
)
from agent_forge.agent.session_title import (
    SessionTitler,
    TitleWriter,
    title_from_prompt,
    write_title,
)
from agent_forge.agent.workspace_diff import render_workspace_diff
from agent_forge.config import USER_CONFIG_DIR
from agent_forge.error_catalog import describe_error
from agent_forge.host_git import safe_git_argv
from agent_forge.model_preference import remember_model
from agent_forge.orchestration.events import Event, EventBus, EventType
from agent_forge.orchestration.worktree import WorktreeManager, is_git_repo
from agent_forge.super_agent.turn_roles import (
    AGENT_ROLE,
    AGENT_SHARED_CHAT_NOTE,
    has_supervisor_prompt,
    keep_turn_role,
)
from agent_forge.tools.update_plan import UpdatePlanTool
from agent_forge.visible_text import one_line
from agent_forge.workspace_history import WorkspaceHistory

if TYPE_CHECKING:
    from collections.abc import Awaitable, Callable
    from typing import Literal

    from agent_forge.agent.chat_super import ChatThreads, PullRequestAsker
    from agent_forge.agent.journal import JournalEntry
    from agent_forge.agent.session import DevSession, SessionStore, SessionSummary
    from agent_forge.config import ForgeConfig
    from agent_forge.connections import ConnectionSession
    from agent_forge.llm.base import LLMProvider
    from agent_forge.orchestration.worktree import IntegrationResult
    from agent_forge.sandbox.base import Sandbox, SandboxConfig
    from agent_forge.super_agent.super_dispatch import DispatchFn
    from agent_forge.tools.base import ToolRegistry


#: How long leaving the chat waits for a session name still being written.
_NAMING_GRACE_SECONDS = 5.0


@dataclass
class SlashCommandResult:
    """Outcome from handling a local interactive slash command."""

    handled: bool
    output: str = ""
    should_exit: bool = False
    payload: dict[str, Any] = field(default_factory=dict)


def _extract_reply(run: AgentRun) -> str:
    for msg in reversed(run.messages):
        if msg.role.value == "assistant" and msg.content:
            return msg.content
    return ""


def _journal_entries(run_id: str) -> list[JournalEntry]:
    from agent_forge.agent.journal import RunJournal

    try:
        return RunJournal(run_id).load()
    except (OSError, ValueError):
        return []


def _resolve_default_api_key(cfg: ForgeConfig, provider_name: str) -> str:
    from agent_forge.llm.credentials import missing_key_message, resolve_api_key
    from agent_forge.llm.qualification import is_api_key_required

    provider_cfg = cfg.providers.get(provider_name)
    if provider_cfg is None:
        return ""
    api_key = resolve_api_key(provider_cfg.api_key_env).value
    if is_api_key_required(cfg, provider_name, base_url=provider_cfg.base_url) and not api_key:
        raise ValueError(missing_key_message(provider_name, provider_cfg.api_key_env))
    return api_key


def _agent_config_from_runtime(
    cfg: ForgeConfig,
    session: DevSession,
    *,
    approval_mode: str,
    profile: Any | None = None,
) -> AgentConfig:
    built: AgentConfig = build_agent_config(
        cfg,
        session.provider or cfg.agent.default_provider,
        profile=profile,
        repo_path=session.repo_path,
        interactive=True,
    )
    return replace(
        built,
        model=session.model or cfg.agent.default_model,
        profile_id=built.profile_id or session.profile_id,
        approval_mode=approval_mode,
        reasoning_effort=getattr(profile, "reasoning_effort", None) or built.reasoning_effort,
    )


class ChatSessionRuntime:
    """Manage a multi-turn CLI session with a warm session-scoped sandbox."""

    def __init__(
        self,
        cfg: ForgeConfig,
        session: DevSession,
        session_store: SessionStore,
        *,
        approval_mode: str = "auto",
        approval_gate: Any = None,
        profile: Any | None = None,
        prompt_scope: str | None = None,
        idle_timeout_seconds: float | None = 1800.0,
        clock: Callable[[], float] | None = None,
        sandbox_factory: Callable[[SandboxConfig], Sandbox] | None = None,
        provider_factory: Callable[[ForgeConfig, str, str], LLMProvider] | None = None,
        tools_factory: Callable[[], ToolRegistry] | None = None,
        react_loop_fn: Any = None,
        api_key_resolver: Callable[[ForgeConfig, str], str] | None = None,
        max_session_cost_usd: float | None = None,
        title_writer: TitleWriter | None = None,
        ask_access: Callable[[ApprovalRequest], Awaitable[AccessAnswer]] | None = None,
        use_saved_access: bool = True,
        ask_to_wait: Callable[[int], Awaitable[bool]] | None = None,
        ask_pr: PullRequestAsker | None = None,
        thread_dispatch: DispatchFn | None = None,
    ) -> None:
        self.cfg = cfg.model_copy(deep=True)
        self.max_session_cost_usd = max_session_cost_usd
        self.session = session
        self.session_store = session_store
        self.approval_mode = approval_mode
        self.approval_gate = approval_gate
        self.profile = profile
        self.prompt_scope = prompt_scope
        self.idle_timeout_seconds = idle_timeout_seconds
        self._clock = clock or time.monotonic
        self._sandbox_factory = sandbox_factory
        self._provider_factory = provider_factory
        self._tools_factory = tools_factory
        self._react_loop_fn = react_loop_fn
        self._api_key_resolver = api_key_resolver or _resolve_default_api_key

        # A caller's own provider writes no titles unless the caller adds a writer.
        self._titler = SessionTitler(
            self._session_named,
            writer=title_writer or (write_title if provider_factory is None else None),
        )

        self.cfg.agent.default_provider = self.session.provider
        self.cfg.agent.default_model = self.session.model

        self._sandbox: Sandbox | None = None
        self._sandbox_config: SandboxConfig | None = None
        self._last_activity_at: float | None = None
        self._tools: ToolRegistry | None = None
        self._mcp_manager: Any = None
        self._connections: ConnectionSession | None = None
        self._history = WorkspaceHistory()
        # How the interface asks at an access level, and where it prints what one allowed.
        self.ask_access = ask_access
        self.notify: Callable[[str], None] | None = None
        self._use_saved_access = use_saved_access
        # Asks whether to wait for that many running threads when the chat ends.
        self.ask_to_wait = ask_to_wait
        self._ask_pr = ask_pr
        self._thread_dispatch = thread_dispatch
        self._threads: dict[str, ChatThreads] = {}
        self.access = load_access(session) if use_saved_access else None

        self.context_engine: ContextEngine = self.session.build_context_engine()
        agent_cfg = _agent_config_from_runtime(
            self.cfg,
            self.session,
            approval_mode=self.approval_mode,
            profile=self.profile,
        )
        _sync_context_engine_window(self.context_engine, self.cfg, agent_cfg)

    def session_budget_left(self) -> float | None:
        """Return the USD left under the session spend cap, or ``None`` without a cap."""
        if self.max_session_cost_usd is None:
            return None
        return max(0.0, self.max_session_cost_usd - self.session.total_cost_usd)

    async def _session_named(self, session: DevSession) -> None:
        self.session_store.save(session)

    @property
    def sandbox(self) -> Sandbox | None:
        """Currently attached warm sandbox instance, if started."""
        return self._sandbox

    def _is_idle_expired(self) -> bool:
        if self.idle_timeout_seconds is None or self.idle_timeout_seconds <= 0:
            return False
        if self._last_activity_at is None:
            return False
        return (self._clock() - self._last_activity_at) > self.idle_timeout_seconds

    async def _ensure_tools(self) -> ToolRegistry:
        if self._tools is not None:
            return self._tools
        if self._tools_factory is None:
            from agent_forge.tools import create_default_registry
            from agent_forge.tools.sandbox_permission import RequestSandboxPermissionTool

            tools = create_default_registry()
            tools.register(RequestSandboxPermissionTool())
        else:
            tools = self._tools_factory()
        attach_skill_tool(self.cfg, tools, self.session.repo_path)
        from agent_forge.connections import ConnectionOptions, attach_connections

        self._connections = await attach_connections(
            self.cfg, tools, ConnectionOptions(), self.session.repo_path
        )
        self._mcp_manager = await _attach_mcp_tools(self.cfg, tools, self.session.repo_path)
        self._tools = tools
        return tools

    async def _ensure_sandbox(self) -> tuple[Sandbox, SandboxConfig]:
        if self._sandbox is not None:
            expired = self._is_idle_expired()
            alive = False if expired else await self._sandbox.is_alive()
            if expired or not alive:
                await self.close_sandbox()

        if self._sandbox is not None and self._sandbox_config is not None:
            return self._sandbox, self._sandbox_config

        sandbox_cfg = build_sandbox_config(self.cfg, repo_path=self.session.repo_path)
        if self._sandbox_factory is None:
            from agent_forge.sandbox.factory import create_sandbox

            sandbox = create_sandbox(sandbox_cfg)
        else:
            sandbox = self._sandbox_factory(sandbox_cfg)
        await sandbox.start(repo_path=self.session.repo_path, config=sandbox_cfg)
        self._sandbox = sandbox
        self._sandbox_config = sandbox_cfg
        self.session.sandbox_backend = sandbox_cfg.backend
        self.session.sandbox_image = sandbox_cfg.image
        self._last_activity_at = self._clock()
        return sandbox, sandbox_cfg

    def _build_llm(self, provider_name: str) -> LLMProvider:
        from agent_forge.config import RoutingSettings
        from agent_forge.llm.router import RoutingLLMProvider

        routing_cfg = getattr(self.cfg, "routing", None)
        if isinstance(routing_cfg, RoutingSettings) and routing_cfg.enabled:
            return RoutingLLMProvider.from_config(self.cfg)
        api_key = self._api_key_resolver(self.cfg, provider_name)
        if self._provider_factory is not None:
            return self._provider_factory(self.cfg, provider_name, api_key)
        return _create_provider_from_config(self.cfg, provider_name, api_key)

    async def close_sandbox(self) -> None:
        """Stop the warm sandbox and cancel any active terminal sessions inside it."""
        sandbox = self._sandbox
        self._sandbox = None
        self._sandbox_config = None
        self._last_activity_at = None
        if sandbox is None:
            return
        try:
            await sandbox.close_all_sessions()
        finally:
            await sandbox.stop()

    async def close(self) -> None:
        """Persist session state and tear down warm sandbox and MCP connections."""
        try:
            for threads in self._threads.values():
                await threads.aclose()
            await self._titler.close(wait_seconds=_NAMING_GRACE_SECONDS)
            await self.close_sandbox()
        finally:
            try:
                if self._connections is not None:
                    await self._connections.close()
                    self._connections = None
                if self._mcp_manager is not None:
                    await self._mcp_manager.close()
                    self._mcp_manager = None
            finally:
                self.session.capture_context_engine(self.context_engine)
                self.session_store.save(self.session)

    async def run_turn(
        self,
        prompt: str,
        *,
        event_bus: EventBus | None = None,
        cancellation_token: Any = None,
        verify_command: str | None = None,
        on_sandbox_started: Callable[[Sandbox], None] | None = None,
        stream_tokens: bool = False,
        plan_mode: bool = False,
    ) -> AgentRun:
        """Execute a single conversational turn using the warm session sandbox.

        With *plan_mode* the agent only reads and writes the session's plan.
        """
        tools = await self._ensure_tools()
        tools.register(
            UpdatePlanTool(SessionPlanBoard(self.session, self._plan_changed)), replace=True
        )
        gate = self._turn_gate(plan_mode)
        sandbox, sandbox_cfg = await self._ensure_sandbox()

        agent_cfg = _agent_config_from_runtime(
            self.cfg,
            self.session,
            approval_mode=self.access.approval_mode if self.access else self.approval_mode,
            profile=self.profile,
        )
        _sync_context_engine_window(self.context_engine, self.cfg, agent_cfg)
        left = self.session_budget_left()
        if left is not None:
            # The turn may spend only what the session cap has left.
            cap = agent_cfg.max_cost_usd
            agent_cfg.max_cost_usd = left if cap is None else min(cap, left)
        scope = self.prompt_scope or (self.profile.prompt_scope if self.profile else None)

        run_holder: list[AgentRun] = []
        attach_subagent_tool(
            self.cfg,
            tools,
            repo_path=self.session.repo_path,
            sandbox_config=sandbox_cfg,
            agent_config=agent_cfg,
            run_holder=run_holder,
            llm_factory=lambda: self._build_llm(agent_cfg.provider),
            sandbox_factory=self._sandbox_factory,
            event_bus=event_bus,
            approval_gate=gate,
            cancellation_token=cancellation_token,
            react_loop_fn=self._react_loop_fn,
        )

        switched = has_supervisor_prompt(self.session)
        task, _ = begin_plan_turn(self.session, prompt, plan_mode=plan_mode)
        agent_run = _prepare_agent_run_for_task(
            task,
            self.session.repo_path,
            tools,
            sandbox_cfg,
            agent_cfg,
            run_id=None,
            active_context=self.context_engine,
            prompt_scope=scope,
            report_schema=None,
            discover_extensions=True,
            dev_session=self.session,
            renew_prompt=switched,
            instructions=AGENT_SHARED_CHAT_NOTE if switched else None,
            connections_note=self._connections.note if self._connections else "",
        )
        run_holder.append(agent_run)
        title_from_prompt(self.session, prompt)
        self._titler.start(self.session, self.cfg, agent_cfg.provider, agent_cfg.model, prompt)
        turn_number = len(self.session.turns) + 1
        event_bus = event_bus or EventBus()
        await self._start_history(turn_number, prompt, event_bus)
        llm = self._build_llm(agent_cfg.provider)
        try:
            result_run = await execute_agent_run(
                agent_run,
                sandbox_cfg,
                llm,
                tools,
                sandbox,
                repo_path=self.session.repo_path,
                event_bus=event_bus,
                approval_gate=gate,
                cancellation_token=cancellation_token,
                verify_command=verify_command,
                context_engine=self.context_engine,
                on_sandbox_started=on_sandbox_started,
                react_loop_fn=self._react_loop_fn,
                manage_sandbox=False,
                stream_tokens=stream_tokens,
            )
        finally:
            await self._history.end_turn(self.session.id, self.session.repo_path, turn_number)
        self.session.record_turn(
            prompt=prompt,
            run=result_run,
            context_engine=self.context_engine,
        )
        keep_turn_role(self.session, AGENT_ROLE)
        finish_plan_turn(self.session, _journal_entries(result_run.id), turn_number)
        self.session_store.save(self.session)
        self._titler.start(self.session, self.cfg, agent_cfg.provider, agent_cfg.model)
        self._last_activity_at = self._clock()
        return result_run

    def _turn_gate(self, plan_mode: bool) -> Any:
        if plan_mode:
            return ApprovalGate(mode="deny", read_only=True)
        if self.access is None:
            return self.approval_gate
        return chat_gate(
            self.session,
            self.access,
            self.ask_access,
            reversible=self._history.store_for(self.session.repo_path) is not None,
            notify=self.notify,
            save=lambda: self.session_store.save(self.session),
        )

    async def _plan_changed(self, _plan: dict[str, Any]) -> None:
        self.session_store.save(self.session)

    async def _start_history(self, turn: int, prompt: str, event_bus: EventBus) -> None:
        """Checkpoint the folder now, and after each tool call of the turn."""
        session_id, folder = self.session.id, self.session.repo_path

        async def _on_tool(event: Event) -> None:
            await self._history.after_tool(
                session_id,
                folder,
                turn,
                str(event.data.get("tool_name", "") or ""),
                str(event.data.get("tool_call_id", "") or ""),
            )

        await self._history.before_turn(session_id, folder, turn, prompt)
        await event_bus.subscribe(EventType.TOOL_COMPLETED, _on_tool)

    def compact(self, *, keep_recent_turns: int | None = None) -> ContextAssembly:
        """Deterministically run two-stage compaction on the stored session history."""
        agent_cfg = _agent_config_from_runtime(
            self.cfg,
            self.session,
            approval_mode=self.approval_mode,
            profile=self.profile,
        )
        turns = self.session.turns
        task_label = turns[0].prompt if turns else self.session.title
        run_view = AgentRun(
            task=task_label,
            repo_path=self.session.repo_path,
            config=agent_cfg,
            messages=list(self.session.messages),
            tool_invocations=list(self.session.tool_invocations),
        )
        tool_defs = self._tools.list_definitions() if self._tools is not None else ()
        assembly = self.context_engine.force_compact(
            run_view,
            tool_definitions=tool_defs,
            keep_recent_turns=keep_recent_turns,
        )
        self.session.capture_context_engine(self.context_engine)
        self.session_store.save(self.session)
        return assembly

    def context_budget_summary(self) -> dict[str, Any]:
        """Return live context token usage, compaction state, and session diagnostics."""
        raw_tokens = estimate_messages_tokens(self.session.messages)
        assembled_tokens = self.context_engine.assembled_token_estimate(self.session.messages)
        stats = self.context_engine.stats_dict()
        policy = self.context_engine.policy
        raw_exec = getattr(self.cfg.agent, "execution_mode", "tool_calling")
        exec_mode = raw_exec if isinstance(raw_exec, str) else "tool_calling"
        sub_cfg = getattr(self.cfg, "subagents", None)
        sub_enabled = bool(getattr(sub_cfg, "enabled", False))
        return {
            "session_id": self.session.id,
            "provider": self.session.provider,
            "model": self.session.model,
            "execution_mode": exec_mode,
            "subagents_enabled": sub_enabled,
            "turns": len(self.session.turns),
            "messages": len(self.session.messages),
            "raw_tokens": raw_tokens,
            "assembled_tokens": assembled_tokens,
            "trigger_tokens": policy.trigger_tokens,
            "target_tokens": policy.target_tokens,
            "max_tokens": policy.context_window_tokens,
            "sandbox_warm": self._sandbox is not None,
            **stats,
        }

    def switch_model(self, spec: str) -> tuple[str, str]:
        """Switch provider/model using ``provider/model``, a model profile, or bare model name."""
        cleaned = spec.strip()
        if not cleaned:
            msg = "Model specification cannot be empty"
            raise ValueError(msg)

        new_provider = self.session.provider
        new_model = cleaned

        if "/" in cleaned:
            candidate_provider, candidate_model = cleaned.split("/", 1)
            candidate_provider = candidate_provider.strip()
            candidate_model = candidate_model.strip()
            if not candidate_provider or not candidate_model:
                msg = f"Invalid model specification '{spec}' (expected provider/model)"
                raise ValueError(msg)
            if candidate_provider not in self.cfg.providers:
                msg = f"Unknown provider '{candidate_provider}' in '{spec}'"
                raise ValueError(msg)
            new_provider = candidate_provider
            new_model = candidate_model
        elif cleaned in self.cfg.model_profiles:
            selected = self.cfg.model_profiles[cleaned]
            new_provider = selected.provider
            new_model = selected.model

        self.session.provider = new_provider
        self.session.model = new_model
        self.cfg.agent.default_provider = new_provider
        self.cfg.agent.default_model = new_model
        agent_cfg = _agent_config_from_runtime(
            self.cfg,
            self.session,
            approval_mode=self.approval_mode,
            profile=self.profile,
        )
        _sync_context_engine_window(self.context_engine, self.cfg, agent_cfg)
        self.session.capture_context_engine(self.context_engine)
        self.session_store.save(self.session)
        return new_provider, new_model

    async def clear_session(self, *, reset_sandbox: bool = False) -> None:
        """Reset conversation history while keeping the session ID and repo."""
        self.session.messages.clear()
        self.session.tool_invocations.clear()
        self.session.turns.clear()
        self.session.system_prompt = None
        self.session.context_state = {}
        self.session.total_tokens.prompt_tokens = 0
        self.session.total_tokens.completion_tokens = 0
        self.session.total_tokens.total_tokens = 0
        self.session.total_tokens.cached_prompt_tokens = 0
        self.session.total_tokens.reasoning_tokens = 0

        self._reset_context_engine()
        self.session.capture_context_engine(self.context_engine)
        self.session_store.save(self.session)
        if reset_sandbox:
            await self.close_sandbox()

    async def _handle_compact_command(self, args: list[str]) -> SlashCommandResult:
        keep_recent: int | None = None
        if args:
            try:
                keep_recent = int(args[0])
            except ValueError:
                return SlashCommandResult(
                    handled=True,
                    output=f"Usage: /compact [keep_recent] (got invalid integer '{args[0]}')",
                )
            if keep_recent < 0:
                return SlashCommandResult(
                    handled=True,
                    output="Usage: /compact [keep_recent] (must be non-negative)",
                )
        assembly = self.compact(keep_recent_turns=keep_recent)
        msg = (
            f"Compacted context (epoch {assembly.compaction_epoch}): "
            f"{assembly.raw_prompt_tokens:,} -> {assembly.assembled_prompt_tokens:,} tokens "
            f"(saved {assembly.tokens_saved:,})."
        )
        return SlashCommandResult(
            handled=True,
            output=msg,
            payload={
                "epoch": assembly.compaction_epoch,
                "raw_prompt_tokens": assembly.raw_prompt_tokens,
                "assembled_prompt_tokens": assembly.assembled_prompt_tokens,
                "tokens_saved": assembly.tokens_saved,
                "compacted_this_turn": assembly.compacted_this_turn,
            },
        )

    async def _handle_context_command(self) -> SlashCommandResult:
        summary = self.context_budget_summary()
        active_pty = 0
        if self._sandbox is not None and await self._sandbox.is_alive():
            active_pty = len(await self._sandbox.list_sessions())
        summary["active_terminal_sessions"] = active_pty

        pct = (
            round(100.0 * summary["assembled_tokens"] / summary["max_tokens"], 1)
            if summary["max_tokens"] > 0
            else 0.0
        )
        sandbox_state = (
            f"warm ({active_pty} active PTY)" if summary["sandbox_warm"] else "idle (not started)"
        )
        lines = [
            f"Session: {summary['session_id']} ({summary['provider']}/{summary['model']})",
            (
                f"Mode: execution={summary['execution_mode']}, "
                f"subagents={'enabled' if summary['subagents_enabled'] else 'disabled'}"
            ),
            (
                f"Context: {summary['assembled_tokens']:,} / {summary['max_tokens']:,} tokens "
                f"({pct}%, raw={summary['raw_tokens']:,}, "
                f"trigger={summary['trigger_tokens']:,}, target={summary['target_tokens']:,})"
            ),
            (
                f"Turns: {summary['turns']}, Messages: {summary['messages']}, "
                f"Compactions: {summary['compactions']}, Saved: {summary['tokens_saved']:,}"
            ),
            (
                f"Working set files: {len(summary['working_set_files'])}, "
                f"Modified: {len(summary['modified_files'])}"
            ),
            f"Sandbox: {sandbox_state}",
        ]
        return SlashCommandResult(handled=True, output="\n".join(lines), payload=summary)

    def workspace_diff(self, *, stat_only: bool = False) -> dict[str, Any]:
        """Inspect uncommitted Git changes in the active session workspace."""
        return render_workspace_diff(Path(self.session.repo_path), stat_only=stat_only)

    def list_stored_sessions(
        self,
        *,
        all_repos: bool = False,
        limit: int | None = 20,
    ) -> list[SessionSummary]:
        """List stored sessions sorted newest-first."""
        repo_filter = None if all_repos else self.session.repo_path
        return self.session_store.list_sessions(repo_path=repo_filter, limit=limit)

    async def switch_session(self, target: str) -> DevSession:
        """Persist the current session and switch to another stored session ID or ``latest``."""
        cleaned = target.strip()
        if not cleaned:
            msg = "Session identifier or 'latest' is required"
            raise ValueError(msg)

        await self._titler.close()
        self.session.capture_context_engine(self.context_engine)
        self.session_store.save(self.session)

        if cleaned.lower() == "latest":
            loaded = self.session_store.latest_for_repo(self.session.repo_path)
            if loaded is None:
                msg = f"No saved sessions found for repo: {self.session.repo_path}"
                raise FileNotFoundError(msg)
        else:
            loaded = self.session_store.load(cleaned)

        if Path(loaded.repo_path).resolve() != Path(self.session.repo_path).resolve():
            await self.close_sandbox()

        self.session = loaded
        self.access = load_access(loaded) if self._use_saved_access else None
        self.cfg.agent.default_provider = loaded.provider
        self.cfg.agent.default_model = loaded.model
        self._reset_context_engine()
        return loaded

    async def _handle_model_command(self, args: list[str]) -> SlashCommandResult:
        if not args:
            return SlashCommandResult(
                handled=True,
                output=f"Current model: {self.session.provider}/{self.session.model}",
                payload={"provider": self.session.provider, "model": self.session.model},
            )
        try:
            provider, model = self.switch_model(args[0])
        except ValueError as exc:
            return SlashCommandResult(handled=True, output=f"Model switch failed: {exc}")
        remember_model(provider, model)
        return SlashCommandResult(
            handled=True,
            output=f"Switched model to {provider}/{model}",
            payload={"provider": provider, "model": model},
        )

    async def _handle_diff_command(self, args: list[str]) -> SlashCommandResult:
        stat_only = "--stat" in args
        result = self.workspace_diff(stat_only=stat_only)
        return SlashCommandResult(handled=True, output=str(result["output"]), payload=result)

    async def _handle_undo_command(self, args: list[str]) -> SlashCommandResult:
        output, payload = await undo_command(self._history, self.session, force="--force" in args)
        self.session_store.save(self.session)
        return SlashCommandResult(handled=True, output=output, payload=payload)

    async def _handle_rewind_command(self, args: list[str]) -> SlashCommandResult:
        output, result = await rewind_command(self._history, self.session, args)
        if result is None:
            return SlashCommandResult(handled=True, output=output, payload={"rewound": False})
        if result.turns_kept is not None:
            self._reset_context_engine()
        self.session_store.save(self.session)
        return SlashCommandResult(
            handled=True,
            output=output,
            payload={
                "rewound": True,
                "scope": result.scope,
                "restored": result.restored,
                "removed": result.deleted,
                "turns_kept": result.turns_kept,
            },
        )

    async def _handle_access_command(self, args: list[str]) -> SlashCommandResult:
        output, self.access = access_command(self.session, self.access, args)
        self.session_store.save(self.session)
        return SlashCommandResult(handled=True, output=output)

    async def _handle_plan_command(self, text: str) -> SlashCommandResult:
        output, payload = plan_command(self.session, text)
        self.session_store.save(self.session)
        return SlashCommandResult(handled=True, output=output, payload=payload)

    async def _handle_super_command(self, text: str) -> SlashCommandResult:
        if not text.strip():
            return SlashCommandResult(handled=True, output="Usage: /super <request>")
        return SlashCommandResult(
            handled=True, payload={"prompt": text.strip(), "super_agent": True}
        )

    async def _handle_threads_command(self, text: str) -> SlashCommandResult:
        return SlashCommandResult(handled=True, output=await self._chat_threads().command(text))

    def _chat_threads(self) -> ChatThreads:
        """The threads of the session's folder. Loaded on first use: most chats start none."""
        from agent_forge.agent.chat_super import ChatThreads

        folder = self.session.repo_path
        if folder not in self._threads:
            self._threads[folder] = ChatThreads(
                folder,
                self.cfg,
                say=lambda line: self.notify(line) if self.notify else None,
                dispatch_fn=self._thread_dispatch,
                ask_pr=self._ask_pr,
            )
        return self._threads[folder]

    async def leave_threads(self) -> None:
        """Before the chat ends, wait for threads still running or let them stop."""
        for threads in self._threads.values():
            await threads.leave(self.ask_to_wait, self.ask_access)

    async def run_super_turn(
        self, prompt: str, *, event_bus: EventBus | None = None, cancellation_token: Any = None
    ) -> AgentRun:
        """Have the Super-Agent take one turn of this conversation (RFC-013)."""
        from agent_forge.agent.chat_super import super_turn

        session, factory = self.session, self._provider_factory
        provider = session.provider or self.cfg.agent.default_provider
        title_from_prompt(session, prompt)
        self._titler.start(session, self.cfg, provider, session.model, prompt)
        run = await super_turn(
            prompt,
            session,
            self.cfg,
            self._chat_threads(),
            api_key=self._api_key_resolver(self.cfg, provider),
            provider_factory=(lambda name, key: factory(self.cfg, name, key)) if factory else None,
            access=self.access,
            approval_mode=self.approval_mode,
            ask=self.ask_access,
            save=lambda: self.session_store.save(session),
            budget_left=self.session_budget_left(),
            event_bus=event_bus or EventBus(),
            cancellation_token=cancellation_token,
        )
        self.session_store.save(session)
        self._titler.start(session, self.cfg, provider, session.model)
        return run

    def _reset_context_engine(self) -> None:
        """Rebuild the context engine after the conversation was cut or replaced."""
        self.context_engine = self.session.build_context_engine()
        agent_cfg = _agent_config_from_runtime(
            self.cfg,
            self.session,
            approval_mode=self.approval_mode,
            profile=self.profile,
        )
        _sync_context_engine_window(self.context_engine, self.cfg, agent_cfg)

    def _subagent_branch_prefix(self) -> str:
        sub_cfg = getattr(self.cfg, "subagents", None)
        raw = getattr(sub_cfg, "branch_prefix", "agent-forge/subagent")
        cleaned = str(raw).strip().rstrip("/")
        return cleaned or "agent-forge/subagent"

    def list_subagent_branches(self) -> list[dict[str, str]]:
        """List committed subagent worker branches in the active repository."""
        repo = self.session.repo_path
        if not is_git_repo(repo):
            return []
        prefix = self._subagent_branch_prefix()
        git_bin = shutil.which("git") or "git"
        proc = subprocess.run(  # noqa: S603
            [
                git_bin,
                *safe_git_argv(repo, "for-each-ref")[1:],
                "--sort=-committerdate",
                "--format=%(refname:short)\t%(objectname:short)\t%(subject)",
                f"refs/heads/{prefix}",
            ],
            cwd=repo,
            capture_output=True,
            text=True,
            check=False,
        )
        if proc.returncode != 0:
            return []
        branches: list[dict[str, str]] = []
        for line in proc.stdout.splitlines():
            parts = line.split("\t", 2)
            if len(parts) == 3 and parts[0].strip():
                branches.append(
                    {
                        "branch": parts[0].strip(),
                        "sha": parts[1].strip(),
                        "subject": parts[2].strip(),
                    }
                )
        return branches

    async def apply_subagent_branch(
        self,
        branch: str,
        *,
        strategy: Literal["merge", "rebase"] = "merge",
    ) -> IntegrationResult:
        """Integrate a committed subagent branch into HEAD using ``WorktreeManager``."""
        from agent_forge.orchestration.worktree import IntegrationResult

        prefix = self._subagent_branch_prefix()
        cleaned = branch.strip()
        if not cleaned.startswith(f"{prefix}/"):
            return IntegrationResult(
                run_id=cleaned or "unknown",
                branch=cleaned,
                target_branch="",
                strategy=strategy,
                status="error",
                detail=f"Branch '{cleaned}' must start with '{prefix}/'.",
            )
        if not is_git_repo(self.session.repo_path):
            return IntegrationResult(
                run_id=cleaned,
                branch=cleaned,
                target_branch="",
                strategy=strategy,
                status="error",
                detail="Active workspace is not a Git repository.",
            )
        manager = WorktreeManager(self.session.repo_path, branch_prefix=prefix)
        return await manager.integrate_branch(
            cleaned,
            strategy=strategy,
            delete_branch_on_success=True,
        )

    async def _handle_subagents_command(self) -> SlashCommandResult:
        branches = self.list_subagent_branches()
        prefix = self._subagent_branch_prefix()
        if not branches:
            return SlashCommandResult(
                handled=True,
                output=(
                    f"No committed subagent branches found under '{prefix}/'. "
                    "Use --subagents with a worker task to produce isolated branches."
                ),
                payload={"branches": []},
            )
        lines = ["Subagent worker branches:"]
        for item in branches:
            lines.append(f"  * {item['branch']} ({item['sha']}) — {item['subject']}")
        return SlashCommandResult(
            handled=True,
            output="\n".join(lines),
            payload={"branches": branches},
        )

    async def _handle_apply_command(self, args: list[str]) -> SlashCommandResult:
        branch, strategy, usage_err = parse_apply_args(args)
        if usage_err is not None or branch is None:
            return SlashCommandResult(
                handled=True,
                output=usage_err or "Usage: /apply <branch> [--strategy merge|rebase]",
            )
        res = await self.apply_subagent_branch(branch, strategy=strategy)
        return SlashCommandResult(
            handled=True,
            output=format_apply_result(res),
            payload={
                "branch": res.branch,
                "target_branch": res.target_branch,
                "strategy": res.strategy,
                "status": res.status,
                "merged_revision": res.merged_revision,
                "conflicted_files": list(res.conflicted_files),
                "detail": res.detail,
            },
        )

    async def _handle_sessions_command(self, args: list[str]) -> SlashCommandResult:
        all_repos = "--all" in args
        limit = 20
        for arg in args:
            if arg.startswith("-"):
                continue
            try:
                limit = max(1, int(arg))
            except ValueError:
                return SlashCommandResult(
                    handled=True,
                    output=f"Usage: /sessions [--all] [limit] (got invalid limit '{arg}')",
                )
        summaries = self.list_stored_sessions(all_repos=all_repos, limit=limit)
        if not summaries:
            return SlashCommandResult(
                handled=True,
                output="No stored sessions found.",
                payload={"sessions": []},
            )
        lines = ["Stored sessions:"]
        serialized = []
        for s in summaries:
            marker = "*" if s.id == self.session.id else " "
            title = s.title or "(empty)"
            lines.append(
                f"  {marker} {s.id} | {s.turn_count} turns | {s.provider}/{s.model} | {title}"
            )
            serialized.append({"id": s.id, "turns": s.turn_count, "model": s.model, "title": title})
        return SlashCommandResult(
            handled=True,
            output="\n".join(lines),
            payload={"sessions": serialized, "active_session_id": self.session.id},
        )

    async def _handle_resume_command(self, args: list[str]) -> SlashCommandResult:
        if not args:
            return SlashCommandResult(handled=True, output="Usage: /resume <session_id|latest>")
        try:
            switched = await self.switch_session(args[0])
        except (FileNotFoundError, ValueError) as exc:
            return SlashCommandResult(handled=True, output=f"Resume failed: {exc}")
        return SlashCommandResult(
            handled=True,
            output=(
                f"Resumed session {switched.id} "
                f"({len(switched.turns)} turns, {switched.provider}/{switched.model})."
            ),
            payload={
                "session_id": switched.id,
                "turns": len(switched.turns),
                "provider": switched.provider,
                "model": switched.model,
            },
        )

    def _refresh_runtime_repo_memory(self) -> None:
        if self.context_engine is not None:
            self.context_engine.refresh_repo_memory()

    async def _handle_memory_command(self, args: list[str]) -> SlashCommandResult:
        from agent_forge.agent.memory import RepoMemoryStore

        store = RepoMemoryStore(self.session.repo_path)
        sub = args[0].lower() if args else "list"
        if sub == "list":
            entries = store.load_entries()
            if not entries:
                return SlashCommandResult(
                    handled=True,
                    output=f"No repository memory entries in {store.relative_path}.",
                    payload={"entries": []},
                )
            lines = [f"Repository memory ({store.relative_path}):"]
            for entry in entries:
                lines.append(f"  * [{entry.id}] [{entry.category}] {entry.text}")
            return SlashCommandResult(
                handled=True,
                output="\n".join(lines),
                payload={
                    "entries": [
                        {"id": e.id, "category": e.category, "text": e.text} for e in entries
                    ]
                },
            )
        if sub == "add":
            text = " ".join(args[1:]).strip()
            if not text:
                return SlashCommandResult(handled=True, output="Usage: /memory add <learning>")
            entry, added = store.add(text)
            self._refresh_runtime_repo_memory()
            verb = "Saved" if added else "Already recorded"
            return SlashCommandResult(
                handled=True,
                output=f"{verb} [{entry.id}] [{entry.category}] {entry.text}",
                payload={"id": entry.id, "added": added},
            )
        if sub == "remove" and len(args) >= 2:
            removed = store.remove(args[1])
            self._refresh_runtime_repo_memory()
            msg = f"Removed memory entry {args[1]}." if removed else f"Entry not found: {args[1]}"
            return SlashCommandResult(handled=True, output=msg, payload={"removed": removed})
        if sub == "clear":
            count = store.clear()
            self._refresh_runtime_repo_memory()
            return SlashCommandResult(
                handled=True,
                output=f"Cleared {count} repository memory entries.",
                payload={"cleared": count},
            )
        return SlashCommandResult(
            handled=True,
            output="Usage: /memory [list | add <text> | remove <id> | clear]",
        )

    def _skill_catalog(self) -> Any:
        from agent_forge.plugins import skills_for

        return skills_for(self.cfg, self.session.repo_path)

    async def _handle_skills_command(self) -> SlashCommandResult:
        catalog = self._skill_catalog()
        if catalog is None:
            return SlashCommandResult(
                handled=True, output="Skills are turned off ([skills] enabled)."
            )
        if not len(catalog):
            return SlashCommandResult(handled=True, output="No skills found.")
        lines = ["Skills:"]
        for skill in sorted(catalog.skills.values(), key=lambda s: s.name):
            flag = "" if skill.model_invocable else " (only via /skill)"
            lines.append(f"  {skill.name} [{skill.scope}]{flag}: {skill.description[:100]}")
        lines.extend(f"  ! {note}" for note in catalog.diagnostics)
        return SlashCommandResult(handled=True, output="\n".join(lines))

    async def _handle_skill_command(self, args: list[str]) -> SlashCommandResult:
        from agent_forge.skills.commands import SkillLoadError, skill_task

        if not args:
            return SlashCommandResult(handled=True, output="Usage: /skill <name> [request]")
        catalog = self._skill_catalog()
        skill = catalog.get(args[0]) if catalog is not None else None
        if skill is None:
            return SlashCommandResult(
                handled=True, output=f"Unknown skill: {args[0]}. Type /skills to list them."
            )
        try:
            prompt = await skill_task(catalog, skill, self.session.repo_path, " ".join(args[1:]))
        except SkillLoadError as exc:
            return SlashCommandResult(handled=True, output=str(exc))
        return SlashCommandResult(
            handled=True,
            output=f"Loaded skill {skill.name}.",
            payload={"prompt": prompt, "skill": skill.name},
        )

    async def _handle_cost_command(self) -> SlashCommandResult:
        output, payload = cost_report(
            self.session,
            cap_usd=self.max_session_cost_usd,
            left_usd=self.session_budget_left(),
        )
        return SlashCommandResult(handled=True, output=output, payload=payload)

    async def _handle_receipt_command(self, args: list[str]) -> SlashCommandResult:
        return SlashCommandResult(True, receipt_report(self.session, self.cfg, args))

    async def handle_slash_command(self, line: str) -> SlashCommandResult:
        """Dispatch a ``/...`` slash command locally without invoking the model."""
        stripped = line.strip()
        if not stripped.startswith("/"):
            return SlashCommandResult(handled=False)

        try:
            parts = shlex.split(stripped)
        except ValueError:
            parts = stripped.split()
        cmd = parts[0].lower()
        args = parts[1:]

        if cmd in {"/exit", "/quit"}:
            return SlashCommandResult(
                handled=True,
                output="Ending chat session.",
                should_exit=True,
            )
        if cmd == "/clear":
            reset_sandbox = "--sandbox" in args
            await self.clear_session(reset_sandbox=reset_sandbox)
            suffix = " and stopped warm sandbox" if reset_sandbox else ""
            return SlashCommandResult(
                handled=True,
                output=f"Cleared conversation history{suffix}.",
            )
        if cmd == "/help":
            return SlashCommandResult(handled=True, output=HELP_TEXT)

        handlers: dict[str, Callable[[], Awaitable[SlashCommandResult]]] = {
            "/compact": lambda: self._handle_compact_command(args),
            "/context": self._handle_context_command,
            "/cost": self._handle_cost_command,
            "/receipt": lambda: self._handle_receipt_command(args),
            "/diff": lambda: self._handle_diff_command(args),
            "/undo": lambda: self._handle_undo_command(args),
            "/rewind": lambda: self._handle_rewind_command(args),
            "/access": lambda: self._handle_access_command(args),
            "/plan": lambda: self._handle_plan_command(stripped[len("/plan") :]),
            "/super": lambda: self._handle_super_command(stripped[len("/super") :]),
            "/threads": lambda: self._handle_threads_command(stripped[len("/threads") :]),
            "/subagents": self._handle_subagents_command,
            "/apply": lambda: self._handle_apply_command(args),
            "/sessions": lambda: self._handle_sessions_command(args),
            "/resume": lambda: self._handle_resume_command(args),
            "/memory": lambda: self._handle_memory_command(args),
            "/model": lambda: self._handle_model_command(args),
            "/skills": self._handle_skills_command,
            "/skill": lambda: self._handle_skill_command(args),
        }
        handler = handlers.get(cmd)
        if handler is not None:
            return await handler()
        from agent_forge.skills.commands import expand_skill_command

        prompt = await expand_skill_command(self.cfg, self.session.repo_path, stripped)
        if prompt is not None:
            name = stripped[1:].split(None, 1)[0]
            return SlashCommandResult(
                handled=True,
                output=f"Loaded skill {name}.",
                payload={"prompt": prompt, "skill": name},
            )
        return SlashCommandResult(
            handled=True,
            output=f"Unknown command: {cmd}. Type /help for available commands.",
        )


class _ReplOutputCoordinator:
    """Coordinate streamed assistant tokens, tool status lines, and full-line replies."""

    def __init__(
        self,
        output_fn: Callable[[str], None],
        *,
        stream_fn: Callable[[str], None] | None = None,
        status_fn: Callable[[str], None] | None = None,
    ) -> None:
        self.output_fn = output_fn
        self.stream_fn = stream_fn
        self.status_fn = status_fn
        self.in_stream_line = False
        self.streamed_any = False
        #: The prompt on screen while the person may be typing.
        self.prompt = ""

    def reset_turn(self) -> None:
        self.in_stream_line = False
        self.streamed_any = False

    def emit_delta(self, text: str) -> None:
        if not text or self.stream_fn is None:
            return
        self.stream_fn(text)
        self.streamed_any = True
        self.in_stream_line = not text.endswith("\n")

    def finish_stream_line(self) -> None:
        if self.in_stream_line and self.stream_fn is not None:
            self.stream_fn("\n")
            self.in_stream_line = False

    def emit_status(self, line: str) -> None:
        self.finish_stream_line()
        if self.status_fn is None or not line:
            return
        # A thread can report while the prompt waits: keep off its line, then show it again.
        self.status_fn(f"\n{line}" if self.prompt else line)
        if self.prompt and self.stream_fn is not None:
            self.stream_fn(self.prompt)

    def emit_output(self, line: str) -> None:
        self.finish_stream_line()
        self.output_fn(line)


class _CoordinatorApprovalGate:
    """Flush any partial streamed line before delegating approval evaluation."""

    def __init__(self, inner: Any, coordinator: _ReplOutputCoordinator) -> None:
        self._inner = inner
        self._coordinator = coordinator

    @property
    def mode(self) -> str:
        return str(getattr(self._inner, "mode", "prompt"))

    def __getattr__(self, name: str) -> Any:
        return getattr(self._inner, name)

    async def evaluate(
        self, tool_name: str, arguments: dict[str, Any], *, tool: Any = None
    ) -> tuple[ApprovalRequest | None, ApprovalDecision | None]:
        self._coordinator.finish_stream_line()
        result: tuple[ApprovalRequest | None, ApprovalDecision | None] = await self._inner.evaluate(
            tool_name, arguments, tool=tool
        )
        return result


async def _attach_repl_event_handlers(
    event_bus: EventBus,
    coordinator: _ReplOutputCoordinator,
) -> None:
    async def _on_delta(event: Event) -> None:
        coordinator.emit_delta(str(event.data.get("delta", "")))

    async def _on_tool_called(event: Event) -> None:
        coordinator.emit_status(format_tool_call_status(event.data))

    async def _on_tool_completed(event: Event) -> None:
        coordinator.emit_status(format_tool_result_status(event.data))

    async def _on_approval_requested(event: Event) -> None:
        tool_name = str(event.data.get("tool_name", "tool"))
        prefix = "[code-mode] " if event.data.get("code_mode") else ""
        reason = one_line(str(event.data.get("reason", "")).strip())
        msg = (
            f"  [?] {prefix}Approval needed for {tool_name}: {reason}"
            if reason
            else f"  [?] {prefix}Approval needed for {tool_name}"
        )
        coordinator.emit_status(msg)

    async def _on_approval_decided(event: Event) -> None:
        tool_name = str(event.data.get("tool_name", "tool"))
        prefix = "[code-mode] " if event.data.get("code_mode") else ""
        verdict = "approved" if event.data.get("approved") else "denied"
        coordinator.emit_status(f"  [{verdict}] {prefix}{tool_name}")

    async def _on_subagent_started(event: Event) -> None:
        sid = str(event.data.get("subagent_id", "sub"))
        mode = str(event.data.get("mode", "research"))
        task = truncate_value(event.data.get("task", ""), max_len=48)
        coordinator.emit_status(f"  [subagent {sid} started ({mode})] {task}")

    async def _on_subagent_completed(event: Event) -> None:
        sid = str(event.data.get("subagent_id", "sub"))
        state = str(event.data.get("state", "completed"))
        tokens = int(event.data.get("total_tokens", 0) or 0)
        coordinator.emit_status(f"  [subagent {sid} {state}: {tokens:,} tokens]")

    await event_bus.subscribe(EventType.ASSISTANT_DELTA, _on_delta)
    await event_bus.subscribe(EventType.TOOL_CALLED, _on_tool_called)
    await event_bus.subscribe(EventType.TOOL_COMPLETED, _on_tool_completed)
    await event_bus.subscribe(EventType.APPROVAL_REQUESTED, _on_approval_requested)
    await event_bus.subscribe(EventType.APPROVAL_DECIDED, _on_approval_decided)
    await event_bus.subscribe(EventType.SUBAGENT_STARTED, _on_subagent_started)
    await event_bus.subscribe(EventType.SUBAGENT_COMPLETED, _on_subagent_completed)


def _default_stream_writer(chunk: str) -> None:
    sys.stdout.write(chunk)
    sys.stdout.flush()


def _resolve_turn_approval_gate(
    runtime: ChatSessionRuntime,
    coordinator: _ReplOutputCoordinator,
    confirm_fn: Callable[[ApprovalRequest], bool | Awaitable[bool]] | None,
) -> tuple[bool, Any]:
    existing = runtime.approval_gate
    ask = runtime.ask_access
    if ask is not None or confirm_fn is not None:

        async def _ask(request: ApprovalRequest) -> AccessAnswer:
            coordinator.finish_stream_line()
            if ask is not None:
                return await ask(request)
            answer = confirm_fn(request) if confirm_fn is not None else False
            return AccessAnswer(bool(await answer if inspect.isawaitable(answer) else answer))

        runtime.ask_access = _ask
    if confirm_fn is not None:

        async def _confirm_callback(request: ApprovalRequest) -> bool:
            coordinator.finish_stream_line()
            ans = confirm_fn(request)
            if inspect.isawaitable(ans):
                return bool(await ans)
            return bool(ans)

        mode = getattr(existing, "mode", None) or runtime.approval_mode
        runtime.approval_gate = ApprovalGate(mode=str(mode), callback=_confirm_callback)
        return True, existing
    # Under automatic approval, a change in a connected service still asks.
    if existing is not None and existing.can_ask(CONNECTION_CHANGE_CATEGORY):
        runtime.approval_gate = _CoordinatorApprovalGate(existing, coordinator)
        return True, existing
    return False, existing


def _explain_failure(state: str, message: str, error_type: str = "") -> str:
    """What went wrong and what to do, from the catalog Studio's error card uses."""
    info = describe_error(message, error_type=error_type)
    return f"[{state}] {info.as_terminal_text(message)}"


async def _run_repl_turn(
    runtime: ChatSessionRuntime,
    prompt: str,
    coordinator: _ReplOutputCoordinator,
    *,
    stream_tokens: bool,
    plan_mode: bool = False,
    super_agent: bool = False,
) -> None:
    coordinator.reset_turn()
    left = runtime.session_budget_left()
    if left is not None and left <= 0:
        coordinator.emit_output(
            f"Session spend cap reached ({format_usd(runtime.session.total_cost_usd)} of "
            f"{format_usd(runtime.max_session_cost_usd or 0.0)}). Start a new session or "
            "raise --max-cost to continue."
        )
        return
    turn_bus = EventBus()
    plan_before = load_plan(runtime.session)
    await _attach_repl_event_handlers(turn_bus, coordinator)
    try:
        if super_agent:
            result_run = await runtime.run_super_turn(prompt, event_bus=turn_bus)
        else:
            result_run = await runtime.run_turn(
                prompt,
                event_bus=turn_bus,
                stream_tokens=stream_tokens and coordinator.stream_fn is not None,
                plan_mode=plan_mode,
            )
    except Exception as exc:  # noqa: BLE001 - a failed turn must not end the conversation
        coordinator.finish_stream_line()
        coordinator.emit_output(_explain_failure("failed", str(exc), type(exc).__name__))
        return
    coordinator.finish_stream_line()
    reply = _extract_reply(result_run)
    if reply:
        if not coordinator.streamed_any:
            coordinator.emit_output(reply)
    elif result_run.error:
        coordinator.emit_output(_explain_failure(result_run.state.value, result_run.error))
    else:
        coordinator.emit_output(f"[{result_run.state.value}]")
    plan = load_plan(runtime.session)
    if plan_mode or plan != plan_before:
        coordinator.emit_output(render_for_user(plan))
    turns = runtime.session.turns
    if turns:
        coordinator.emit_status(
            f"turn {format_usd(turns[-1].cost_usd)} · "
            f"session {format_usd(runtime.session.total_cost_usd)}"
        )


async def run_chat_repl(
    runtime: ChatSessionRuntime,
    *,
    input_fn: Callable[[str], str | Awaitable[str]] | None = None,
    output_fn: Callable[[str], None] | None = None,
    stream_fn: Callable[[str], None] | None = None,
    status_fn: Callable[[str], None] | None = None,
    confirm_fn: Callable[[ApprovalRequest], bool | Awaitable[bool]] | None = None,
    history_path: Path | str | None = None,
    stream_tokens: bool = True,
    prompt_text: str = "you> ",
) -> DevSession:
    """Run an interactive terminal loop over *runtime* until ``/exit`` or EOF."""
    reader = input_fn if input_fn is not None else read_stdin
    writer = output_fn or print
    effective_stream_fn = (
        _default_stream_writer if (stream_fn is None and output_fn is None) else stream_fn
    )
    coordinator = _ReplOutputCoordinator(writer, stream_fn=effective_stream_fn, status_fn=status_fn)

    resolved_history: Path | None = (
        Path(history_path)
        if history_path is not None
        else (USER_CONFIG_DIR / "chat_history" if input_fn is None else None)
    )
    history = PromptHistory(resolved_history, use_readline=(input_fn is None))
    history.load()

    runtime.notify = coordinator.emit_status
    gate_swapped, original_gate = _resolve_turn_approval_gate(runtime, coordinator, confirm_fn)
    writer(
        f"Session {runtime.session.id} ({runtime.session.provider}/{runtime.session.model}) "
        f"in {runtime.session.repo_path}. Type /help for commands."
    )
    try:
        while True:
            coordinator.prompt = prompt_text
            entry = await read_entry(prompt_text, reader)
            coordinator.prompt = ""
            if entry is None:
                break
            stripped = entry.strip()
            if not stripped:
                continue
            history.record(stripped)
            if stripped.startswith("/"):
                cmd_res = await runtime.handle_slash_command(stripped)
                if cmd_res.output:
                    coordinator.emit_output(cmd_res.output)
                if cmd_res.should_exit:
                    break
                skill_prompt = cmd_res.payload.get("prompt")
                if isinstance(skill_prompt, str) and skill_prompt:
                    await _run_repl_turn(
                        runtime,
                        skill_prompt,
                        coordinator,
                        stream_tokens=stream_tokens,
                        plan_mode=bool(cmd_res.payload.get("plan_mode")),
                        super_agent=bool(cmd_res.payload.get("super_agent")),
                    )
                continue
            await _run_repl_turn(runtime, stripped, coordinator, stream_tokens=stream_tokens)
        await runtime.leave_threads()
    finally:
        history.save()
        if gate_swapped:
            runtime.approval_gate = original_gate
        await runtime.close()
    return runtime.session
