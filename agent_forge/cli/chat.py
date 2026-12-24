"""`agent-forge chat`: the interactive terminal session."""

from __future__ import annotations

import asyncio
import json
import sys
from dataclasses import replace
from pathlib import Path
from typing import Any

import click

from agent_forge.agent.access import AccessState, load_access, save_access
from agent_forge.cli._console import console, err_console
from agent_forge.cli.access_prompt import (
    terminal_asker,
    terminal_pull_request_asker,
    terminal_wait_asker,
)
from agent_forge.cli.headless import (
    MACHINE_FORMATS,
    STREAM_JSON,
    JsonlEventWriter,
    read_prompt_text,
    run_chat_turn,
    run_headless,
)
from agent_forge.cli.run_support import (
    _apply_model_profile,
    _build_approval_gate,
    _build_cli_overrides,
    _require_provider_key,
)
from agent_forge.config import load_config
from agent_forge.model_preference import remembered_model

# ---------------------------------------------------------------------------
# chat & session (ADE interactive terminal sessions)
# ---------------------------------------------------------------------------


def _load_or_create_chat_session(
    store: Any,
    cfg: Any,
    *,
    repo: str,
    resume: str | None,
    session_id: str | None,
    provider: str | None,
    model: str | None,
    model_profile: str | None,
) -> Any:
    from agent_forge.agent.session import DevSession, validate_session_id

    resolved_repo = str(Path(repo).resolve())
    if resume is not None:
        if resume.strip().lower() == "latest":
            loaded = store.latest_for_repo(resolved_repo)
            if loaded is None:
                err_console.print(f"[red]No saved sessions found for repo:[/red] {resolved_repo}")
                sys.exit(1)
        else:
            try:
                loaded = store.load(resume)
            except (FileNotFoundError, ValueError) as exc:
                err_console.print(f"[red]{exc}[/red]")
                sys.exit(1)
        if provider is not None or model_profile is not None:
            loaded.provider = cfg.agent.default_provider
        else:
            cfg.agent.default_provider = loaded.provider
        if model is not None or model_profile is not None:
            loaded.model = cfg.agent.default_model
        else:
            cfg.agent.default_model = loaded.model
        loaded.approval_mode = cfg.agent.approval_mode
        return loaded

    create_kwargs: dict[str, Any] = {
        "repo_path": resolved_repo,
        "provider": cfg.agent.default_provider,
        "model": cfg.agent.default_model,
        "profile_id": model_profile,
        "approval_mode": cfg.agent.approval_mode,
        "sandbox_backend": cfg.sandbox.backend,
        "sandbox_image": cfg.sandbox.image,
    }
    if session_id is not None:
        try:
            create_kwargs["id"] = validate_session_id(session_id)
        except ValueError as exc:
            err_console.print(f"[red]{exc}[/red]")
            sys.exit(1)
    return DevSession(**create_kwargs)


def _create_chat_runtime(
    cfg: Any,
    dev_session: Any,
    store: Any,
    *,
    approval_gate: Any,
    idle_timeout: float,
    max_cost: float | None = None,
    use_saved_access: bool = True,
) -> Any:
    from agent_forge.agent.chat import ChatSessionRuntime

    return ChatSessionRuntime(
        cfg,
        dev_session,
        store,
        approval_mode=cfg.agent.approval_mode,
        approval_gate=approval_gate,
        idle_timeout_seconds=idle_timeout,
        max_session_cost_usd=max_cost,
        ask_access=terminal_asker(),
        use_saved_access=use_saved_access,
        ask_to_wait=terminal_wait_asker(),
        ask_pr=terminal_pull_request_asker(),
    )


def _run_one_turn(runtime: Any, prompt: str, output_format: str) -> None:
    """Run one scripted turn, print it in *output_format*, and exit non-zero on failure."""
    machine = output_format in MACHINE_FORMATS
    writer = JsonlEventWriter(sys.stdout) if output_format == STREAM_JSON else None
    summary = run_headless(
        run_chat_turn(runtime, prompt, event_writer=writer),
        diagnostics=sys.stderr if machine else sys.stdout,
        event_writer=writer,
        json_errors=machine,
    )
    if writer is not None:
        writer.write_result(summary)
    elif machine:
        click.echo(json.dumps(summary))
    else:
        click.echo(summary["reply"] or f"[{summary['state']}] {summary.get('error') or ''}".strip())
        err_console.print(
            f"[dim]Session {summary['session_id']}. Continue with: "
            f"agent-forge chat --resume {summary['session_id']} --message ...[/dim]"
        )
    if summary["state"] != "completed":
        sys.exit(1)


def _print_status(line: str) -> None:
    # Not markup: Rich would read a mark such as "[ok]" as a style and drop it.
    console.print(line, style="dim", markup=False, highlight=False, soft_wrap=True)


@click.command("chat")
@click.option(
    "--repo",
    default=".",
    type=click.Path(exists=True, file_okay=False),
    help="Path to target repository (default: current directory).",
)
@click.option(
    "--resume",
    default=None,
    help="Resume an existing session by ID or 'latest' for the current repository.",
)
@click.option(
    "--session-id",
    default=None,
    help="Explicit session ID when starting a new session.",
)
@click.option(
    "--sessions-dir",
    type=click.Path(file_okay=False, path_type=Path),
    default=None,
    help="Directory for durable session storage (default: ~/.agent-forge/sessions).",
)
@click.option(
    "--message",
    default=None,
    help="Run one turn with this message and exit ('-' reads standard input).",
)
@click.option(
    "--message-file",
    type=click.Path(dir_okay=False, path_type=Path),
    default=None,
    help="Run one turn with the message in this file and exit.",
)
@click.option(
    "--output-format",
    default="text",
    type=click.Choice(["text", "json", "stream-json"], case_sensitive=False),
    help="With --message: the reply, one JSON object, or live JSON event lines.",
)
@click.option("--provider", default=None, help="LLM provider override.")
@click.option("--model", default=None, help="LLM model override.")
@click.option("--base-url", default=None, help="Override provider OpenAI-compatible base URL.")
@click.option("--model-profile", default=None, help="Named model profile from config.")
@click.option(
    "--approval-mode",
    default=None,
    type=click.Choice(["auto", "prompt", "deny"], case_sensitive=False),
    help="Approval policy for destructive host/tool operations.",
)
@click.option(
    "--access",
    default=None,
    type=click.Choice(["review", "boundary", "auto", "full"], case_sensitive=False),
    help="Access level: what the agent may do without asking, as in Studio.",
)
@click.option(
    "--sandbox-backend",
    default=None,
    type=click.Choice(
        ["docker", "bwrap", "seatbelt", "native", "auto", "remote"], case_sensitive=False
    ),
    help="Sandbox backend override.",
)
@click.option("--sandbox-image", default=None, help="Docker image override for the sandbox.")
@click.option("--toolchain", default=None, help="Toolchain preset override.")
@click.option("--max-iterations", default=None, type=int, help="Maximum iterations per turn.")
@click.option(
    "--max-cost",
    default=None,
    type=float,
    help="Stop starting turns once this session has spent this many USD (estimate).",
)
@click.option(
    "--idle-timeout",
    default=1800.0,
    type=float,
    help="Seconds of idle time before restarting the warm sandbox (<=0 disables).",
)
@click.option(
    "--stream/--no-stream",
    default=True,
    help="Stream assistant tokens live during interactive turns.",
)
@click.option(
    "--history-file",
    type=click.Path(dir_okay=False, path_type=Path),
    default=None,
    help="Path for persistent prompt history (default: ~/.agent-forge/chat_history).",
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
def chat(
    repo: str,
    resume: str | None,
    session_id: str | None,
    sessions_dir: Path | None,
    message: str | None,
    message_file: Path | None,
    output_format: str,
    provider: str | None,
    model: str | None,
    base_url: str | None,
    model_profile: str | None,
    approval_mode: str | None,
    access: str | None,
    sandbox_backend: str | None,
    sandbox_image: str | None,
    toolchain: str | None,
    max_iterations: int | None,
    max_cost: float | None,
    idle_timeout: float,
    stream: bool,
    history_file: Path | None,
    subagents: bool | None,
    execution_mode: str | None,
    diagnostics: bool | None,
) -> None:
    """Start or resume a multi-turn session with a warm sandbox.

    Without --message this is an interactive terminal session. With --message
    it runs one turn and exits, so a script can continue the session later
    with --resume.
    """
    from agent_forge.agent.chat import run_chat_repl
    from agent_forge.agent.session import SessionStore

    output_format = output_format.lower()
    one_turn = message is not None or message_file is not None
    prompt = read_prompt_text(message, message_file, option="--message") if one_turn else None
    if not one_turn and output_format != "text":
        raise click.UsageError("--output-format needs --message or --message-file.")

    if access and approval_mode:
        raise click.UsageError("Use --access or --approval-mode, not both.")

    cfg = load_config(
        cli_overrides=_build_cli_overrides(
            model=model,
            provider=provider,
            max_iterations=max_iterations,
            approval_mode=approval_mode,
            sandbox_image=sandbox_image,
            toolchain=toolchain,
            sandbox_backend=sandbox_backend,
            subagents=subagents,
            execution_mode=execution_mode,
            diagnostics=diagnostics,
        )
    )
    _apply_model_profile(cfg, model_profile)
    if not one_turn and not (resume or provider or model or model_profile):
        # Start where the user left off, in Studio or here. A script keeps the config's model.
        picked = remembered_model(cfg.providers)
        if picked is not None:
            cfg.agent.default_provider, cfg.agent.default_model = picked

    store = SessionStore(base_dir=sessions_dir)
    dev_session = _load_or_create_chat_session(
        store,
        cfg,
        repo=repo,
        resume=resume,
        session_id=session_id,
        provider=provider,
        model=model,
        model_profile=model_profile,
    )
    if access:
        kept = load_access(dev_session) or AccessState(access)
        save_access(dev_session, replace(kept, level=access.lower()))
    active_provider = dev_session.provider
    if base_url is not None and active_provider in cfg.providers:
        cfg.providers[active_provider].base_url = base_url.strip()
    _require_provider_key(cfg, active_provider)

    runtime = _create_chat_runtime(
        cfg,
        dev_session,
        store,
        approval_gate=_build_approval_gate(cfg.agent.approval_mode),
        idle_timeout=idle_timeout,
        max_cost=max_cost,
        # An --approval-mode given now wins over a level picked earlier, here or in Studio.
        use_saved_access=approval_mode is None,
    )
    if prompt is not None:
        _run_one_turn(runtime, prompt, output_format)
        return

    def _write_stream_chunk(chunk: str) -> None:
        sys.stdout.write(chunk)
        sys.stdout.flush()

    asyncio.run(
        run_chat_repl(
            runtime,
            output_fn=click.echo,
            stream_fn=_write_stream_chunk if stream else None,
            status_fn=_print_status,
            history_path=history_file,
            stream_tokens=stream,
        )
    )
