"""Run lifecycle commands: run, status, events, resume, cancel, replay, list."""

from __future__ import annotations

import asyncio
import json
import sys
from pathlib import Path
from typing import Any

import click
from rich.panel import Panel
from rich.table import Table

from agent_forge.cli._console import console, err_console
from agent_forge.cli.headless import (
    MACHINE_FORMATS,
    STREAM_JSON,
    JsonlEventWriter,
    read_task_and_instructions,
    run_headless,
)
from agent_forge.cli.run_support import (
    _apply_model_profile,
    _apply_resume_budget_overrides,
    _build_cli_overrides,
    _config_for_resume,
    _emit_run_output,
    _ensure_run_or_stream_exists,
    _execute_with_workspace,
    _exit_unless_completed,
    _follow_event_stream,
    _format_stream_event_text,
    _load_spec,
    _require_provider_key,
    _run_agent,
    _run_agent_queued,
    _validate_outputs,
    _validate_protected_paths,
    _validate_verification_mode,
)
from agent_forge.config import USER_CONFIG_DIR, load_config

# ---------------------------------------------------------------------------
# run
# ---------------------------------------------------------------------------


def _allowed_changes(values: tuple[str, ...]) -> frozenset[str]:
    """Check ``--allow-change`` before the run starts, so a typo is not a silent refusal."""
    if not values:
        return frozenset()
    from agent_forge.connections import ConnectionSetupError
    from agent_forge.connections.service import check_allowed_changes

    try:
        return check_allowed_changes(values)
    except ConnectionSetupError as exc:
        raise click.UsageError(str(exc)) from exc


@click.command()
@click.option("--task", default=None, help="Task description ('-' reads standard input).")
@click.option(
    "--task-file",
    type=click.Path(dir_okay=False, path_type=Path),
    default=None,
    help="Read the task description from a file.",
)
@click.option(
    "--instructions",
    default=None,
    help="Your own instructions, added to the system prompt ('-' reads standard input).",
)
@click.option(
    "--instructions-file",
    type=click.Path(dir_okay=False, path_type=Path),
    default=None,
    help="Read your own instructions from a file.",
)
@click.option("--repo", required=True, help="Path to target repository")
@click.option("--verify-command", help="Verify a coding patch from a fresh Git checkout.")
@click.option(
    "--spec",
    "spec_file",
    type=click.Path(dir_okay=False, path_type=Path),
    default=None,
    help=(
        "An approved change spec. The run passes only if its acceptance checks do, "
        "and they run with the approved files whatever the agent edits."
    ),
)
@click.option(
    "--spec-digest",
    default=None,
    metavar="SHA256",
    help="The digest you approved. The run does not start if --spec has another one.",
)
@click.option(
    "--output",
    "outputs",
    multiple=True,
    help=(
        "A file the task must produce, relative to --repo (repeatable; globs allowed). "
        "The result is these files instead of a patch; needs --verify-command."
    ),
)
@click.option(
    "--protect-path",
    multiple=True,
    metavar="PATH",
    help=(
        "A file, folder or glob the check relies on, such as tests (repeatable). "
        "Changing it fails the run with check_tampered; needs --verify-command."
    ),
)
@click.option(
    "--allow-check-changes",
    is_flag=True,
    default=False,
    help="Let this run change protected files. The report still lists them.",
)
@click.option("--model", default=None, help="LLM model to use")
@click.option("--model-profile", help="Use a named provider and model from configuration.")
@click.option(
    "--reasoning-effort",
    default=None,
    type=click.Choice(
        ["none", "minimal", "low", "medium", "high", "xhigh", "max"],
        case_sensitive=False,
    ),
    help="Reasoning effort knob forwarded to supporting models.",
)
@click.option(
    "--thinking-mode",
    default=None,
    type=click.Choice(["disabled", "enabled", "adaptive"], case_sensitive=False),
    help="Thinking mode for supporting models (e.g. Anthropic adaptive thinking).",
)
@click.option(
    "--thinking-level",
    default=None,
    type=click.Choice(["minimal", "low", "medium", "high"], case_sensitive=False),
    help="Thinking level for models that support it, such as Gemini 4.",
)
@click.option(
    "--thinking-budget",
    default=None,
    type=int,
    help="Explicit thinking token budget override.",
)
@click.option(
    "--provider",
    default=None,
    help="LLM provider (gemini, openai, openai-compatible, openrouter, anthropic, "
    "deepseek, mistral, moonshot)",
)
@click.option(
    "--base-url",
    default=None,
    help="Custom OpenAI-compatible API base URL (e.g. http://localhost:11434/v1).",
)
@click.option("--max-iterations", default=None, type=int, help="Max ReAct loop iterations")
@click.option("--max-cost", default=None, type=float, help="Max estimated LLM spend in USD")
@click.option(
    "--max-duration",
    default=None,
    type=float,
    help="Max wall-clock run duration in seconds",
)
@click.option(
    "--budget-action",
    default=None,
    type=click.Choice(["timeout", "pause"], case_sensitive=False),
    help="Action when a run budget is exceeded (timeout or pause)",
)
@click.option(
    "--approval-mode",
    default=None,
    type=click.Choice(["auto", "prompt", "deny"], case_sensitive=False),
    help="Approval policy for destructive operations (auto, prompt, deny)",
)
@click.option("--sandbox-image", default=None, help="Sandbox image to run")
@click.option(
    "--sandbox-dockerfile",
    default=None,
    help="Repo-relative Dockerfile path to build for the sandbox.",
)
@click.option(
    "--setup-command",
    default=None,
    help="Online setup command run in Phase 1 before offline agent execution.",
)
@click.option(
    "--toolchain",
    default=None,
    type=click.Choice(
        ["auto", "python", "node", "go", "rust", "jvm", "full", "universal"],
        case_sensitive=False,
    ),
    help="Sandbox toolchain preset or auto-detection.",
)
@click.option(
    "--publish-port",
    multiple=True,
    type=str,
    help="Publish sandbox port to host loopback (e.g. 8080:3000). Repeatable; requires --network.",
)
@click.option(
    "--allow-domain",
    multiple=True,
    type=str,
    help=(
        "Allow outbound HTTP/HTTPS egress to this domain via host proxy "
        "(repeatable, e.g. pypi.org)."
    ),
)
@click.option(
    "--network-mode",
    default=None,
    type=click.Choice(["off", "registries", "allowlist", "open"], case_sensitive=False),
    help=(
        "Enforced sandbox network mode: off, registries (package registries of the "
        "detected ecosystems), allowlist (registries plus --allow-domain) or open "
        "(any public host). All but off need the docker backend."
    ),
)
@click.option(
    "--sandbox-backend",
    default=None,
    type=click.Choice(
        ["docker", "bwrap", "seatbelt", "native", "auto", "remote"], case_sensitive=False
    ),
    help="Sandbox backend to use",
)
@click.option(
    "--network/--no-network",
    default=None,
    help="Enable or disable network access inside the sandbox",
)
@click.option(
    "--command-timeout",
    default=None,
    type=int,
    help="Per-command sandbox timeout cap in seconds",
)
@click.option(
    "--queue",
    "queue_backend",
    default=None,
    type=click.Choice(["memory", "redis"], case_sensitive=False),
    help="Enable queue mode (memory or redis)",
)
@click.option(
    "--redis-url",
    default="redis://localhost:6379/0",
    help="Redis URL when --queue=redis",
)
@click.option(
    "--max-concurrent-runs",
    default=0,
    type=int,
    help="Max concurrent tasks for queue worker (0=unlimited)",
)
@click.option(
    "--output-format",
    default="text",
    type=click.Choice(["text", "json", "stream-json"], case_sensitive=False),
    help="A human summary, one JSON result, or live JSON event lines ending with the result.",
)
@click.option(
    "--report-file",
    type=click.Path(dir_okay=False, path_type=Path),
    default=None,
    help="Write the machine-readable run result to a JSON file.",
)
@click.option(
    "--profile",
    default=None,
    help="Agent profile ID (e.g. gemini, openai, thorough).",
)
@click.option(
    "--profiles-dir",
    type=click.Path(exists=True, file_okay=False, path_type=Path),
    default=None,
    help="Additional directory containing agent profile YAML files.",
)
@click.option(
    "--contract",
    default="auto",
    type=click.Choice(["auto", "qa", "coding-fix"], case_sensitive=False),
    help="Completion contract mode enforced before marking the run completed.",
)
@click.option(
    "--subagents/--no-subagents",
    default=None,
    help="Enable hierarchical subagent delegation (spawn_subagent tool).",
)
@click.option(
    "--execution-mode",
    default=None,
    type=click.Choice(["tool_calling", "code_mode"], case_sensitive=False),
    help="Tool execution mode ('tool_calling' or opt-in 'code_mode').",
)
@click.option(
    "--diagnostics/--no-diagnostics",
    default=None,
    help="Run lightweight syntax/compiler diagnostics after file edits.",
)
@click.option(
    "--done-condition",
    default=None,
    help="File, written before the run, that must hold at the end (a 'check:' line runs).",
)
@click.option(
    "--judge/--no-judge",
    default=None,
    help="Have a separate read-only judge review the change before completion.",
)
@click.option(
    "--context-reset-tokens",
    default=None,
    type=int,
    help="Restart from a handoff file once the conversation passes this many tokens.",
)
@click.option(
    "--allow-change",
    multiple=True,
    metavar="CONNECTION:TOOL",
    help=(
        "Let this run use one tool that changes a connected service without asking "
        "(repeatable, e.g. github:issue_write). Every other change is refused when "
        "nobody can answer."
    ),
)
def run(
    task: str | None,
    task_file: Path | None,
    instructions: str | None,
    instructions_file: Path | None,
    repo: str,
    model: str | None,
    provider: str | None,
    base_url: str | None,
    max_iterations: int | None,
    max_cost: float | None,
    max_duration: float | None,
    budget_action: str | None,
    approval_mode: str | None,
    sandbox_image: str | None,
    sandbox_dockerfile: str | None,
    setup_command: str | None,
    toolchain: str | None,
    publish_port: tuple[str, ...],
    allow_domain: tuple[str, ...],
    network_mode: str | None,
    sandbox_backend: str | None,
    network: bool | None,
    command_timeout: int | None,
    queue_backend: str | None,
    redis_url: str,
    max_concurrent_runs: int,
    output_format: str,
    report_file: Path | None,
    profile: str | None,
    profiles_dir: Path | None,
    verify_command: str | None,
    spec_file: Path | None,
    spec_digest: str | None,
    outputs: tuple[str, ...],
    protect_path: tuple[str, ...],
    allow_check_changes: bool,
    model_profile: str | None,
    reasoning_effort: str | None,
    thinking_mode: str | None,
    thinking_level: str | None,
    thinking_budget: int | None,
    contract: str,
    subagents: bool | None,
    execution_mode: str | None,
    diagnostics: bool | None,
    done_condition: str | None,
    judge: bool | None,
    context_reset_tokens: int | None,
    allow_change: tuple[str, ...],
) -> None:
    """Run an agent task on a repository."""
    allowed_changes = _allowed_changes(allow_change)
    has_check = verify_command is not None or spec_file is not None
    _validate_protected_paths(protect_path, has_check)
    spec = _load_spec(spec_file, spec_digest, repo, queue_backend)
    task, instructions = read_task_and_instructions(
        task, task_file, instructions, instructions_file
    )
    output_format = output_format.lower()
    # --- Resolve profile early so it can override provider/model ---
    resolved_profile = None
    if profile is not None:
        from agent_forge.profiles import get_profile, load_profiles

        extra_dirs = [profiles_dir] if profiles_dir else None
        profile_registry = load_profiles(extra_dirs)
        try:
            resolved_profile = get_profile(profile, profile_registry)
        except KeyError as exc:
            err_console.print(f"[red]{exc}[/red]")
            sys.exit(1)

        # Profile can override provider/model (CLI flags still take precedence)
        if provider is None and resolved_profile.llm_provider:
            provider = resolved_profile.llm_provider
        if model is None and resolved_profile.llm_model:
            model = resolved_profile.llm_model
        if max_iterations is None and resolved_profile.max_iterations:
            max_iterations = resolved_profile.max_iterations
        if reasoning_effort is None and resolved_profile.reasoning_effort:
            reasoning_effort = resolved_profile.reasoning_effort

    cfg = load_config(
        cli_overrides=_build_cli_overrides(
            model=model,
            provider=provider,
            max_iterations=max_iterations,
            max_cost=max_cost,
            max_duration=max_duration,
            budget_action=budget_action,
            approval_mode=approval_mode,
            sandbox_image=sandbox_image,
            sandbox_dockerfile=sandbox_dockerfile,
            setup_command=setup_command,
            toolchain=toolchain,
            publish_port=publish_port,
            allow_domain=allow_domain,
            network_mode=network_mode,
            sandbox_backend=sandbox_backend,
            network=network,
            command_timeout=command_timeout,
            reasoning_effort=reasoning_effort,
            thinking_mode=thinking_mode,
            thinking_level=thinking_level,
            thinking_budget=thinking_budget,
            subagents=subagents,
            execution_mode=execution_mode,
            diagnostics=diagnostics,
            done_condition=done_condition,
            judge=judge,
            context_reset_tokens=context_reset_tokens,
            protect_path=protect_path,
            allow_check_changes=allow_check_changes,
        )
    )

    _apply_model_profile(cfg, model_profile)

    # Resolve API key / endpoint requirements
    provider_name = cfg.agent.default_provider
    if base_url is not None and provider_name in cfg.providers:
        cfg.providers[provider_name].base_url = base_url.strip()
    api_key = _require_provider_key(cfg, provider_name)

    _validate_verification_mode(verify_command, queue_backend)
    _validate_outputs(outputs, has_check, queue_backend)

    if queue_backend is not None:
        if output_format in MACHINE_FORMATS or report_file is not None:
            err_console.print(
                "[red]Machine-readable output is not supported in queue mode yet.[/red]"
            )
            sys.exit(1)
        asyncio.run(
            _run_agent_queued(
                task,
                repo,
                cfg,
                provider_name,
                api_key,
                queue_backend=queue_backend,
                redis_url=redis_url,
                max_concurrent_runs=max_concurrent_runs,
                allow_changes=allowed_changes,
            )
        )
    else:
        diag_stream = sys.stderr if output_format in MACHINE_FORMATS else sys.stdout
        event_writer = JsonlEventWriter(sys.stdout) if output_format == STREAM_JSON else None
        result = run_headless(
            _run_agent(
                task,
                repo,
                cfg,
                provider_name,
                api_key,
                profile=resolved_profile,
                verify_command=verify_command,
                contract_mode=contract,
                outputs=list(outputs) or None,
                instructions=instructions,
                event_writer=event_writer,
                allow_changes=allowed_changes,
                spec=spec,
            ),
            diagnostics=diag_stream,
            event_writer=event_writer,
            json_errors=output_format == "json",
        )
        _emit_run_output(
            result,
            output_format=output_format,
            report_file=report_file,
            profile=resolved_profile,
            event_writer=event_writer,
            evidence=cfg.evidence,
        )
        _exit_unless_completed(result.state.value)


def _print_receipt(run_id: str, output_format: str) -> None:
    from agent_forge.agent.receipt import receipt_markdown, run_receipt
    from agent_forge.observability.cost import build_pricing_overrides

    found = run_receipt(run_id, pricing_overrides=build_pricing_overrides(load_config()))
    if found is None:
        err_console.print(f"[red]No recorded run:[/red] {run_id}")
        sys.exit(1)
    click.echo(json.dumps(found, indent=2) if output_format == "json" else receipt_markdown(found))


@click.command()
@click.argument("run_id")
@click.option(
    "--output-format",
    default="text",
    type=click.Choice(["text", "json"], case_sensitive=False),
    help="Render a human summary or a machine-readable JSON result.",
)
@click.option(
    "--follow/--no-follow",
    default=False,
    help="Stream live typed run events from the durable event journal.",
)
@click.option(
    "--receipt",
    is_flag=True,
    help="Show what the run changed, ran, verified and cost, from its journal.",
)
def status(run_id: str, output_format: str, follow: bool, receipt: bool) -> None:
    """Show the status and summary of a specific run."""
    from agent_forge.agent.persistence import load_run
    from agent_forge.orchestration.event_stream import RunEventStream

    if receipt:
        _print_receipt(run_id, output_format)
        return
    if follow:
        stream = RunEventStream(run_id)
        _ensure_run_or_stream_exists(run_id, stream)
        _follow_event_stream(stream, after_seq=-1, limit=100, output_format=output_format)
        return

    try:
        agent_run = load_run(run_id)
    except FileNotFoundError:
        err_console.print(f"[red]Run not found:[/red] {run_id}")
        sys.exit(1)

    _emit_run_output(agent_run, output_format=output_format, report_file=None)


@click.command()
@click.argument("run_id")
@click.option(
    "--after-seq",
    default=-1,
    type=int,
    help="Resume reading strictly after this sequence offset.",
)
@click.option(
    "--limit",
    default=100,
    type=int,
    help="Maximum events per page.",
)
@click.option(
    "--follow/--no-follow",
    default=False,
    help="Continue tailing new events until the run reaches a terminal event.",
)
@click.option(
    "--output-format",
    default="text",
    type=click.Choice(["text", "json"], case_sensitive=False),
    help="Render formatted text lines, JSON page (--no-follow), or NDJSON (--follow).",
)
def events(
    run_id: str,
    after_seq: int,
    limit: int,
    follow: bool,
    output_format: str,
) -> None:
    """Inspect or stream typed lifecycle events for a run."""
    from agent_forge.orchestration.event_stream import RunEventStream

    stream = RunEventStream(run_id)
    _ensure_run_or_stream_exists(run_id, stream)

    if follow:
        _follow_event_stream(
            stream,
            after_seq=after_seq,
            limit=limit,
            output_format=output_format,
        )
        return

    page = stream.read_page(after_seq=after_seq, limit=limit)
    if output_format == "json":
        click.echo(page.model_dump_json(indent=2))
        return
    if not page.events:
        click.echo(f"No events found for run {run_id}.")
        return
    for event in page.events:
        click.echo(_format_stream_event_text(event))


# ---------------------------------------------------------------------------
# resume
# ---------------------------------------------------------------------------


@click.command()
@click.argument("run_id")
@click.option(
    "--max-iterations",
    default=None,
    type=int,
    help="Override max ReAct loop iterations when resuming.",
)
@click.option(
    "--max-tokens",
    default=None,
    type=int,
    help="Raise or override token budget when resuming.",
)
@click.option(
    "--max-cost",
    default=None,
    type=float,
    help="Raise or override estimated USD cost budget when resuming.",
)
@click.option(
    "--max-duration",
    default=None,
    type=float,
    help="Raise or override duration budget in seconds when resuming.",
)
@click.option(
    "--verify-command",
    default=None,
    help="Override verification command when resuming.",
)
@click.option(
    "--base-url",
    default=None,
    help="Override the OpenAI-compatible base URL saved with the run.",
)
@click.option(
    "--sandbox-backend",
    default=None,
    type=click.Choice(
        ["docker", "bwrap", "seatbelt", "native", "auto", "remote"], case_sensitive=False
    ),
    help="Sandbox backend to use when resuming.",
)
@click.option(
    "--output-format",
    default="text",
    type=click.Choice(["text", "json", "stream-json"], case_sensitive=False),
    help="A human summary, one JSON result, or live JSON event lines ending with the result.",
)
@click.option(
    "--report-file",
    type=click.Path(dir_okay=False, path_type=Path),
    default=None,
    help="Write the machine-readable run result to a JSON file.",
)
def resume(
    run_id: str,
    max_iterations: int | None,
    max_tokens: int | None,
    max_cost: float | None,
    max_duration: float | None,
    verify_command: str | None,
    base_url: str | None,
    sandbox_backend: str | None,
    output_format: str,
    report_file: Path | None,
) -> None:
    """Resume an interrupted or paused run from its local checkpoint."""
    from agent_forge.agent.checkpoint import load_checkpoint, tell_lost_changes
    from agent_forge.agent.models import RunState
    from agent_forge.orchestration.events import EventBus
    from agent_forge.tools import create_default_registry

    try:
        agent_run, checkpoint = load_checkpoint(run_id)
    except FileNotFoundError as exc:
        err_console.print(f"[red]{exc}[/red]")
        sys.exit(1)

    if agent_run.state not in (RunState.PAUSED, RunState.RUNNING):
        err_console.print(
            f"[red]Run '{run_id}' is in state '{agent_run.state.value}' and cannot resume.[/red]"
        )
        sys.exit(1)

    from agent_forge.agent.waiting_approvals import read_record

    if read_record(run_id) is not None:
        err_console.print(
            f"[red]Run '{run_id}' paused for an approval.[/red] Continue it from the "
            "app that started it, which has the run's tools and the answer."
        )
        sys.exit(1)

    _apply_resume_budget_overrides(
        agent_run.config,
        max_iterations=max_iterations,
        max_tokens=max_tokens,
        max_cost=max_cost,
        max_duration=max_duration,
    )

    if checkpoint.not_captured:
        tell_lost_changes(agent_run, checkpoint.not_captured)
    if base_url is not None:
        agent_run.config.base_url = base_url.strip() or None
    cfg = _config_for_resume(agent_run.config)
    if sandbox_backend is not None:
        cfg.sandbox.backend = sandbox_backend.lower()
    api_key = _require_provider_key(cfg, agent_run.config.provider)
    effective_verify = verify_command if verify_command is not None else checkpoint.verify_command
    output_format = output_format.lower()
    diagnostics = sys.stderr if output_format in MACHINE_FORMATS else sys.stdout
    event_writer = JsonlEventWriter(sys.stdout) if output_format == STREAM_JSON else None

    async def _resume() -> Any:
        event_bus = EventBus()
        if event_writer is not None:
            await event_writer.attach(event_bus)
        return await _execute_with_workspace(
            agent_run,
            cfg,
            agent_run.config.provider,
            api_key,
            create_default_registry(commit_as_host_user=True),
            event_bus,
            verify_command=effective_verify,
            base_revision=checkpoint.base_revision,
            initial_patch=checkpoint.partial_patch,
            stream_tokens=event_writer is not None,
        )

    result = run_headless(
        _resume(),
        diagnostics=diagnostics,
        event_writer=event_writer,
        json_errors=output_format == "json",
    )

    _emit_run_output(
        result,
        output_format=output_format,
        report_file=report_file,
        event_writer=event_writer,
        evidence=cfg.evidence,
    )
    _exit_unless_completed(result.state.value)


@click.command()
@click.argument("run_id")
@click.option("--reason", default="Cancelled by operator", help="Cancellation reason to record.")
def cancel(run_id: str, reason: str) -> None:
    """Cancel a paused or running run and record the cancellation reason."""
    from datetime import UTC, datetime

    from agent_forge.agent.journal import RunJournal
    from agent_forge.agent.models import RunState
    from agent_forge.agent.persistence import load_run, save_run
    from agent_forge.agent.state import transition

    try:
        agent_run = load_run(run_id)
    except FileNotFoundError as exc:
        err_console.print(f"[red]{exc}[/red]")
        sys.exit(1)

    if agent_run.state not in (RunState.PAUSED, RunState.RUNNING):
        err_console.print(
            f"[red]Run '{run_id}' is in state '{agent_run.state.value}' and cannot cancel.[/red]"
        )
        sys.exit(1)

    prev_state = agent_run.state.value
    transition(agent_run, RunState.CANCELLED)
    agent_run.error = reason
    agent_run.completed_at = datetime.now(UTC)
    save_run(agent_run)
    journal = RunJournal(run_id)
    if journal.path.exists():
        journal.append(
            "run_interrupted",
            {
                "source": "cli_cancel",
                "state": RunState.CANCELLED.value,
                "reason": reason,
                "recoverable": False,
            },
            iteration=agent_run.iterations,
        )
        journal.append(
            "state_transition",
            {
                "from_state": prev_state,
                "to_state": RunState.CANCELLED.value,
                "reason": reason,
            },
            iteration=agent_run.iterations,
        )
    console.print(f"[dim]Cancelled run {run_id}: {reason}[/dim]")


def _render_replay_text(replay_result: Any) -> None:
    status_label = "[green]VALID[/green]" if replay_result.valid else "[red]INVALID[/red]"
    summary = (
        f"Run ID: {replay_result.run_id}\n"
        f"Status: {status_label}\n"
        f"States: {' -> '.join(replay_result.state_sequence)}\n"
        f"Iterations: {replay_result.iterations} | LLM turns: {replay_result.llm_turns} | "
        f"Actions: {len(replay_result.actions)} (reused: {replay_result.reused_actions})\n"
        f"Checkpoints: {replay_result.checkpoints} | "
        f"Incomplete: {len(replay_result.incomplete_actions)} | "
        f"Duplicates: {len(replay_result.duplicate_side_effects)}\n"
        f"Tokens: {replay_result.total_tokens.get('total_tokens', 0):,}"
    )
    console.print(Panel(summary, title="Journal Replay"))
    if replay_result.actions:
        table = Table(title="Replayed Actions")
        table.add_column("Seq", justify="right")
        table.add_column("Iter", justify="right")
        table.add_column("Tool", style="cyan")
        table.add_column("Idempotency Key", style="dim")
        table.add_column("Side Effects")
        table.add_column("Exit", justify="right")
        table.add_column("Reused")
        for act in replay_result.actions:
            table.add_row(
                str(act.seq),
                str(act.iteration),
                act.tool_name,
                act.idempotency_key or "—",
                "yes" if act.side_effecting else "no",
                str(act.exit_code),
                "yes" if act.reused else "no",
            )
        console.print(table)
    if replay_result.anomalies:
        for anomaly in replay_result.anomalies:
            err_console.print(f"[red]Anomaly:[/red] {anomaly}")


@click.command()
@click.argument("target")
@click.option(
    "--output-format",
    default="text",
    type=click.Choice(["text", "json"], case_sensitive=False),
    help="Render a human summary or machine-readable JSON replay report.",
)
def replay(target: str, output_format: str) -> None:
    """Deterministically replay and verify a run journal or trajectory file."""
    from agent_forge.agent.journal import replay_journal

    try:
        result = replay_journal(target)
    except (FileNotFoundError, ValueError) as exc:
        err_console.print(f"[red]{exc}[/red]")
        sys.exit(1)

    if output_format == "json":
        click.echo(result.model_dump_json(indent=2))
    else:
        _render_replay_text(result)

    if not result.valid or result.duplicate_side_effects:
        sys.exit(1)


def _run_created_sort_key(run_dir: Path) -> str:
    """Sort key for ``list``: the run's ``created_at`` timestamp, newest last."""
    try:
        meta = json.loads((run_dir / "run.json").read_text())
    except (json.JSONDecodeError, OSError):
        return ""
    created = meta.get("created_at") if isinstance(meta, dict) else None
    return created if isinstance(created, str) else ""


@click.command("list")
def list_runs() -> None:
    """List recent agent runs."""
    runs_dir = USER_CONFIG_DIR / "runs"

    if not runs_dir.exists():
        console.print("[dim]No runs found yet.[/dim]")
        return

    run_dirs = sorted(
        (path for path in runs_dir.iterdir() if (path / "run.json").is_file()),
        key=_run_created_sort_key,
        reverse=True,
    )
    if not run_dirs:
        console.print("[dim]No runs found yet.[/dim]")
        return

    table = Table(title="Recent Runs")
    table.add_column("Run ID", style="cyan", max_width=36)
    table.add_column("State", justify="center")
    table.add_column("Task", max_width=50)
    table.add_column("Iterations", justify="right")
    table.add_column("Created")

    for run_dir in run_dirs[:20]:  # Show last 20
        run_json = run_dir / "run.json"
        if not run_json.exists():
            continue
        try:
            meta = json.loads(run_json.read_text())
        except (json.JSONDecodeError, OSError):
            continue

        state = meta.get("state", "unknown")
        state_color = {
            "completed": "green",
            "failed": "red",
            "verification_failed": "red",
            "timeout": "yellow",
            "cancelled": "dim",
            "paused": "cyan",
            "running": "blue",
            "pending": "white",
        }.get(state, "white")

        task_text = meta.get("task", "")
        if len(task_text) > 50:
            task_text = task_text[:47] + "..."

        table.add_row(
            meta.get("id", run_dir.name),
            f"[{state_color}]{state}[/{state_color}]",
            task_text,
            str(meta.get("iterations", 0)),
            meta.get("created_at", "")[:19],
        )

    console.print(table)
