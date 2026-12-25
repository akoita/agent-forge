"""Helpers shared by the run commands: config, provider, sandbox and output."""

from __future__ import annotations

import asyncio
import contextlib
import json
import shlex
import signal
import sys
from contextlib import nullcontext
from dataclasses import asdict
from typing import TYPE_CHECKING, Any

import click
from rich.markup import escape
from rich.panel import Panel
from rich.table import Table

from agent_forge.agent.access import shell_command
from agent_forge.config import USER_CONFIG_DIR, ForgeConfig, load_config
from agent_forge.llm.credentials import resolve_api_key
from agent_forge.llm.factory import create_provider, provider_names
from agent_forge.visible_text import one_line, quoted_lines

if TYPE_CHECKING:
    from pathlib import Path

    from agent_forge.agent.frozen_spec import FrozenSpec
    from agent_forge.orchestration.event_stream import RunEventStream, StreamEvent
    from agent_forge.sandbox.base import SandboxConfig
from agent_forge.cli._console import console, err_console


def _copy_profile_agent_defaults(agent_cfg: Any, selected: Any) -> None:
    for field_name in (
        "input_cost_per_million",
        "output_cost_per_million",
        "reasoning_effort",
        "thinking_mode",
        "thinking_budget_tokens",
        "thinking_level",
    ):
        value = getattr(selected, field_name, None)
        if value is not None and getattr(agent_cfg, field_name, None) is None:
            setattr(agent_cfg, field_name, value)


def _apply_model_profile(config: Any, name: str | None) -> None:
    if name is not None:
        from agent_forge.llm.qualification import (
            resolve_model_profile,
            resolve_profile_api_key_env,
            resolve_profile_base_url,
        )

        try:
            selected = resolve_model_profile(config, name)
        except ValueError as exc:
            raise click.ClickException(str(exc)) from exc
        config.agent.default_provider = selected.provider
        config.agent.default_model = selected.model
        if selected.temperature is not None:
            config.agent.temperature = selected.temperature
        _copy_profile_agent_defaults(config.agent, selected)
        provider_cfg = config.providers.get(selected.provider)
        if provider_cfg is not None:
            provider_cfg.api_key_env = resolve_profile_api_key_env(config, selected)
            resolved_base_url = resolve_profile_base_url(config, selected)
            if resolved_base_url:
                provider_cfg.base_url = resolved_base_url
            if selected.api_mode != "auto":
                provider_cfg.api_mode = selected.api_mode
            if selected.api_key_required is not None:
                provider_cfg.api_key_required = selected.api_key_required
            elif selected.api_key_env:
                # A profile that names a key env needs that key unless its
                # endpoint is local; don't let the provider default waive it.
                provider_cfg.api_key_required = None
            if selected.capabilities:
                provider_cfg.capabilities = {
                    **provider_cfg.capabilities,
                    **selected.capabilities,
                }


def _create_configured_provider(cfg: Any, provider_name: str, api_key: str) -> Any:
    from agent_forge.config import RoutingSettings
    from agent_forge.llm.factory import provider_kwargs_from_settings
    from agent_forge.llm.router import RoutingLLMProvider

    routing_cfg = getattr(cfg, "routing", None)
    if isinstance(routing_cfg, RoutingSettings) and routing_cfg.enabled:
        return RoutingLLMProvider.from_config(cfg)
    providers = getattr(cfg, "providers", None)
    provider_cfg = providers.get(provider_name) if isinstance(providers, dict) else None
    kwargs = provider_kwargs_from_settings(provider_name, provider_cfg)
    return create_provider(provider_name, api_key, **kwargs)


def _validate_outputs(outputs: tuple[str, ...], has_check: bool, queue_backend: str | None) -> None:
    if outputs and not has_check:
        msg = "--output needs --verify-command or --spec: it checks the outputs."
        err_console.print(f"[red]{msg}[/red]")
        sys.exit(2)
    if outputs and queue_backend is not None:
        err_console.print("[red]--output is not supported in queue mode yet.[/red]")
        sys.exit(2)


def _apply_check_rules(repo: str, task: str, agent_config: Any, contract: Any) -> tuple[str, Any]:
    """Protect the check and enforce the change policy (#827, #853) for a verified run.

    Adds the policy's protected paths to the run, tells the model what it must
    leave alone and how large its change may be, and adds the budget clause to
    the completion contract. Returns the task text and the contract.
    """
    from agent_forge.agent.check_integrity import describe_protected_paths
    from agent_forge.policy import apply_change_policy, describe_change_budget

    policy = _load_policy_or_exit(repo)
    agent_config.protected_paths = list(
        dict.fromkeys([*agent_config.protected_paths, *policy.protected_paths])
    )
    task += describe_protected_paths(
        agent_config.protected_paths, allowed=agent_config.allow_check_changes
    )
    task += describe_change_budget(policy)
    return task, apply_change_policy(policy, contract)


def _load_policy_or_exit(repo: str | None) -> Any:
    """The user's and the repository's change policy (#853); exit 1 when a file is invalid."""
    from agent_forge.policy import PolicyError, load_change_policy

    try:
        return load_change_policy(repo, USER_CONFIG_DIR)
    except PolicyError as exc:
        err_console.print(f"[red]{escape(str(exc))}[/red]")
        sys.exit(1)


def _validate_protected_paths(paths: tuple[str, ...], has_check: bool) -> None:
    """Refuse ``--protect-path`` that would do nothing or cannot match, before the run."""
    from agent_forge.agent.check_integrity import normalize_protected_paths

    if paths and not has_check:
        msg = "--protect-path needs --verify-command or --spec: it protects what they rely on."
        raise click.UsageError(msg)
    try:
        normalize_protected_paths(paths)
    except ValueError as exc:
        raise click.UsageError(str(exc)) from exc


def _validate_verification_mode(command: str | None, queue_backend: str | None) -> None:
    if command is not None and (queue_backend is not None or not command.strip()):
        msg = "--verify-command requires direct mode and a non-empty command."
        raise click.UsageError(msg)


def _load_spec(
    path: Path | None, digest: str | None, repo: str, queue_backend: str | None
) -> FrozenSpec | None:
    """Read ``--spec`` before the run, and refuse one that is not as approved."""
    from agent_forge.agent.frozen_spec import SpecError, load_frozen_spec

    if path is None:
        if digest is not None:
            msg = "--spec-digest needs --spec: it is the digest that spec must have."
            raise click.UsageError(msg)
        return None
    if queue_backend is not None:
        msg = "--spec is not supported in queue mode yet."
        raise click.UsageError(msg)
    try:
        return load_frozen_spec(path, repo, expected_digest=digest)
    except SpecError as exc:
        raise click.UsageError(str(exc)) from exc


def _exit_unless_completed(state: str) -> None:
    """Exit 1 for a failed, unverified, cancelled or timed-out run, so scripts can tell."""
    if state != "completed":
        raise click.exceptions.Exit(1)


async def _run_agent(
    task: str,
    repo: str,
    cfg: Any,
    provider_name: str,
    api_key: str,
    *,
    profile: Any | None = None,
    verify_command: str | None = None,
    contract_mode: str = "auto",
    outputs: list[str] | None = None,
    instructions: str | None = None,
    event_writer: Any | None = None,
    allow_changes: frozenset[str] = frozenset(),
    spec: FrozenSpec | None = None,
) -> Any:
    """Execute the full agent pipeline (direct mode).

    Creates an ``EventBus`` so lifecycle events are emitted even in
    direct mode — this enables observability subscribers. *instructions* is
    the caller's own text, added to the system prompt; *event_writer* receives
    the live stream events (``--output-format stream-json``). *allow_changes*
    names the changes in connected services that need no answer in this run.
    *spec* is an approved change spec whose checks decide the run.
    """
    from agent_forge.agent.contracts import resolve_completion_contract
    from agent_forge.agent.frozen_spec import describe_spec
    from agent_forge.agent.models import AgentRun
    from agent_forge.agent.runner import (
        APP_INSTRUCTIONS_HEADER,
        _attach_mcp_tools,
        _resolve_context_engine_for_config,
        attach_skill_tool,
        attach_subagent_tool,
        render_task_system_prompt,
    )
    from agent_forge.agent.verification import describe_outputs
    from agent_forge.connections import ConnectionOptions, attach_connections
    from agent_forge.orchestration.events import EventBus
    from agent_forge.tools import create_default_registry
    from agent_forge.tools.web import attach_web_tools

    task += describe_outputs(outputs)
    sandbox_config = _build_sandbox_config(cfg, repo_path=repo)
    agent_config = _build_agent_config(cfg, provider_name, profile=profile, repo_path=repo)
    has_check = verify_command is not None or spec is not None
    if spec is not None:
        agent_config.frozen_spec = spec.to_record()
        task += describe_spec(spec)
    completion_contract = resolve_completion_contract(
        profile=profile,
        contract_mode=contract_mode,
        has_verifier=has_check,
        has_outputs=bool(outputs),
    )
    if has_check:
        task, completion_contract = _apply_check_rules(
            repo, task, agent_config, completion_contract
        )
    prompt_scope = profile.prompt_scope if profile else None
    context_engine = _resolve_context_engine_for_config(repo, task, cfg, agent_config)

    event_bus = EventBus()
    if event_writer is not None:
        await event_writer.attach(event_bus)
    tools = create_default_registry(commit_as_host_user=True)
    attach_skill_tool(cfg, tools, repo)
    attach_web_tools(cfg, tools, enabled=agent_config.web_tools)
    connections = await attach_connections(
        cfg, tools, ConnectionOptions(allow_changes=allow_changes), repo
    )
    mcp_manager = await _attach_mcp_tools(cfg, tools, repo)
    try:
        run_holder: list[AgentRun] = []
        attach_subagent_tool(
            cfg,
            tools,
            repo_path=repo,
            sandbox_config=sandbox_config,
            agent_config=agent_config,
            run_holder=run_holder,
            llm_factory=lambda: _create_configured_provider(cfg, provider_name, api_key),
            event_bus=event_bus,
            approval_gate=_build_approval_gate(cfg.agent.approval_mode),
        )
        agent_config.system_prompt = render_task_system_prompt(
            task,
            tools,
            sandbox_config,
            repo_path=repo,
            context_engine=context_engine,
            prompt_scope=prompt_scope,
            discover_extensions=True,
            task_guidance=profile.task_guidance if profile else None,
        )
        if connections is not None:
            agent_config.system_prompt += connections.note
        if instructions and instructions.strip():
            agent_config.system_prompt += APP_INSTRUCTIONS_HEADER + instructions.strip()
        agent_run = AgentRun(task=task, repo_path=repo, config=agent_config)
        run_holder.append(agent_run)
        ws_kwargs: dict[str, Any] = {"verify_command": verify_command}
        optional = {
            "outputs": outputs or None,
            "completion_contract": completion_contract,
            "context_engine": context_engine,
        }
        ws_kwargs.update({key: value for key, value in optional.items() if value is not None})
        return await _execute_with_workspace(
            agent_run,
            cfg,
            provider_name,
            api_key,
            tools,
            event_bus,
            stream_tokens=event_writer is not None,
            **ws_kwargs,
        )
    finally:
        if connections is not None:
            await connections.close()
        if mcp_manager is not None:
            await mcp_manager.close()


def _make_checkpoint_callback(
    workspace: Any,
    verify_command: str | None,
    save_fn: Any,
) -> Any:
    async def _checkpoint(run: Any) -> None:
        base_revision = workspace.base_revision if workspace is not None else ""
        partial_patch = workspace.capture_patch() if workspace is not None else ""
        save_fn(
            run,
            base_revision=base_revision,
            partial_patch=partial_patch,
            not_captured=workspace.not_captured if workspace is not None else "",
            verify_command=verify_command,
        )

    return _checkpoint


def _install_interrupt_handlers(
    loop: asyncio.AbstractEventLoop,
    token: Any,
    task: asyncio.Task[Any],
) -> list[signal.Signals]:
    installed: list[signal.Signals] = []
    for sig in (signal.SIGINT, signal.SIGTERM):

        def _on_signal(signum: int = int(sig)) -> None:
            if not token.is_stop_requested:
                sig_name = signal.Signals(signum).name
                token.interrupt(f"Interrupted by {sig_name}")
            if not task.done():
                task.cancel()

        with contextlib.suppress(NotImplementedError, RuntimeError, ValueError):
            loop.add_signal_handler(sig, _on_signal)
            installed.append(sig)
    return installed


async def _run_with_interrupt_handlers(
    coro: Any,
    cancellation_token: Any,
) -> Any:
    loop = asyncio.get_running_loop()
    run_task: asyncio.Task[Any] = loop.create_task(coro)
    installed_signals = _install_interrupt_handlers(loop, cancellation_token, run_task)
    try:
        return await run_task
    finally:
        for sig in installed_signals:
            with contextlib.suppress(NotImplementedError, RuntimeError, ValueError):
                loop.remove_signal_handler(sig)


async def _execute_with_workspace(
    agent_run: Any,
    cfg: Any,
    provider_name: str,
    api_key: str,
    tools: Any,
    event_bus: Any,
    *,
    verify_command: str | None = None,
    base_revision: str | None = None,
    initial_patch: str = "",
    completion_contract: Any | None = None,
    context_engine: Any | None = None,
    outputs: list[str] | None = None,
    stream_tokens: bool = False,
) -> Any:
    from functools import partial

    from agent_forge.agent.budget import CancellationToken
    from agent_forge.agent.checkpoint import save_checkpoint
    from agent_forge.agent.frozen_spec import FrozenSpec
    from agent_forge.agent.runner import execute_agent_run
    from agent_forge.agent.verification import VerificationWorkspace
    from agent_forge.orchestration.event_stream import JournalEventSink
    from agent_forge.sandbox.factory import create_sandbox

    spec = FrozenSpec.from_record(agent_run.config.frozen_spec)
    sandbox_config = _build_sandbox_config(cfg, repo_path=agent_run.repo_path)
    from agent_forge.host_programs import sandbox_can_write

    sandbox_can_write(agent_run.repo_path)
    sandbox = create_sandbox(sandbox_config)
    sink = JournalEventSink(run_id=agent_run.id)
    cancellation_token = CancellationToken()
    verification_workspace = (
        VerificationWorkspace(
            agent_run.repo_path,
            verify_command,
            base_revision=base_revision,
            initial_patch=initial_patch,
            outputs=outputs,
            protected_paths=agent_run.config.protected_paths,
            allow_check_changes=agent_run.config.allow_check_changes,
            compare_original_tests=agent_run.config.compare_original_tests,
            test_paths=agent_run.config.test_paths,
            spec=spec,
        )
        if verify_command is not None or spec is not None
        else nullcontext()
    )

    with console.status("[bold green]Agent running...", spinner="dots") as spinner:
        try:
            with verification_workspace as workspace:
                path = str(workspace.workspace) if workspace is not None else agent_run.repo_path
                verify = (
                    partial(workspace.verify, sandbox_config, sandbox)
                    if workspace is not None
                    else None
                )
                on_checkpoint = _make_checkpoint_callback(
                    workspace, verify_command, save_checkpoint
                )
                run_base_revision = (
                    workspace.base_revision if workspace is not None else (base_revision or "")
                )
                llm = _create_configured_provider(cfg, provider_name, api_key)
                await sink.attach(event_bus)
                try:
                    result = await _run_with_interrupt_handlers(
                        execute_agent_run(
                            agent_run,
                            sandbox_config,
                            llm,
                            tools,
                            sandbox,
                            repo_path=path,
                            event_bus=event_bus,
                            verify=verify,
                            approval_gate=_build_approval_gate(
                                cfg.agent.approval_mode, spinner=spinner
                            ),
                            on_checkpoint=on_checkpoint,
                            cancellation_token=cancellation_token,
                            base_revision=run_base_revision,
                            verify_command=verify_command,
                            completion_contract=completion_contract,
                            context_engine=context_engine,
                            stream_tokens=stream_tokens,
                        ),
                        cancellation_token,
                    )
                finally:
                    await sink.detach(event_bus)
        except Exception as exc:  # noqa: BLE001 — top-level catch-all for CLI
            err_console.print(f"[red]Agent failed:[/red] {exc}")
            sys.exit(1)

    if getattr(getattr(result, "state", None), "value", None) == "paused":
        err_console.print(
            f"[yellow]Run paused.[/yellow] Resume with: [bold]agent-forge resume {result.id}[/bold]"
        )
        if workspace is not None and workspace.not_captured:
            err_console.print(
                "[yellow]The newest changes are not in the saved progress.[/yellow] "
                + escape(workspace.not_captured)
            )
        if "budget exceeded" in str(getattr(result, "error", "") or "").lower():
            err_console.print(
                "The run hit a budget, so raise it when resuming, for example "
                "--max-duration, --max-cost, --max-tokens or --max-iterations."
            )
    return result


async def _run_agent_queued(
    task: str,
    repo: str,
    cfg: Any,
    provider_name: str,
    api_key: str,
    *,
    queue_backend: str,
    redis_url: str,
    max_concurrent_runs: int,
    allow_changes: frozenset[str] = frozenset(),
) -> None:
    """Execute the agent via queue → worker → react_loop.

    Enqueues a :class:`Task`, starts a :class:`Worker`, and waits for
    the task to complete or fail.
    """
    from agent_forge.config import QueueSettings
    from agent_forge.orchestration.event_stream import JournalEventSink
    from agent_forge.orchestration.events import EventBus
    from agent_forge.orchestration.queue import InMemoryQueue, Task, TaskQueue, TaskStatus
    from agent_forge.orchestration.worker import Worker
    from agent_forge.orchestration.worktree import DEFAULT_BRANCH_PREFIX, is_git_repo

    agent_config = _build_agent_config(cfg, provider_name, repo_path=repo)
    raw_queue_cfg = getattr(cfg, "queue", None)
    queue_cfg = raw_queue_cfg if isinstance(raw_queue_cfg, QueueSettings) else None
    effective_concurrency = max(
        1,
        max_concurrent_runs or (queue_cfg.max_concurrent_runs if queue_cfg is not None else 1),
    )
    use_worktrees = bool(
        queue_cfg is not None and queue_cfg.worktree_isolation and is_git_repo(repo)
    )

    event_bus = EventBus()
    sink = JournalEventSink()

    # Select queue backend
    queue: TaskQueue
    if queue_backend == "redis":
        from agent_forge.orchestration.redis_queue import RedisQueue

        queue = RedisQueue(
            redis_url=redis_url,
            max_concurrent_runs=max_concurrent_runs or 0,
        )
    else:
        queue = InMemoryQueue()

    # Build the task runner — this is what the Worker calls for each task
    task_runner = _make_task_runner(cfg, provider_name, api_key, event_bus, allow_changes)

    worker = Worker(
        queue=queue,
        event_bus=event_bus,
        task_runner=task_runner,
        max_concurrent_tasks=effective_concurrency,
        worktree_isolation=use_worktrees,
        worktree_root=(queue_cfg.worktree_root or None) if queue_cfg is not None else None,
        worktree_branch_prefix=(
            queue_cfg.worktree_branch_prefix if queue_cfg is not None else DEFAULT_BRANCH_PREFIX
        ),
        auto_remove_unchanged_worktrees=(
            queue_cfg.auto_remove_unchanged_worktrees if queue_cfg is not None else True
        ),
    )

    # Enqueue and run
    queue_task = Task(
        id="",
        task_description=task,
        repo_path=repo,
        config=agent_config,
    )

    with console.status("[bold green]Agent running (queue mode)...", spinner="dots"):
        try:
            await sink.attach(event_bus)
            task_id = await queue.enqueue(queue_task)
            console.print(f"[dim]Enqueued task {task_id}[/dim]")
            await worker.start()

            # Poll until the task completes or fails
            while True:
                status = await queue.get_status(task_id)
                if status not in (TaskStatus.QUEUED, TaskStatus.PROCESSING):
                    break
                await asyncio.sleep(0.5)

            if status != TaskStatus.COMPLETED:
                err_console.print(f"[red]Task {status.value}.[/red]")
                sys.exit(1)
            console.print("[green]Task completed.[/green]")
        except Exception as exc:  # noqa: BLE001 — top-level catch-all
            err_console.print(f"[red]Agent failed:[/red] {exc}")
            sys.exit(1)
        finally:
            await sink.detach(event_bus)
            await worker.stop()
            if hasattr(queue, "close"):
                await queue.close()


def _make_task_runner(
    _cfg: Any,
    provider_name: str,
    api_key: str,
    event_bus: Any,
    allow_changes: frozenset[str] = frozenset(),
) -> Any:
    """Build an async callable that the Worker invokes for each task.

    Delegates composition and execution to :func:`agent_forge.agent.runner.run_agent_task`
    so CLI queued mode shares one runner code path with the hosted service.
    """

    async def _runner(task: Any) -> Any:
        from agent_forge.agent.runner import run_agent_task
        from agent_forge.connections import ConnectionOptions

        return await run_agent_task(
            task.task_description,
            task.repo_path,
            _cfg,
            task.config,
            provider_name,
            api_key,
            run_id=task.id,
            discover_extensions=False,
            event_bus=event_bus,
            emit_lifecycle=False,
            provider_factory=lambda name, key: _create_configured_provider(_cfg, name, key),
            connections=ConnectionOptions(allow_changes=allow_changes),
        )

    return _runner


def _build_sandbox_config(cfg: Any, *, repo_path: str | Path | None = None) -> SandboxConfig:
    """Convert resolved app config into a sandbox runtime config."""
    from agent_forge.agent.runner import build_sandbox_config

    return build_sandbox_config(cfg, repo_path=repo_path)


def _build_approval_gate(mode: object, *, spinner: Any | None = None) -> Any:
    """Create an ``ApprovalGate`` that asks in the terminal, when there is one.

    Under automatic approval it still asks about the calls that always need a
    person, such as a change in a connected service. *spinner* is paused while
    the question is on screen.
    """
    from agent_forge.agent.approvals import (
        CONNECTION_CHANGE_CATEGORY,
        KEEP_NEW_FILES,
        ApprovalGate,
        ApprovalRequest,
    )

    normalized = mode if isinstance(mode, str) else "auto"
    if normalized == "deny" or not sys.stdin.isatty():
        return ApprovalGate(mode=normalized)

    async def _confirm(request: ApprovalRequest) -> bool:
        prompt = one_line(
            f"Approve destructive {request.tool_name} ({request.category}): {request.reason}?"
        )
        if spinner is not None:
            spinner.stop()
        try:
            if request.category == CONNECTION_CHANGE_CATEGORY:
                from agent_forge.cli.connections import render_change

                shown = render_change(request.reason, request.arguments, request.private_details)
                click.echo(shown, err=True)
                prompt = "Do it?"
            elif request.tool_name == KEEP_NEW_FILES:
                from agent_forge.agent.new_protected_files import question_lines

                click.echo(
                    "\n".join([request.reason, *question_lines(request.arguments)]), err=True
                )
                prompt = "Keep these files in the project?"
            elif command := shell_command(request):
                click.echo("\n".join(quoted_lines(command)), err=True)
            return bool(click.confirm(prompt, default=False, err=True))
        finally:
            if spinner is not None:
                spinner.start()

    return ApprovalGate(mode=normalized, callback=_confirm)


def _build_agent_config(
    cfg: Any,
    provider_name: str,
    *,
    profile: Any | None = None,
    repo_path: str | Path | None = None,
) -> Any:
    """Build an ``AgentConfig`` from resolved settings (see ``runner.build_agent_config``)."""
    from agent_forge.agent.runner import build_agent_config

    return build_agent_config(cfg, provider_name, profile=profile, repo_path=repo_path)


def _provider_base_url(cfg: ForgeConfig, provider_name: str) -> str | None:
    """Return the configured custom base URL for *provider_name*, if any."""
    from agent_forge.agent.runner import provider_base_url

    return provider_base_url(cfg, provider_name)


def _build_cli_overrides(
    *,
    model: str | None,
    provider: str | None,
    max_iterations: int | None,
    max_cost: float | None = None,
    max_duration: float | None = None,
    budget_action: str | None = None,
    approval_mode: str | None = None,
    sandbox_image: str | None = None,
    sandbox_dockerfile: str | None = None,
    setup_command: str | None = None,
    toolchain: str | None = None,
    publish_port: tuple[str, ...] = (),
    allow_domain: tuple[str, ...] = (),
    network_mode: str | None = None,
    sandbox_backend: str | None = None,
    network: bool | None = None,
    command_timeout: int | None = None,
    reasoning_effort: str | None = None,
    thinking_mode: str | None = None,
    thinking_level: str | None = None,
    thinking_budget: int | None = None,
    subagents: bool | None = None,
    execution_mode: str | None = None,
    diagnostics: bool | None = None,
    done_condition: str | None = None,
    judge: bool | None = None,
    context_reset_tokens: int | None = None,
    protect_path: tuple[str, ...] = (),
    allow_check_changes: bool = False,
) -> dict[str, Any] | None:
    """Collect non-empty CLI overrides into config dotted keys."""
    mapping = {
        "agent.done_condition_file": done_condition,
        "agent.judge_enabled": judge,
        "agent.context_reset_tokens": context_reset_tokens,
        "agent.default_model": model,
        "agent.default_provider": provider,
        "agent.max_iterations": max_iterations,
        "agent.max_cost_usd": max_cost,
        "agent.max_duration_seconds": max_duration,
        "agent.budget_action": budget_action.lower() if budget_action is not None else None,
        "agent.approval_mode": approval_mode.lower() if approval_mode is not None else None,
        "agent.execution_mode": (execution_mode.lower() if execution_mode is not None else None),
        "agent.post_edit_diagnostics": diagnostics,
        "agent.reasoning_effort": (
            reasoning_effort.lower() if reasoning_effort is not None else None
        ),
        "agent.thinking_mode": thinking_mode.lower() if thinking_mode is not None else None,
        "agent.thinking_level": thinking_level.lower() if thinking_level is not None else None,
        "agent.thinking_budget_tokens": thinking_budget,
        "subagents.enabled": subagents,
        "verify.protected_paths": list(protect_path) if protect_path else None,
        "verify.allow_check_changes": True if allow_check_changes else None,
        "sandbox.image": sandbox_image,
        "sandbox.dockerfile": sandbox_dockerfile,
        "sandbox.setup_command": setup_command,
        "sandbox.toolchain": toolchain.lower() if toolchain is not None else None,
        "sandbox.published_ports": list(publish_port) if publish_port else None,
        "sandbox.allowed_egress_domains": list(allow_domain) if allow_domain else None,
        "sandbox.network_mode": network_mode.lower() if network_mode is not None else None,
        "sandbox.backend": sandbox_backend,
        "sandbox.network_enabled": network,
        "sandbox.timeout_seconds": command_timeout,
    }
    cli_overrides = {key: value for key, value in mapping.items() if value is not None}
    return cli_overrides or None


def _saved_run_cost(run_id: str) -> float | None:
    """Return the estimated cost from the run's ``summary.json``, if present."""
    try:
        data = json.loads((USER_CONFIG_DIR / "runs" / run_id / "summary.json").read_text())
    except (OSError, json.JSONDecodeError):
        return None
    cost = data.get("estimated_cost_usd") if isinstance(data, dict) else None
    return float(cost) if isinstance(cost, (int, float)) else None


def _reported_problems(run: Any) -> list[dict[str, str]]:
    """Problems the agent reported with ``report_problem`` during *run* (#506)."""
    from agent_forge.tools.report_problem import problems_from_run

    return problems_from_run(run)


def _print_reported_problems(run: Any) -> None:
    for problem in _reported_problems(run):
        console.print(
            f"[yellow]Problem reported ({problem['kind']}):[/yellow] {problem['detail']}",
            soft_wrap=True,
        )


def _print_protected_files(run: Any) -> None:
    """New files that editors or git can run: held ones, and those left in the project."""
    from rich.markup import escape

    from agent_forge.agent.new_protected_files import protected_lines, run_protected_files

    for line in protected_lines(run_protected_files(run.id)):
        console.print(f"[yellow]{escape(line)}[/yellow]", soft_wrap=True)


def _tool_call_counts(run: Any) -> str:
    """Summarize tool calls as ``name xN`` pairs in first-use order."""
    counts: dict[str, int] = {}
    for invocation in getattr(run, "tool_invocations", None) or []:
        name = str(getattr(invocation, "tool_name", "") or "")
        if name:
            counts[name] = counts.get(name, 0) + 1
    return ", ".join(f"{name} x{count}" for name, count in counts.items())


def _add_verification_rows(table: Any, run: Any) -> None:
    verification = run.verification
    table.add_row("Verification", verification.reason)
    table.add_row("Base revision", verification.base_revision)
    integrity = verification.integrity
    if integrity is not None:
        label = "Check files changed (allowed)" if integrity.allowed else "Check files changed"
        table.add_row(label, ", ".join(integrity.touched) or "none")
    if verification.original_tests is not None:
        table.add_row("Original tests", verification.original_tests.summary())
    if verification.spec is not None:
        for label, text in verification.spec.summary():
            table.add_row(label, text)
    if verification.named_like_command:
        table.add_row("Look before you trust", escape(verification.named_like_command.summary()))
    for note in verification.notes:
        table.add_row("Note", escape(note))
    if verification.patch:
        table.add_row("Patch", "saved (path below)")
    if verification.artifacts:
        outputs_dir = USER_CONFIG_DIR / "runs" / run.id / "artifacts"
        names = ", ".join(sorted(verification.artifacts))
        table.add_row("Outputs", f"{names} (saved in {outputs_dir})")


def _display_run_summary(run: Any) -> None:
    """Display a rich summary panel for a completed agent run."""
    state_color = {
        "completed": "green",
        "failed": "red",
        "verification_failed": "red",
        "timeout": "yellow",
        "cancelled": "dim",
        "paused": "cyan",
    }.get(run.state.value, "white")

    table = Table(show_header=False, padding=(0, 2))
    table.add_column("Key", style="bold")
    table.add_column("Value")
    table.add_row("Run ID", run.id)
    table.add_row("State", f"[{state_color}]{run.state.value}[/{state_color}]")
    table.add_row("Task", run.task[:80] + ("..." if len(run.task) > 80 else ""))
    table.add_row("Model", f"{run.config.provider}/{run.config.model}")
    table.add_row("Iterations", str(run.iterations))
    table.add_row("Tokens", f"{run.total_tokens.total_tokens:,}")
    cost = _saved_run_cost(run.id)
    if cost is not None:
        table.add_row("Est. cost", f"${cost:.4f}")
    tool_counts = _tool_call_counts(run)
    if tool_counts:
        table.add_row("Tool calls", tool_counts)
    if run.completed_at:
        elapsed = (run.completed_at - run.created_at).total_seconds()
        table.add_row("Duration", f"{elapsed:.1f}s")
    if run.error:
        table.add_row("Error", f"[red]{run.error}[/red]")
    if run.verification is not None:
        _add_verification_rows(table, run)
    from agent_forge.agent.contracts import ContractEvaluation

    contract_eval = getattr(run, "contract_evaluation", None)
    if isinstance(contract_eval, ContractEvaluation):
        table.add_row(
            "Completion Contract",
            f"{contract_eval.contract_id} ({'passed' if contract_eval.passed else 'unmet'})",
        )
        if contract_eval.unmet_clauses:
            table.add_row(
                "Unmet Clauses",
                ", ".join(clause.clause_id for clause in contract_eval.unmet_clauses),
            )

    console.print(Panel(table, title="[bold]Agent Run Complete", border_style=state_color))
    _print_reported_problems(run)
    _print_protected_files(run)
    if run.verification is not None and run.verification.patch:
        # Print outside the table so the path is never truncated and stays copy-pasteable.
        patch_path = USER_CONFIG_DIR / "runs" / run.id / "change.patch"
        console.print(f"Patch: {patch_path}", soft_wrap=True)
        console.print(
            "Your repository is unchanged. Apply the patch with: "
            f"git -C {shlex.quote(str(run.repo_path))} apply {shlex.quote(str(patch_path))}",
            soft_wrap=True,
        )


def _run_output_payload(run: Any, *, profile: Any | None = None) -> dict[str, object]:
    """Build a stable machine-readable summary for a completed run."""
    duration_seconds: float | None = None
    if run.completed_at:
        duration_seconds = (run.completed_at - run.created_at).total_seconds()

    run_dir = USER_CONFIG_DIR / "runs" / run.id
    payload: dict[str, object] = {
        "schema_version": "agent-forge-run-result-v1",
        "run_id": run.id,
        "state": run.state.value,
        "task": run.task,
        "repo_path": run.repo_path,
        "iterations": run.iterations,
        "created_at": run.created_at.isoformat(),
        "completed_at": run.completed_at.isoformat() if run.completed_at else None,
        "duration_seconds": duration_seconds,
        "error": run.error,
        "total_tokens": {
            "prompt_tokens": run.total_tokens.prompt_tokens,
            "completion_tokens": run.total_tokens.completion_tokens,
            "total_tokens": run.total_tokens.total_tokens,
        },
        "artifacts": {
            "run_dir": str(run_dir),
            "run_json": str(run_dir / "run.json"),
            "messages_jsonl": str(run_dir / "messages.jsonl"),
            "events_jsonl": str(run_dir / "events.jsonl"),
            "stream_jsonl": str(run_dir / "stream.jsonl"),
            "summary_json": str(run_dir / "summary.json"),
        },
    }
    from agent_forge.agent.verification import VerificationResult

    verification = getattr(run, "verification", None)
    if isinstance(verification, VerificationResult):
        verification_payload: dict[str, object] = {
            **asdict(verification),
            "artifacts": verification.artifact_manifest(),
        }
        if verification.patch_sha256 is not None:
            verification_payload["patch_sha256"] = verification.patch_sha256
        payload["verification"] = verification_payload
        artifacts = payload["artifacts"]
        if verification.patch and isinstance(artifacts, dict):
            artifacts["patch"] = str(run_dir / "change.patch")
        if verification.artifacts and isinstance(artifacts, dict):
            artifacts["outputs_dir"] = str(run_dir / "artifacts")
    from agent_forge.agent.contracts import ContractEvaluation

    contract_eval = getattr(run, "contract_evaluation", None)
    if isinstance(contract_eval, ContractEvaluation):
        payload["completion_contract"] = contract_eval.model_dump(mode="json")
    from agent_forge.agent.new_protected_files import run_protected_files

    protected = run_protected_files(run.id)
    if any(protected.values()):
        payload["protected_files"] = protected
    context_stats = getattr(run, "context_stats", None)
    if isinstance(context_stats, dict) and context_stats:
        payload["context"] = context_stats
    if profile is not None:
        payload["profile"] = {
            "id": profile.id,
            "name": profile.name,
            "description": profile.description,
        }
    return payload


def _emit_run_output(
    run: Any,
    *,
    output_format: str,
    report_file: Path | None,
    profile: Any | None = None,
    event_writer: Any | None = None,
    evidence: Any | None = None,
) -> None:
    """Emit either rich text or machine-readable JSON for a run.

    With ``evidence`` signing on and a ``report_file``, the report is also
    signed next to it (#850). A signing failure exits 1 after the output.
    """
    payload = _run_output_payload(run, profile=profile)
    signing_error: str | None = None

    if report_file is not None:
        report_file.parent.mkdir(parents=True, exist_ok=True)
        report_file.write_text(json.dumps(payload, indent=2) + "\n", encoding="utf-8")
        signing_error = _sign_report_file(payload, report_file, evidence)
    try:
        _print_run_output(run, payload, output_format=output_format, event_writer=event_writer)
    finally:
        if signing_error is not None:
            err_console.print(f"[red]The run report was not signed:[/red] {escape(signing_error)}")
            sys.exit(1)


def _sign_report_file(payload: dict[str, object], report_file: Path, evidence: Any) -> str | None:
    """Sign the saved report when evidence signing is on; return an error message or None."""
    if evidence is None or getattr(evidence, "signing", "off") == "off":
        return None
    from agent_forge.evidence.signing import sign_report_payload
    from agent_forge.evidence.statement import EvidenceError

    if "verification" not in payload:
        err_console.print(
            "Evidence signing is on, but this run had no --verify-command; "
            "the report stays unsigned."
        )
        return None
    try:
        signed = sign_report_payload(payload, report_file, evidence)
    except EvidenceError as exc:
        return str(exc)
    if signed is not None:
        err_console.print(f"Signed report ({signed.mode}): {signed.path}", soft_wrap=True)
    return None


def _print_run_output(
    run: Any, payload: dict[str, object], *, output_format: str, event_writer: Any | None
) -> None:
    """Write the run's result as a stream event, JSON or the rich summary."""
    if event_writer is not None:
        event_writer.write_result(payload)
        return
    if output_format == "json":
        click.echo(json.dumps(payload))
        return

    _display_run_summary(run)


# ---------------------------------------------------------------------------
# events / status
# ---------------------------------------------------------------------------


def _format_stream_event_text(event: StreamEvent) -> str:
    """Format a typed :class:`StreamEvent` for human-readable CLI output."""
    if not event.data:
        return f"[{event.seq}] {event.timestamp} {event.type}"
    details = ", ".join(f"{key}={json.dumps(val)}" for key, val in event.data.items())
    return f"[{event.seq}] {event.timestamp} {event.type} ({details})"


def _ensure_run_or_stream_exists(run_id: str, stream: RunEventStream) -> None:
    """Exit with status 1 when neither run metadata nor an event journal exists."""
    from agent_forge.agent.persistence import load_run

    if stream.exists():
        return
    try:
        load_run(run_id)
    except FileNotFoundError:
        err_console.print(f"[red]Run not found:[/red] {run_id}")
        sys.exit(1)


async def _consume_event_stream(
    stream: RunEventStream,
    *,
    after_seq: int,
    limit: int,
    output_format: str,
) -> None:
    async for event in stream.follow(after_seq=after_seq, page_size=limit):
        if output_format == "json":
            click.echo(event.model_dump_json())
        else:
            click.echo(_format_stream_event_text(event))


def _follow_event_stream(
    stream: RunEventStream,
    *,
    after_seq: int,
    limit: int,
    output_format: str,
) -> None:
    asyncio.run(
        _consume_event_stream(
            stream,
            after_seq=after_seq,
            limit=limit,
            output_format=output_format,
        )
    )


def _apply_resume_budget_overrides(
    agent_cfg: Any,
    *,
    max_iterations: int | None,
    max_tokens: int | None,
    max_cost: float | None,
    max_duration: float | None,
) -> None:
    if max_iterations is not None:
        agent_cfg.max_iterations = max_iterations
    if max_tokens is not None:
        agent_cfg.max_tokens_per_run = max_tokens
    if max_cost is not None:
        agent_cfg.max_cost_usd = max_cost
    if max_duration is not None:
        agent_cfg.max_duration_seconds = max_duration


def _config_for_resume(agent_cfg: Any) -> ForgeConfig:
    cfg = load_config()
    cfg.agent.default_provider = agent_cfg.provider
    cfg.agent.default_model = agent_cfg.model
    cfg.agent.max_iterations = agent_cfg.max_iterations
    cfg.agent.max_tokens_per_run = agent_cfg.max_tokens_per_run
    cfg.agent.temperature = agent_cfg.temperature
    cfg.agent.max_cost_usd = agent_cfg.max_cost_usd
    cfg.agent.max_duration_seconds = agent_cfg.max_duration_seconds
    if agent_cfg.approval_mode in {"auto", "prompt", "deny"}:
        cfg.agent.approval_mode = agent_cfg.approval_mode
    if agent_cfg.budget_action in {"timeout", "pause"}:
        cfg.agent.budget_action = agent_cfg.budget_action
    saved_base_url = getattr(agent_cfg, "base_url", None)
    if saved_base_url and agent_cfg.provider in cfg.providers:
        cfg.providers[agent_cfg.provider].base_url = saved_base_url
    return cfg


def _require_provider_key(cfg: ForgeConfig, provider_name: str) -> str:
    from agent_forge.llm.qualification import is_api_key_required

    provider_cfg = cfg.providers.get(provider_name)
    available_providers = tuple(name for name in provider_names() if name in cfg.providers)
    if provider_cfg is None or provider_name not in available_providers:
        err_console.print(
            f"[red]Unknown provider:[/red] '{provider_name}'. "
            f"Available: {', '.join(available_providers)}"
        )
        sys.exit(1)
    if provider_name == "openai-compatible" and not provider_cfg.base_url.strip():
        err_console.print(
            "[red]Missing endpoint URL:[/red] set [bold]--base-url[/bold] or "
            "[bold]providers.openai-compatible.base_url[/bold]"
        )
        sys.exit(1)
    api_key = resolve_api_key(provider_cfg.api_key_env).value
    if is_api_key_required(cfg, provider_name, base_url=provider_cfg.base_url) and not api_key:
        err_console.print(
            f"[red]Missing API key:[/red] set [bold]{provider_cfg.api_key_env}[/bold] "
            f"for provider '{provider_name}', or save one in Studio (API keys)"
        )
        sys.exit(1)
    return api_key
