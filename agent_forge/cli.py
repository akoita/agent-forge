"""Click CLI entrypoint for Agent Forge."""

from __future__ import annotations

import asyncio
import contextlib
import json
import os
import shlex
import shutil
import signal
import subprocess
import sys
from contextlib import nullcontext, redirect_stdout
from dataclasses import asdict
from pathlib import Path
from typing import TYPE_CHECKING, Any

import click
from rich.console import Console
from rich.json import JSON
from rich.panel import Panel
from rich.table import Table

from agent_forge.config import USER_CONFIG_DIR, ForgeConfig, load_config
from agent_forge.llm.credentials import resolve_api_key
from agent_forge.llm.factory import create_provider, provider_names

if TYPE_CHECKING:
    from typing import Literal

    from agent_forge.orchestration.event_stream import RunEventStream, StreamEvent
    from agent_forge.sandbox.base import SandboxConfig

console = Console()
err_console = Console(stderr=True)


# Commands whose console log level follows ``logging.level`` (long-running servers).
_SERVER_COMMANDS = frozenset({"serve"})


@click.group()
@click.version_option(package_name="agent-forge")
@click.option(
    "-v",
    "--verbose",
    count=True,
    help="Show runtime logs on stderr: -v for INFO, -vv for DEBUG.",
)
@click.pass_context
def main(ctx: click.Context, verbose: int) -> None:
    """Agent Forge — Sandboxed AI coding agent runtime."""
    _configure_cli_logging(ctx.invoked_subcommand, verbose)


def _configure_cli_logging(command: str | None, verbose: int) -> None:
    """Send runtime logs to stderr and keep interactive commands quiet by default.

    Interactive commands log warnings and errors only, so results stay readable.
    ``-v``/``-vv`` or an explicit ``AGENT_FORGE_LOGGING_LEVEL`` raise the level.
    Server commands use the configured ``logging.level``.
    """
    from agent_forge.config import LoggingSettings
    from agent_forge.config import load_config as load_forge_config
    from agent_forge.observability.logger import setup_logging

    try:
        settings = load_forge_config().logging
    except Exception:  # noqa: BLE001 — a bad config is reported by the command itself
        settings = None
    if not isinstance(settings, LoggingSettings):
        settings = None
    if verbose >= 2:
        level = "DEBUG"
    elif verbose == 1:
        level = "INFO"
    elif os.environ.get("AGENT_FORGE_LOGGING_LEVEL") or command in _SERVER_COMMANDS:
        level = settings.level if settings is not None else "INFO"
    else:
        level = "WARNING"
    setup_logging(
        level=level,
        log_file=settings.log_file if settings is not None else "",
        console_format=settings.format if settings is not None else "text",
    )


@main.group()
def models() -> None:
    """Inspect and qualify configured models."""


@models.command("validate")
@click.argument("profile")
@click.option("--live", is_flag=True, help="Allow a limited, two-turn provider API probe.")
@click.option("--fix-repo", type=click.Path(exists=True, file_okay=False, path_type=Path))
@click.option("--fix-task", help="Coding task for an independently graded fixture.")
@click.option("--verify-command", help="Check to run on a fresh checkout with the candidate patch.")
def validate_model(
    profile: str,
    live: bool,
    fix_repo: Path | None,
    fix_task: str | None,
    verify_command: str | None,
) -> None:
    """Report tool and coding qualification for a configured model profile."""
    from agent_forge.llm.qualification import qualification_report

    _validate_fix_options(live, fix_repo, fix_task, verify_command)
    config = load_config()
    diagnostics = sys.stderr
    with redirect_stdout(diagnostics):
        try:
            report = qualification_report(config, profile, live=live)
            if fix_repo is not None and fix_task and verify_command:
                report["independent_fix"] = _grade_model_fix(
                    config,
                    profile,
                    fix_repo,
                    fix_task,
                    verify_command,
                    report["live_tool_exchange"],
                )
        except ValueError as exc:
            raise click.ClickException(str(exc)) from exc
        finally:
            diagnostics.flush()

    click.echo(json.dumps(report, indent=2))
    for key in ("live_tool_exchange", "independent_fix"):
        stage = report[key]
        if isinstance(stage, dict) and stage["status"] == "failed":
            raise click.exceptions.Exit(1)


def _validate_fix_options(
    live: bool, repo: Path | None, task: str | None, command: str | None
) -> None:
    if any(value is not None for value in (repo, task, command)) and not (
        live and repo and task and task.strip() and command and command.strip()
    ):
        msg = "A coding probe requires --live, --fix-repo, --fix-task, and --verify-command."
        raise click.UsageError(msg)


def _grade_model_fix(
    config: ForgeConfig, name: str, repo: Path, task: str, command: str, live_result: object
) -> dict[str, object]:
    from agent_forge.llm.qualification import (
        resolve_model_profile,
        resolve_profile_credentials,
    )

    if not isinstance(live_result, dict) or live_result["status"] != "passed":
        return {"status": "not_run", "reason": "Live tool exchange did not pass."}

    profile = resolve_model_profile(config, name)
    key_env, api_key, key_required = resolve_profile_credentials(config, profile)
    if key_required and not api_key:
        return {"status": "failed", "reason": f"Missing credential variable {key_env}."}

    run_config = config.model_copy(deep=True)
    _apply_model_profile(run_config, name)
    run_config.agent.max_iterations = min(run_config.agent.max_iterations, 6)
    run_config.agent.max_tokens_per_run = min(run_config.agent.max_tokens_per_run, 24_000)
    run_config.sandbox.network_enabled = False
    run_config.sandbox.writable_cache_mounts = False

    async def bounded_run() -> Any:
        async with asyncio.timeout(180):
            return await _run_agent(
                task, str(repo), run_config, profile.provider, api_key, verify_command=command
            )

    try:
        run = asyncio.run(bounded_run())
    except TimeoutError:
        return {"status": "failed", "reason": "Coding probe exceeded its 180-second deadline."}
    except SystemExit:
        return {"status": "failed", "reason": "Coding probe could not run. See stderr."}
    except Exception as exc:  # noqa: BLE001 — report any setup failure in the JSON result
        return {
            "status": "failed",
            "reason": (
                f"Coding probe could not run ({type(exc).__name__}: {exc}). "
                f"Check the sandbox backend ({run_config.sandbox.backend}); "
                "run agent-forge doctor to see which sandbox works here."
            ),
        }

    verification = run.verification
    passed = verification is not None and verification.passed and run.state.value == "completed"
    return {
        "status": "passed" if passed else "failed",
        "reason": verification.reason if verification is not None else run.error,
        "run_id": run.id,
        "total_tokens": asdict(run.total_tokens),
        "base_revision": verification.base_revision if verification is not None else None,
        "check_exit_code": verification.exit_code if verification is not None else None,
        "patch": (
            str(USER_CONFIG_DIR / "runs" / run.id / "change.patch")
            if verification is not None and verification.patch
            else None
        ),
    }


@models.command("benchmark")
@click.option(
    "--profile",
    "profiles",
    multiple=True,
    help="Model profile to benchmark (defaults to all configured profiles).",
)
@click.option(
    "--task",
    "tasks",
    multiple=True,
    help="Benchmark task ID to run (defaults to all built-in tasks).",
)
@click.option(
    "--suite",
    type=click.Choice(["smoke", "full"]),
    default=None,
    help="Select built-in task suite tier (smoke or full).",
)
@click.option("--attempts", default=1, type=int, help="Attempts per task for each profile.")
@click.option(
    "--sandbox-backend",
    default=None,
    help="Override sandbox backend (docker, bwrap, seatbelt, native, auto).",
)
@click.option("--max-iterations", default=8, type=int, help="Max iterations per task attempt.")
@click.option("--max-tokens", default=40_000, type=int, help="Max token budget per attempt.")
@click.option(
    "--output-json",
    type=click.Path(dir_okay=False, path_type=Path),
    default=None,
    help="Write the JSON benchmark report to this file.",
)
@click.option(
    "--output-md",
    type=click.Path(dir_okay=False, path_type=Path),
    default=None,
    help="Write a Markdown summary report to this file.",
)
@click.option(
    "--trajectory-dir",
    type=click.Path(file_okay=False, path_type=Path),
    default=None,
    help="Directory to write per-attempt JSONL trajectories.",
)
def benchmark_models(
    profiles: tuple[str, ...],
    tasks: tuple[str, ...],
    suite: Literal["smoke", "full"] | None,
    attempts: int,
    sandbox_backend: str | None,
    max_iterations: int,
    max_tokens: int,
    output_json: Path | None,
    output_md: Path | None,
    trajectory_dir: Path | None,
) -> None:
    """Benchmark configured model profiles on pinned coding tasks."""
    from agent_forge.eval import render_markdown_report, run_benchmark

    config = load_config()
    diagnostics = sys.stderr
    with redirect_stdout(diagnostics):
        try:
            report = asyncio.run(
                run_benchmark(
                    config,
                    profile_names=list(profiles) if profiles else None,
                    task_ids=list(tasks) if tasks else None,
                    suite=suite,
                    attempts=attempts,
                    sandbox_backend=sandbox_backend,
                    max_iterations=max_iterations,
                    max_tokens_per_run=max_tokens,
                    trajectory_dir=trajectory_dir,
                )
            )
        except ValueError as exc:
            raise click.ClickException(str(exc)) from exc
        finally:
            diagnostics.flush()

    json_payload = report.model_dump_json(indent=2) + "\n"
    if output_json is not None:
        output_json.parent.mkdir(parents=True, exist_ok=True)
        output_json.write_text(json_payload, encoding="utf-8")
    if output_md is not None:
        output_md.parent.mkdir(parents=True, exist_ok=True)
        output_md.write_text(render_markdown_report(report), encoding="utf-8")

    click.echo(json_payload.rstrip("\n"))


def _build_capability_entry(
    config: ForgeConfig,
    item: Any,
    *,
    probe: bool,
) -> dict[str, Any]:
    from agent_forge.llm.capabilities import resolve_capabilities
    from agent_forge.llm.qualification import (
        probe_endpoint_capabilities,
        resolve_profile_api_mode,
        resolve_profile_base_url,
        resolve_profile_capabilities,
    )

    if probe:
        probe_result = asyncio.run(probe_endpoint_capabilities(config, item))
        return {
            "provider": item.provider,
            "model": item.model,
            **probe_result.capabilities.to_dict(),
            "probe": {
                "reachable": probe_result.reachable,
                "model_listed": probe_result.model_listed,
                "checks": probe_result.checks,
                "error": probe_result.error,
            },
        }
    caps = resolve_capabilities(
        item.provider,
        item.model,
        api_mode=resolve_profile_api_mode(config, item),
        base_url=resolve_profile_base_url(config, item),
        overrides=resolve_profile_capabilities(config, item),
    )
    return {
        "provider": item.provider,
        "model": item.model,
        **caps.to_dict(),
    }


def _render_capabilities_table(payload: dict[str, dict[str, Any]]) -> None:
    table = Table(title="Model Capabilities", show_lines=False)
    table.add_column("Profile", style="bold")
    table.add_column("Provider")
    table.add_column("Protocol")
    table.add_column("Enabled Capabilities")
    for name, entry in payload.items():
        enabled = ", ".join(k for k, v in entry.items() if isinstance(v, bool) and v)
        table.add_row(name, str(entry["provider"]), str(entry["api_protocol"]), enabled or "-")
    console.print(table)


@models.command("list")
def models_list() -> None:
    """List configured model profiles and whether their API key is set."""
    config = load_config()
    if not config.model_profiles:
        console.print("[dim]No model profiles configured in agent-forge.toml.[/dim]")
        return
    table = Table(title="Model Profiles")
    table.add_column("Profile", style="cyan")
    table.add_column("Provider")
    table.add_column("Model")
    table.add_column("Key")
    for name, item in config.model_profiles.items():
        provider_cfg = config.providers.get(item.provider)
        key_env = item.api_key_env or (provider_cfg.api_key_env if provider_cfg else "")
        if not key_env:
            key_status = "[dim]not needed[/dim]"
        elif os.environ.get(key_env):
            key_status = f"[green]{key_env} set[/green]"
        elif resolve_api_key(key_env).source == "stored":
            key_status = "[green]saved key[/green]"
        else:
            key_status = f"[yellow]{key_env} missing[/yellow]"
        table.add_row(name, item.provider, item.model, key_status)
    console.print(table)
    console.print("Use one with: agent-forge run --model-profile <profile> ...")


@models.command("capabilities")
@click.argument("profile", required=False, default=None)
@click.option(
    "--output-format",
    default="text",
    type=click.Choice(["text", "json"], case_sensitive=False),
    help="Render a human table or machine-readable JSON capability payload.",
)
@click.option(
    "--probe",
    is_flag=True,
    default=False,
    help="Probe configured endpoint(s) live for tool calling and structured output support.",
)
def model_capabilities(profile: str | None, output_format: str, probe: bool) -> None:
    """Inspect declared provider capabilities for configured model profiles."""
    from agent_forge.llm.qualification import resolve_model_profile

    config = load_config()
    if profile is not None:
        try:
            targets = {profile: resolve_model_profile(config, profile)}
        except ValueError as exc:
            raise click.ClickException(str(exc)) from exc
    else:
        targets = dict(config.model_profiles)

    payload = {
        name: _build_capability_entry(config, item, probe=probe) for name, item in targets.items()
    }

    if output_format == "json":
        click.echo(json.dumps(payload, indent=2))
        return

    _render_capabilities_table(payload)


# ---------------------------------------------------------------------------
# run
# ---------------------------------------------------------------------------


@main.command()
@click.option("--task", required=True, help="Coding task description")
@click.option("--repo", required=True, help="Path to target repository")
@click.option("--verify-command", help="Verify a coding patch from a fresh Git checkout.")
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
    help="Thinking level for Gemini 3.x / next-gen models.",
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
    help="LLM provider (gemini, openai, openai-compatible, openrouter, anthropic)",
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
    type=click.Choice(["docker", "bwrap", "seatbelt", "native", "auto"], case_sensitive=False),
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
    type=click.Choice(["text", "json"], case_sensitive=False),
    help="Render a human summary or a machine-readable JSON result.",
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
def run(
    task: str,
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
    model_profile: str | None,
    reasoning_effort: str | None,
    thinking_mode: str | None,
    thinking_level: str | None,
    thinking_budget: int | None,
    contract: str,
    subagents: bool | None,
    execution_mode: str | None,
    diagnostics: bool | None,
) -> None:
    """Run an agent task on a repository."""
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
        )
    )

    _apply_model_profile(cfg, model_profile)

    # Resolve API key / endpoint requirements
    provider_name = cfg.agent.default_provider
    if base_url is not None and provider_name in cfg.providers:
        cfg.providers[provider_name].base_url = base_url.strip()
    api_key = _require_provider_key(cfg, provider_name)

    _validate_verification_mode(verify_command, queue_backend)

    if queue_backend is not None:
        if output_format == "json" or report_file is not None:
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
            )
        )
    else:
        diag_stream = sys.stderr if output_format == "json" else sys.stdout
        with redirect_stdout(diag_stream):
            try:
                result = asyncio.run(
                    _run_agent(
                        task,
                        repo,
                        cfg,
                        provider_name,
                        api_key,
                        profile=resolved_profile,
                        verify_command=verify_command,
                        contract_mode=contract,
                    ),
                )
            finally:
                diag_stream.flush()
        _emit_run_output(
            result,
            output_format=output_format,
            report_file=report_file,
            profile=resolved_profile,
        )
        _exit_on_verification_failure(verify_command, result.state.value)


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


def _validate_verification_mode(command: str | None, queue_backend: str | None) -> None:
    if command is not None and (queue_backend is not None or not command.strip()):
        msg = "--verify-command requires direct mode and a non-empty command."
        raise click.UsageError(msg)


def _exit_on_verification_failure(command: str | None, state: str) -> None:
    if state == "verification_failed" or (command is not None and state != "completed"):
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
) -> Any:
    """Execute the full agent pipeline (direct mode).

    Creates an ``EventBus`` so lifecycle events are emitted even in
    direct mode — this enables observability subscribers.
    """
    from agent_forge.agent.contracts import resolve_completion_contract
    from agent_forge.agent.models import AgentRun
    from agent_forge.agent.runner import (
        _attach_mcp_tools,
        _resolve_context_engine_for_config,
        attach_skill_tool,
        attach_subagent_tool,
        render_task_system_prompt,
    )
    from agent_forge.orchestration.events import EventBus
    from agent_forge.tools import create_default_registry

    sandbox_config = _build_sandbox_config(cfg, repo_path=repo)
    agent_config = _build_agent_config(cfg, provider_name, profile=profile)
    prompt_scope = profile.prompt_scope if profile else None
    completion_contract = resolve_completion_contract(
        profile=profile,
        contract_mode=contract_mode,
        has_verifier=verify_command is not None,
    )
    context_engine = _resolve_context_engine_for_config(repo, task, cfg, agent_config)

    event_bus = EventBus()
    tools = create_default_registry()
    attach_skill_tool(cfg, tools, repo)
    mcp_manager = await _attach_mcp_tools(cfg, tools)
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
        )
        agent_run = AgentRun(task=task, repo_path=repo, config=agent_config)
        run_holder.append(agent_run)
        ws_kwargs: dict[str, Any] = {"verify_command": verify_command}
        if completion_contract is not None:
            ws_kwargs["completion_contract"] = completion_contract
        if context_engine is not None:
            ws_kwargs["context_engine"] = context_engine
        return await _execute_with_workspace(
            agent_run,
            cfg,
            provider_name,
            api_key,
            tools,
            event_bus,
            **ws_kwargs,
        )
    finally:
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
) -> Any:
    from functools import partial

    from agent_forge.agent.budget import CancellationToken
    from agent_forge.agent.checkpoint import save_checkpoint
    from agent_forge.agent.runner import execute_agent_run
    from agent_forge.agent.verification import VerificationWorkspace
    from agent_forge.orchestration.event_stream import JournalEventSink
    from agent_forge.sandbox.factory import create_sandbox

    sandbox_config = _build_sandbox_config(cfg, repo_path=agent_run.repo_path)
    sandbox = create_sandbox(sandbox_config)
    sink = JournalEventSink(run_id=agent_run.id)
    cancellation_token = CancellationToken()
    verification_workspace = (
        VerificationWorkspace(
            agent_run.repo_path,
            verify_command,
            base_revision=base_revision,
            initial_patch=initial_patch,
        )
        if verify_command is not None
        else nullcontext()
    )

    with console.status("[bold green]Agent running...", spinner="dots"):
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
                            approval_gate=_build_approval_gate(cfg.agent.approval_mode),
                            on_checkpoint=on_checkpoint,
                            cancellation_token=cancellation_token,
                            base_revision=run_base_revision,
                            verify_command=verify_command,
                            completion_contract=completion_contract,
                            context_engine=context_engine,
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

    agent_config = _build_agent_config(cfg, provider_name)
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
    task_runner = _make_task_runner(cfg, provider_name, api_key, event_bus)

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
) -> Any:
    """Build an async callable that the Worker invokes for each task.

    Delegates composition and execution to :func:`agent_forge.agent.runner.run_agent_task`
    so CLI queued mode shares one runner code path with the hosted service.
    """

    async def _runner(task: Any) -> Any:
        from agent_forge.agent.runner import run_agent_task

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
        )

    return _runner


def _build_sandbox_config(cfg: Any, *, repo_path: str | Path | None = None) -> SandboxConfig:
    """Convert resolved app config into a sandbox runtime config."""
    from agent_forge.agent.runner import build_sandbox_config

    return build_sandbox_config(cfg, repo_path=repo_path)


def _build_approval_gate(mode: object) -> Any:
    """Create an ``ApprovalGate`` that prompts interactively only on a TTY."""
    from agent_forge.agent.approvals import ApprovalGate, ApprovalRequest

    normalized = mode if isinstance(mode, str) else "auto"
    if normalized != "prompt" or not sys.stdin.isatty():
        return ApprovalGate(mode=normalized)

    async def _confirm(request: ApprovalRequest) -> bool:
        prompt = f"Approve destructive {request.tool_name} ({request.category}): {request.reason}?"
        return bool(click.confirm(prompt, default=False, err=True))

    return ApprovalGate(mode=normalized, callback=_confirm)


def _build_agent_config(
    cfg: Any,
    provider_name: str,
    *,
    profile: Any | None = None,
) -> Any:
    """Build an ``AgentConfig`` from resolved settings (see ``runner.build_agent_config``)."""
    from agent_forge.agent.runner import build_agent_config

    return build_agent_config(cfg, provider_name, profile=profile)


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
) -> dict[str, Any] | None:
    """Collect non-empty CLI overrides into config dotted keys."""
    mapping = {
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
    from agent_forge.tools.report_problem import REPORT_PROBLEM_TOOL

    problems: list[dict[str, str]] = []
    for invocation in getattr(run, "tool_invocations", None) or []:
        meta = invocation.result.metadata
        if invocation.tool_name == REPORT_PROBLEM_TOOL and isinstance(meta, dict):
            problem = meta.get("problem")
            if isinstance(problem, dict):
                problems.append(
                    {"kind": str(problem.get("kind")), "detail": str(problem.get("detail"))}
                )
    return problems


def _print_reported_problems(run: Any) -> None:
    for problem in _reported_problems(run):
        console.print(
            f"[yellow]Problem reported ({problem['kind']}):[/yellow] {problem['detail']}",
            soft_wrap=True,
        )


def _tool_call_counts(run: Any) -> str:
    """Summarize tool calls as ``name xN`` pairs in first-use order."""
    counts: dict[str, int] = {}
    for invocation in getattr(run, "tool_invocations", None) or []:
        name = str(getattr(invocation, "tool_name", "") or "")
        if name:
            counts[name] = counts.get(name, 0) + 1
    return ", ".join(f"{name} x{count}" for name, count in counts.items())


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
        table.add_row("Verification", run.verification.reason)
        table.add_row("Base revision", run.verification.base_revision)
        if run.verification.patch:
            table.add_row("Patch", "saved (path below)")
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
        payload["verification"] = asdict(verification)
        if verification.patch:
            artifacts = payload["artifacts"]
            if isinstance(artifacts, dict):
                artifacts["patch"] = str(run_dir / "change.patch")
    from agent_forge.agent.contracts import ContractEvaluation

    contract_eval = getattr(run, "contract_evaluation", None)
    if isinstance(contract_eval, ContractEvaluation):
        payload["completion_contract"] = contract_eval.model_dump(mode="json")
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
) -> None:
    """Emit either rich text or machine-readable JSON for a run."""
    payload = _run_output_payload(run, profile=profile)

    if report_file is not None:
        report_file.parent.mkdir(parents=True, exist_ok=True)
        report_file.write_text(json.dumps(payload, indent=2) + "\n", encoding="utf-8")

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


@main.command()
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
def status(run_id: str, output_format: str, follow: bool) -> None:
    """Show the status and summary of a specific run."""
    from agent_forge.agent.persistence import load_run
    from agent_forge.orchestration.event_stream import RunEventStream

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


@main.command()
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


@main.command()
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
    type=click.Choice(["docker", "bwrap", "seatbelt", "native", "auto"], case_sensitive=False),
    help="Sandbox backend to use when resuming.",
)
@click.option(
    "--output-format",
    default="text",
    type=click.Choice(["text", "json"], case_sensitive=False),
    help="Render a human summary or a machine-readable JSON result.",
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
    from agent_forge.agent.checkpoint import load_checkpoint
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

    _apply_resume_budget_overrides(
        agent_run.config,
        max_iterations=max_iterations,
        max_tokens=max_tokens,
        max_cost=max_cost,
        max_duration=max_duration,
    )

    if base_url is not None:
        agent_run.config.base_url = base_url.strip() or None
    cfg = _config_for_resume(agent_run.config)
    if sandbox_backend is not None:
        cfg.sandbox.backend = sandbox_backend.lower()
    api_key = _require_provider_key(cfg, agent_run.config.provider)
    effective_verify = verify_command if verify_command is not None else checkpoint.verify_command
    diagnostics = sys.stderr if output_format == "json" else sys.stdout
    with redirect_stdout(diagnostics):
        try:
            result = asyncio.run(
                _execute_with_workspace(
                    agent_run,
                    cfg,
                    agent_run.config.provider,
                    api_key,
                    create_default_registry(),
                    EventBus(),
                    verify_command=effective_verify,
                    base_revision=checkpoint.base_revision,
                    initial_patch=checkpoint.partial_patch,
                )
            )
        finally:
            diagnostics.flush()

    _emit_run_output(result, output_format=output_format, report_file=report_file)
    _exit_on_verification_failure(effective_verify, result.state.value)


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


@main.command()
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


@main.command()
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


# ---------------------------------------------------------------------------
# list
# ---------------------------------------------------------------------------


@main.command()
def doctor() -> None:
    """Check that this machine has what a real run needs, and say how to fix gaps."""
    from agent_forge.doctor import run_checks

    cfg = load_config()
    checks = run_checks(cfg, studio_app=_REPO_STUDIO_APP)
    marks = {"ok": "[green]✓[/green]", "missing": "[red]✗[/red]", "optional": "[yellow]![/yellow]"}
    for check in checks:
        console.print(f"{marks[check.status]} [bold]{check.name}[/bold]: {check.detail}")
        if check.hint and check.status != "ok":
            console.print(f"    {check.hint}")
    if any(check.status == "missing" for check in checks):
        console.print("\n[red]Fix the ✗ lines above before a real run.[/red]")
        sys.exit(1)
    console.print("\n[green]Ready.[/green] Try the quick start in README.md.")


def _run_created_sort_key(run_dir: Path) -> str:
    """Sort key for ``list``: the run's ``created_at`` timestamp, newest last."""
    try:
        meta = json.loads((run_dir / "run.json").read_text())
    except (json.JSONDecodeError, OSError):
        return ""
    created = meta.get("created_at") if isinstance(meta, dict) else None
    return created if isinstance(created, str) else ""


@main.command("list")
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


# ---------------------------------------------------------------------------
# config
# ---------------------------------------------------------------------------


@main.command()
def config() -> None:
    """Show the resolved configuration."""
    cfg = load_config()
    console.print(
        Panel(
            JSON(cfg.model_dump_json(indent=2)),
            title="[bold]Resolved Configuration",
            border_style="blue",
        )
    )


# ---------------------------------------------------------------------------
# serve
# ---------------------------------------------------------------------------


@main.command()
@click.option("--host", default=None, help="Bind host override.")
@click.option("--port", default=None, type=int, help="Bind port override.")
@click.option(
    "--service-root",
    type=click.Path(file_okay=False, path_type=Path),
    default=None,
    help="Override the hosted service root directory.",
)
@click.option(
    "--persona",
    default=None,
    help="Agent profile to bind this instance to (multi-instance mode).",
)
@click.option(
    "--instance-id",
    default=None,
    help="Unique instance ID for workspace isolation (multi-instance mode).",
)
def serve(
    host: str | None,
    port: int | None,
    service_root: Path | None,
    persona: str | None,
    instance_id: str | None,
) -> None:
    """Run the hosted FastAPI service."""
    try:
        import uvicorn

        from agent_forge.service import create_app
    except ImportError:
        err_console.print(
            "[red]Hosted service dependencies missing.[/red] "
            "Install with: pip install 'agent-forge\\[service]'"
        )
        sys.exit(1)

    cli_overrides: dict[str, Any] = {}
    if host is not None:
        cli_overrides["service.host"] = host
    if port is not None:
        cli_overrides["service.port"] = port
    if service_root is not None:
        cli_overrides["service.root_dir"] = str(service_root)

    cfg = load_config(cli_overrides=cli_overrides or None)

    try:
        app = create_app(
            service_root=Path(cfg.service.root_dir).expanduser(),
            config=cfg,
            instance_id=instance_id,
            persona=persona,
        )
    except (ImportError, RuntimeError) as exc:
        from rich.markup import escape

        err_console.print(f"[red]Hosted service unavailable:[/red] {escape(str(exc))}")
        sys.exit(1)

    uvicorn.run(app, host=cfg.service.host, port=cfg.service.port)


# ---------------------------------------------------------------------------
# extensions
# ---------------------------------------------------------------------------


@main.group()
def extensions() -> None:
    """Manage Agent Forge extensions."""


@extensions.command("list")
def extensions_list() -> None:
    """List installed Agent Forge extensions."""
    from agent_forge.extensions.discovery import (
        discover_extension_profile_dirs,
        discover_extension_workflow_dirs,
        discover_extensions,
    )
    from agent_forge.tools.plugins import discover_tool_plugins

    exts = discover_extensions()

    # Also discover standalone profile/workflow dirs and tool plugins for
    # extensions that only register profiles, workflows, or tools (no metadata).
    profile_dirs = discover_extension_profile_dirs()
    workflow_dirs = discover_extension_workflow_dirs()
    tool_plugins = discover_tool_plugins()

    if not exts and not profile_dirs and not workflow_dirs and not tool_plugins:
        console.print("[dim]No extensions installed.[/dim]")
        return

    table = Table(title="Installed Extensions")
    table.add_column("Extension", style="cyan")
    table.add_column("Version", justify="center")
    table.add_column("Profiles", style="green")
    table.add_column("Tools", style="yellow")
    table.add_column("Prompts", style="magenta")
    table.add_column("Workflows", style="blue")
    table.add_column("Description")

    for ext in exts:
        table.add_row(
            ext.name,
            ext.version or "—",
            ", ".join(ext.profiles) if ext.profiles else "—",
            ", ".join(ext.tools) if ext.tools else "—",
            ", ".join(ext.prompts) if ext.prompts else "—",
            ", ".join(ext.workflows) if ext.workflows else "—",
            ext.description or "—",
        )

    # Show orphan profile dirs (registered via agent_forge.profiles but
    # not via agent_forge.extensions).
    known_names = {ext.name for ext in exts}
    for pdir in profile_dirs:
        if pdir.name not in known_names:
            table.add_row(
                f"(profiles: {pdir.name})",
                "—",
                str(pdir),
                "—",
                "—",
                "—",
                "Profile directory (no extension metadata)",
            )

    # Show orphan workflow dirs.
    for wdir in workflow_dirs:
        if wdir.name not in known_names:
            workflows = [f.stem for f in sorted(wdir.iterdir()) if f.suffix == ".md"]
            table.add_row(
                f"(workflows: {wdir.name})",
                "—",
                "—",
                "—",
                "—",
                ", ".join(workflows) if workflows else str(wdir),
                "Workflow directory (no extension metadata)",
            )

    # Show orphan tool plugins.
    known_tools: set[str] = set()
    for ext in exts:
        known_tools.update(ext.tools)
    for tp in tool_plugins:
        if tp.name not in known_tools:
            table.add_row(
                f"(tool: {tp.name})",
                "—",
                "—",
                tp.name,
                "—",
                "—",
                f"Tool plugin ({tp.value})",
            )

    console.print(table)


# ---------------------------------------------------------------------------
# init-extension
# ---------------------------------------------------------------------------


@main.command("init-extension")
@click.argument("name")
@click.option(
    "--target-dir",
    type=click.Path(file_okay=False, path_type=Path),
    default=None,
    help="Parent directory to create the project in (defaults to cwd).",
)
def init_extension(name: str, target_dir: Path | None) -> None:
    """Scaffold a new Agent Forge extension project.

    Creates a canonical extension project structure with pre-configured
    entry points, a sample profile, and a sample tool.
    """
    from agent_forge.extensions.scaffolding import ScaffoldError, scaffold_extension

    try:
        project_path = scaffold_extension(name, target_dir=target_dir)
    except ScaffoldError as exc:
        err_console.print(f"[red]{exc}[/red]")
        sys.exit(1)

    console.print(f"[green]✓[/green] Extension project created at [bold]{project_path}[/bold]")
    console.print()
    console.print("Next steps:")
    console.print(f"  cd {project_path.name}")
    console.print("  pip install -e '.[dev]'")
    console.print("  pytest")
    console.print("  agent-forge extensions list")


# ---------------------------------------------------------------------------
# worktrees
# ---------------------------------------------------------------------------


def _build_cli_worktree_manager(repo: str) -> tuple[Any, Any]:
    from agent_forge.orchestration.worktree import WorktreeError, WorktreeManager

    cfg = load_config()
    try:
        manager = WorktreeManager(
            repo,
            worktrees_root=cfg.queue.worktree_root or None,
            branch_prefix=cfg.queue.worktree_branch_prefix,
        )
    except WorktreeError as exc:
        err_console.print(f"[red]{exc}[/red]")
        sys.exit(1)
    return manager, cfg


@main.group()
def worktrees() -> None:
    """Inspect, clean up, and integrate isolated run worktrees."""


@worktrees.command("list")
@click.option("--repo", default=".", show_default=True, help="Path to Git repository.")
def worktrees_list(repo: str) -> None:
    """List Git worktrees associated with this repository."""
    manager, _cfg = _build_cli_worktree_manager(repo)
    items = asyncio.run(manager.list_worktrees())
    table = Table(title="Git Worktrees")
    table.add_column("Path", style="cyan")
    table.add_column("Branch", style="green")
    table.add_column("HEAD")
    table.add_column("Managed", justify="center")
    table.add_column("Run ID")
    for item in items:
        table.add_row(
            str(item.path),
            item.branch or "(detached)",
            item.head[:10] if item.head else "-",
            "yes" if item.managed else "no",
            item.run_id or "-",
        )
    console.print(table)


@worktrees.command("cleanup")
@click.option("--repo", default=".", show_default=True, help="Path to Git repository.")
@click.option("--keep-branches", is_flag=True, help="Preserve unmerged run branches.")
def worktrees_cleanup(repo: str, keep_branches: bool) -> None:
    """Remove orphan worktrees and stale run branches."""
    manager, _cfg = _build_cli_worktree_manager(repo)
    cleaned = asyncio.run(manager.cleanup_orphans(remove_branches=not keep_branches))
    if not cleaned:
        console.print("[dim]No orphan worktrees found.[/dim]")
        return
    for entry in cleaned:
        console.print(f"[green]Removed:[/green] {entry}")


@worktrees.command("integrate")
@click.argument("target_ref")
@click.option("--repo", default=".", show_default=True, help="Path to Git repository.")
@click.option("--target", default=None, help="Destination branch (defaults to current HEAD).")
@click.option(
    "--strategy",
    type=click.Choice(["merge", "rebase"], case_sensitive=False),
    default=None,
    help="Git integration strategy (merge or rebase).",
)
@click.option("--keep-branch", is_flag=True, help="Keep the run branch after integration.")
def worktrees_integrate(
    target_ref: str,
    repo: str,
    target: str | None,
    strategy: str | None,
    keep_branch: bool,
) -> None:
    """Integrate a completed run branch or run ID into the target branch."""
    manager, cfg = _build_cli_worktree_manager(repo)
    chosen_strategy = (strategy or cfg.queue.merge_strategy).lower()
    branch = (
        target_ref
        if "/" in target_ref or manager._branch_exists_sync(target_ref)
        else f"{manager.branch_prefix}/{target_ref}"
    )
    run_id = target_ref.removeprefix(f"{manager.branch_prefix}/")
    result = asyncio.run(
        manager.integrate_branch(
            branch,
            run_id=run_id,
            target_branch=target,
            strategy=chosen_strategy,
            delete_branch_on_success=not keep_branch,
        )
    )
    if result.status == "merged":
        console.print(
            f"[green]Integrated[/green] {result.branch} -> {result.target_branch} "
            f"({result.merged_revision})"
        )
        return
    if result.status == "no_changes":
        console.print(f"[yellow]No changes[/yellow] on {result.branch} to integrate.")
        return
    if result.status == "conflict":
        err_console.print(
            f"[red]Conflict[/red] integrating {result.branch} into {result.target_branch}: "
            f"{', '.join(result.conflicted_files) or result.detail}"
        )
        sys.exit(1)
    err_console.print(f"[red]Integration failed:[/red] {result.detail}")
    sys.exit(1)


# ---------------------------------------------------------------------------
# mcp
# ---------------------------------------------------------------------------


@main.group()
def mcp() -> None:
    """Inspect external MCP tool servers configured in agent-forge.toml."""


@mcp.command("list")
def mcp_list() -> None:
    """List configured external MCP servers."""
    cfg = load_config()
    if not cfg.mcp.servers:
        console.print("[dim]No MCP servers configured.[/dim]")
        return
    table = Table(title="Configured MCP Servers")
    table.add_column("Name", style="cyan")
    table.add_column("Transport")
    table.add_column("Enabled", justify="center")
    table.add_column("Approval")
    table.add_column("Endpoint / Command")
    for name, srv in sorted(cfg.mcp.servers.items()):
        endpoint = (
            srv.url if srv.transport == "http" else " ".join([srv.command, *srv.args]).strip()
        )
        table.add_row(
            name,
            srv.transport,
            "yes" if (cfg.mcp.enabled and srv.enabled) else "no",
            srv.approval_mode,
            endpoint or "-",
        )
    console.print(table)


async def _inspect_mcp_servers(server_name: str | None) -> dict[str, Any]:
    from agent_forge.config import MCPSettings
    from agent_forge.tools.mcp import MCPClientManager

    cfg = load_config()
    if server_name is not None:
        if server_name not in cfg.mcp.servers:
            msg = f"Unknown MCP server: {server_name}"
            raise KeyError(msg)
        selected = MCPSettings(enabled=True, servers={server_name: cfg.mcp.servers[server_name]})
    else:
        selected = cfg.mcp

    manager = MCPClientManager.from_settings(selected)
    async with manager:
        statuses = manager.statuses()
        server_rows = [
            {
                "name": st.name,
                "transport": st.transport,
                "connected": st.connected,
                "protocol_version": st.protocol_version,
                "tool_count": st.tool_count,
                "circuit_state": st.circuit_state,
                "error": st.error,
                "tools": [
                    {
                        "name": desc.registered_name,
                        "remote_name": desc.remote_name,
                        "read_only_hint": desc.annotations.read_only,
                        "destructive_hint": desc.annotations.destructive,
                    }
                    for desc in manager.clients[st.name].tools
                ],
            }
            for st in statuses
        ]
    return {"mcp_enabled": cfg.mcp.enabled, "servers": server_rows}


@mcp.command("inspect")
@click.argument("server_name", required=False)
@click.option(
    "--output-format",
    "output_format",
    default="text",
    type=click.Choice(["text", "json"], case_sensitive=False),
    show_default=True,
)
def mcp_inspect(server_name: str | None, output_format: str) -> None:
    """Connect to configured MCP servers and report discovered tools and health."""
    try:
        payload = asyncio.run(_inspect_mcp_servers(server_name))
    except KeyError as exc:
        err_console.print(f"[red]{exc}[/red]")
        sys.exit(1)

    if output_format.lower() == "json":
        click.echo(json.dumps(payload, indent=2))
        return

    servers = payload["servers"]
    if not servers:
        console.print("[dim]No enabled MCP servers to inspect.[/dim]")
        return
    for srv in servers:
        state_badge = "[green]connected[/green]" if srv["connected"] else "[red]error[/red]"
        version = f", MCP {srv['protocol_version']}" if srv.get("protocol_version") else ""
        console.print(f"[bold]{srv['name']}[/bold] ({srv['transport']}{version}) — {state_badge}")
        if srv["error"]:
            console.print(f"  [red]error:[/red] {srv['error']}")
        for tool in srv["tools"]:
            console.print(
                f"  - [cyan]{tool['name']}[/cyan] (remote: {tool['remote_name']}, "
                f"read_only={tool['read_only_hint']}, destructive={tool['destructive_hint']})"
            )


@mcp.command("serve")
@click.option(
    "--transport",
    type=click.Choice(["stdio", "http"], case_sensitive=False),
    default="stdio",
    show_default=True,
)
@click.option("--host", default="127.0.0.1", show_default=True, help="HTTP bind address.")
@click.option("--port", default=8765, show_default=True, type=int, help="HTTP port.")
@click.option(
    "--token-env",
    default="AGENT_FORGE_MCP_SERVE_TOKEN",
    show_default=True,
    help="Env var holding the bearer token HTTP clients must send.",
)
@click.option(
    "--allow-repo",
    "allow_repos",
    multiple=True,
    type=click.Path(exists=True, file_okay=False, path_type=Path),
    help="Folder whose repositories callers may use (repeatable; default: current folder).",
)
@click.option("--max-concurrent", default=2, show_default=True, type=click.IntRange(1, 16))
@click.option("--provider", default=None, help="LLM provider for runs (default: config).")
@click.option("--model", default=None, help="Model for runs (default: config).")
def mcp_serve(
    transport: str,
    host: str,
    port: int,
    token_env: str,
    allow_repos: tuple[Path, ...],
    max_concurrent: int,
    provider: str | None,
    model: str | None,
) -> None:
    """Expose verified runs as MCP tools for other agents and IDEs.

    Tools: start_verified_run, get_run_status, get_run_result, cancel_run.
    HTTP binds to loopback and requires a bearer token; stdio inherits the
    caller's trust. Runs use your config's budgets and approval policy, with
    "prompt" treated as "deny" because no one is there to answer.
    """
    import secrets as _secrets

    from agent_forge.config import load_config
    from agent_forge.mcp_server import RunRegistry, bearer_guard, build_server, is_loopback
    from agent_forge.sdk import Agent

    cfg = load_config()
    approval = "deny" if cfg.agent.approval_mode == "prompt" else cfg.agent.approval_mode

    ceiling = cfg.agent.max_cost_usd

    def _agent(options: dict[str, Any]) -> Agent:
        # A caller may lower the spend cap, never raise it above the server's.
        if ceiling is not None and options.get("max_cost_usd", ceiling) > ceiling:
            options["max_cost_usd"] = ceiling
        return Agent(provider=provider, model=model, config=cfg, approval_mode=approval, **options)

    roots = list(allow_repos) or [Path.cwd()]
    registry = RunRegistry(_agent, allowed_roots=roots, max_concurrent=max_concurrent)
    try:
        server = build_server(registry)
    except ImportError as exc:
        err_console.print(f"[red]{exc}[/red]")
        sys.exit(1)

    if transport.lower() == "stdio":
        asyncio.run(server.run_stdio_async())
        return

    token = os.environ.get(token_env, "").strip()
    if not is_loopback(host) and not token:
        err_console.print(f"[red]Binding {host} needs a token you choose: set {token_env}.[/red]")
        sys.exit(1)
    if not token:
        token = _secrets.token_urlsafe(32)
        err_console.print(f"Bearer token for this session (set {token_env} to choose one):")
        err_console.print(token, markup=False)
    import uvicorn

    app = bearer_guard(server.streamable_http_app(host=host), token)
    err_console.print(
        f"Serving MCP on http://{host}:{port}/mcp (roots: {', '.join(map(str, roots))})"
    )
    uvicorn.run(app, host=host, port=port, log_level="warning")


# ---------------------------------------------------------------------------
# acp
# ---------------------------------------------------------------------------


def _build_acp_server_factory(
    cfg: Any,
    *,
    approval_mode: str,
    provider: str | None,
    model: str | None,
    sandbox_backend: str | None,
    max_iterations: int | None,
    sessions_dir: Path | None,
) -> Any:
    from agent_forge.acp import ACPServer
    from agent_forge.agent.session import SessionStore

    store = SessionStore(base_dir=sessions_dir) if sessions_dir is not None else None

    def _factory() -> ACPServer:
        return ACPServer(
            config=cfg,
            approval_mode=approval_mode.lower(),
            provider_override=provider,
            model_override=model,
            sandbox_backend_override=sandbox_backend,
            max_iterations_override=max_iterations,
            session_store=store,
        )

    return _factory


def _serve_acp_ws(
    *,
    server_factory: Any,
    workspace_root: Path,
    host: str,
    port: int,
    auth_token_env: str,
    allowed_origins: tuple[str, ...],
    sandbox_idle_timeout_seconds: float,
) -> None:
    try:
        import uvicorn

        from agent_forge.acp.ws_transport import create_acp_ws_app
    except ImportError as exc:
        err_console.print(
            "[red]Missing optional dependencies for ACP WebSocket transport.[/red]\n"
            f"Install them with: pip install 'agent-forge[service]' ({exc})"
        )
        sys.exit(1)

    origins = allowed_origins or None
    app = create_acp_ws_app(
        workspace_root=workspace_root,
        server_factory=server_factory,
        token_env_var=auth_token_env,
        allowed_origins=origins,
        sandbox_idle_timeout_seconds=sandbox_idle_timeout_seconds,
    )
    err_console.print(
        f"ACP WebSocket & workspace bridge listening on http://{host}:{port} "
        f"(workspace={workspace_root}, token_env={auth_token_env})"
    )
    uvicorn.run(app, host=host, port=port)


_REPO_STUDIO_APP = Path(__file__).resolve().parent.parent / "apps" / "studio"


def _resolve_studio_dist_dir(explicit: Path | None) -> Path | None:
    if explicit is not None:
        resolved = explicit.expanduser().resolve()
        return resolved if (resolved / "index.html").is_file() else None
    repo_dist = _REPO_STUDIO_APP / "dist"
    return repo_dist if (repo_dist / "index.html").is_file() else None


_STUDIO_SOURCE_INPUTS = ("src", "index.html", "package.json", "package-lock.json")


def _studio_ui_is_stale(dist_dir: Path) -> bool:
    """Return True when the Studio source changed after ``dist_dir`` was built.

    Only a repo checkout has the source next to ``dist/``; a packaged UI is
    never reported stale. ``git pull`` gives changed files a new mtime, so a
    pull without ``npm run build`` shows up here.
    """
    app_root = dist_dir.parent
    built_at = (dist_dir / "index.html").stat().st_mtime
    for name in _STUDIO_SOURCE_INPUTS:
        source = app_root / name
        if not source.exists():
            continue
        paths = source.rglob("*") if source.is_dir() else (source,)
        for path in paths:
            if path.is_file() and path.stat().st_mtime > built_at:
                return True
    return False


def _ensure_studio_ui_built(app_root: Path, out: Console) -> None:
    """Rebuild the Studio UI of a repo checkout when it is missing or stale.

    ``git pull`` alone then picks up Studio changes. Runs ``npm ci`` only when
    the lockfile changed since the last install. Without npm, or when the build
    fails, it prints the command to run and Studio serves the old build.
    """
    if not (app_root / "package.json").is_file():
        return  # installed package: no source to build from
    dist = app_root / "dist"
    if (dist / "index.html").is_file() and not _studio_ui_is_stale(dist):
        return
    command = f"cd {app_root} && npm ci && npm run build"
    npm = shutil.which("npm")
    if npm is None:
        out.print(
            "[bold yellow]Studio UI is missing or older than its source[/bold yellow], "
            f"and npm is not installed. Install Node 22, then run:\n  {command}"
        )
        return
    installed = app_root / "node_modules" / ".package-lock.json"
    lockfile = app_root / "package-lock.json"
    steps: list[list[str]] = []
    if not installed.is_file() or (
        lockfile.is_file() and lockfile.stat().st_mtime > installed.stat().st_mtime
    ):
        steps.append([npm, "ci", "--no-audit", "--no-fund"])  # boundary-ok: npm flag
    steps.append([npm, "run", "build"])
    out.print("Studio UI is missing or older than its source; rebuilding it (npm run build)...")
    for step in steps:
        result = subprocess.run(  # noqa: S603 — fixed npm argv, no shell
            step, cwd=app_root, capture_output=True, text=True, check=False
        )
        if result.returncode != 0:
            tail = "\n".join((result.stdout + result.stderr).strip().splitlines()[-15:])
            out.print(
                f"[bold yellow]Rebuilding the Studio UI failed[/bold yellow] "
                f"({' '.join(step[1:])}), so Studio serves the previous build.\n{tail}\n"
                f"Fix the error, then run:\n  {command}"
            )
            return
    out.print("[green]Studio UI rebuilt.[/green]")


def _build_studio_allowed_origins(host: str, port: int, extra: tuple[str, ...]) -> tuple[str, ...]:
    origins = [
        f"http://{host}:{port}",
        "http://127.0.0.1:5173",
        "http://localhost:5173",
    ]
    if host == "127.0.0.1":
        origins.append(f"http://localhost:{port}")
    elif host == "localhost":
        origins.append(f"http://127.0.0.1:{port}")
    for item in extra:
        if item.strip() and item not in origins:
            origins.append(item.strip())
    return tuple(origins)


@main.command("studio")
@click.option(
    "--workspace",
    type=click.Path(file_okay=False, path_type=Path),
    default=None,
    help=(
        "Folder to open at start. Omit it to start with no folder open and pick or "
        "create one in Studio."
    ),
)
@click.option("--host", default="127.0.0.1", show_default=True, help="Bind host address.")
@click.option("--port", type=int, default=8765, show_default=True, help="Bind TCP port.")
@click.option("--provider", default=None, help="Override configured LLM provider.")
@click.option("--model", default=None, help="Override configured LLM model.")
@click.option(
    "--approval-mode",
    default="prompt",
    type=click.Choice(["prompt", "auto", "deny"], case_sensitive=False),
    show_default=True,
    help="Approval policy for gated operations in ACP sessions.",
)
@click.option(
    "--sessions-dir",
    type=click.Path(file_okay=False, path_type=Path),
    default=None,
    help="Directory for durable ACP session storage.",
)
@click.option(
    "--auth-token-env",
    default="AGENT_FORGE_ACP_TOKEN",
    show_default=True,
    help="Environment variable holding the bearer token.",
)
@click.option(
    "--studio-dist",
    type=click.Path(file_okay=False, path_type=Path),
    default=None,
    help="Optional built Studio dist/ directory (defaults to apps/studio/dist if present).",
)
@click.option(
    "--rebuild-ui/--no-rebuild-ui",
    default=True,
    show_default=True,
    help="Rebuild apps/studio/dist with npm when it is missing or older than its source.",
)
@click.option(
    "--open/--no-open",
    "open_browser",
    default=True,
    show_default=True,
    help="Open Studio in the default local browser.",
)
@click.option(
    "--allowed-origin",
    "allowed_origins",
    multiple=True,
    help="Additional allowed browser Origin header(s).",
)
def studio_launch(
    workspace: Path | None,
    host: str,
    port: int,
    provider: str | None,
    model: str | None,
    approval_mode: str,
    sessions_dir: Path | None,
    auth_token_env: str,
    studio_dist: Path | None,
    rebuild_ui: bool,
    open_browser: bool,
    allowed_origins: tuple[str, ...],
) -> None:
    """Launch Agent Forge Studio and its authenticated ACP/workspace bridge locally.

    Without --workspace, Studio starts with no folder open. After you connect, it
    shows a folder picker that starts in the current directory and can create a
    new folder.
    """
    import secrets
    import webbrowser

    resolved_workspace: Path | None = None
    if workspace is not None:
        resolved_workspace = workspace.expanduser().resolve()
        if not resolved_workspace.is_dir():
            err_console.print(
                f"[red]Workspace folder not found: {resolved_workspace}[/red]\n"
                "Create it first, or run `agent-forge studio` without --workspace "
                "and open or create a folder from Studio."
            )
            sys.exit(2)

    try:
        import uvicorn

        from agent_forge.acp.ws_transport import create_acp_ws_app
    except ImportError as exc:
        err_console.print(
            "[red]Agent Forge Studio bridge requires optional dependencies.[/red]\n"
            f"Install them with: pip install 'agent-forge[service]' ({exc})"
        )
        sys.exit(1)

    cfg = load_config(
        cli_overrides=_build_cli_overrides(
            model=model,
            provider=provider,
            max_iterations=None,
            sandbox_backend=None,
        )
    )
    server_factory = _build_acp_server_factory(
        cfg,
        approval_mode=approval_mode,
        provider=provider,
        model=model,
        sandbox_backend=None,
        max_iterations=None,
        sessions_dir=sessions_dir,
    )
    env_token = os.environ.get(auth_token_env, "").strip()
    bearer_token = env_token or secrets.token_urlsafe(32)
    if studio_dist is None and rebuild_ui:
        _ensure_studio_ui_built(_REPO_STUDIO_APP, console)
    resolved_dist = _resolve_studio_dist_dir(studio_dist)
    origins = _build_studio_allowed_origins(host, port, allowed_origins)
    app = create_acp_ws_app(
        workspace_root=resolved_workspace,
        server_factory=server_factory,
        bearer_token=bearer_token,
        token_env_var=auth_token_env,
        allowed_origins=origins,
        studio_dist_dir=resolved_dist,
        browse_start=Path.cwd(),
        sandbox_idle_timeout_seconds=cfg.sandbox.session_idle_timeout_seconds,
        config_loader=lambda: cfg,
    )
    url = f"http://{host}:{port}"
    # The token rides in the URL fragment, which browsers never send to a server.
    # Studio reads it once, connects, and removes it from the address bar.
    connect_url = f"{url}/#token={bearer_token}"
    ui_note = f"static_ui={resolved_dist}" if resolved_dist else "static_ui=none (API/dev proxy)"
    console.print(
        f"[bold green]Agent Forge Studio[/bold green] -> {url} "
        f"(workspace={resolved_workspace or 'none, pick one in Studio'}, {ui_note}, "
        f"token_env={auth_token_env})"
    )
    if not env_token:
        # A token generated for this launch only; showing it is how the user connects.
        console.print(f"Connect link (valid until Studio stops): {connect_url}")
    redirect_file: Path | None = None
    if open_browser:
        redirect_file = _write_studio_redirect_file(connect_url)
        webbrowser.open(redirect_file.as_uri())
    try:
        uvicorn.run(app, host=host, port=port)
    finally:
        if redirect_file is not None:
            redirect_file.unlink(missing_ok=True)


def _write_studio_redirect_file(connect_url: str) -> Path:
    """Write a private local page that forwards the browser to ``connect_url``.

    Opening this file instead of the URL keeps the token out of the browser
    launcher's command line, where other local users could read it.
    """
    import html
    import tempfile

    fd, raw_path = tempfile.mkstemp(prefix="agent-forge-studio-", suffix=".html")
    path = Path(raw_path)
    os.chmod(path, 0o600)
    target = json.dumps(connect_url)
    page = (
        "<!doctype html><meta charset='utf-8'><title>Opening Agent Forge Studio</title>"
        f"<script>location.replace({target});</script>"
        f"<p><a href='{html.escape(connect_url, quote=True)}'>Open Agent Forge Studio</a></p>"
    )
    with os.fdopen(fd, "w", encoding="utf-8") as handle:
        handle.write(page)
    return path


@main.command("acp")
@click.option("--provider", default=None, help="Override configured LLM provider.")
@click.option("--model", default=None, help="Override configured LLM model.")
@click.option("--base-url", default=None, help="Base URL for OpenAI-compatible endpoints.")
@click.option("--model-profile", default=None, help="Named model profile from config.")
@click.option(
    "--approval-mode",
    default="prompt",
    type=click.Choice(["prompt", "auto", "deny"], case_sensitive=False),
    show_default=True,
    help="Approval policy for gated operations in ACP sessions.",
)
@click.option("--max-iterations", type=int, default=None, help="Override max iterations.")
@click.option("--sandbox-backend", default=None, help="Override sandbox runtime backend.")
@click.option(
    "--sessions-dir",
    type=click.Path(file_okay=False, path_type=Path),
    default=None,
    help="Directory for durable ACP session storage.",
)
@click.option(
    "--transport",
    default="stdio",
    type=click.Choice(["stdio", "ws"], case_sensitive=False),
    show_default=True,
    help="ACP transport protocol (stdio for editors, ws for browser/Studio).",
)
@click.option(
    "--host",
    default="127.0.0.1",
    show_default=True,
    help="Bind address when --transport ws is selected.",
)
@click.option(
    "--port",
    type=int,
    default=8765,
    show_default=True,
    help="TCP port when --transport ws is selected.",
)
@click.option(
    "--workspace",
    type=click.Path(exists=True, file_okay=False, path_type=Path),
    default=None,
    help="Workspace root directory exposed over the --transport ws companion API.",
)
@click.option(
    "--auth-token-env",
    default="AGENT_FORGE_ACP_TOKEN",
    show_default=True,
    help="Environment variable holding the bearer token for --transport ws.",
)
@click.option(
    "--allowed-origin",
    "allowed_origins",
    multiple=True,
    help="Allowed browser Origin header(s) for --transport ws CORS and WebSocket upgrades.",
)
def acp_serve(
    provider: str | None,
    model: str | None,
    base_url: str | None,
    model_profile: str | None,
    approval_mode: str,
    max_iterations: int | None,
    sandbox_backend: str | None,
    sessions_dir: Path | None,
    transport: str,
    host: str,
    port: int,
    workspace: Path | None,
    auth_token_env: str,
    allowed_origins: tuple[str, ...],
) -> None:
    """Run Agent Forge as an Agent Client Protocol (ACP) server for editors and Studio."""
    cfg = load_config(
        cli_overrides=_build_cli_overrides(
            model=model,
            provider=provider,
            max_iterations=max_iterations,
            sandbox_backend=sandbox_backend,
        )
    )
    _apply_model_profile(cfg, model_profile)
    active_provider = cfg.agent.default_provider
    if base_url is not None and active_provider in cfg.providers:
        cfg.providers[active_provider].base_url = base_url.strip()

    server_factory = _build_acp_server_factory(
        cfg,
        approval_mode=approval_mode,
        provider=provider,
        model=model,
        sandbox_backend=sandbox_backend,
        max_iterations=max_iterations,
        sessions_dir=sessions_dir,
    )
    if transport.lower() == "ws":
        _serve_acp_ws(
            server_factory=server_factory,
            workspace_root=(workspace or Path.cwd()).resolve(),
            host=host,
            port=port,
            auth_token_env=auth_token_env,
            allowed_origins=allowed_origins,
            sandbox_idle_timeout_seconds=cfg.sandbox.session_idle_timeout_seconds,
        )
        return
    asyncio.run(server_factory().serve_stdio())


# ---------------------------------------------------------------------------
# auth
# ---------------------------------------------------------------------------


@main.group()
def auth() -> None:
    """Manage host-side credentials for external services (GitHub, registries, MCP)."""


@auth.command("status")
@click.option(
    "--output-format",
    "output_format",
    default="text",
    type=click.Choice(["text", "json"], case_sensitive=False),
    show_default=True,
)
def auth_status(output_format: str) -> None:
    """Display non-secret credential status across known and stored services."""
    from agent_forge.auth import KNOWN_SERVICES, CredentialStore, get_service_status

    store = CredentialStore()
    services = sorted({*KNOWN_SERVICES, *(r.service for r in store.list_records())})
    rows = [asdict(get_service_status(name, store=store)) for name in services]
    if output_format.lower() == "json":
        click.echo(json.dumps({"credentials_path": str(store.path), "services": rows}, indent=2))
        return

    table = Table(title="Service Credentials")
    table.add_column("Service", style="cyan")
    table.add_column("Configured", justify="center")
    table.add_column("Source")
    table.add_column("Token Preview")
    for row in rows:
        table.add_row(
            str(row["service"]),
            "yes" if row["configured"] else "no",
            str(row["source"]),
            str(row["token_preview"]) or "-",
        )
    console.print(table)


@auth.command("login")
@click.argument("service")
@click.option("--token", default=None, help="Secret token value (prefer --token-stdin or prompt).")
@click.option("--token-stdin", is_flag=True, help="Read token from standard input.")
@click.option("--username", default="", help="Optional account username.")
@click.option("--host", default="", help="Optional service host (e.g. github.com).")
def auth_login(
    service: str,
    token: str | None,
    token_stdin: bool,
    username: str,
    host: str,
) -> None:
    """Store a credential token for SERVICE with owner-only (0600) permissions."""
    from agent_forge.auth import CredentialStore, mask_token

    raw_token = sys.stdin.read().strip() if token_stdin else token
    if raw_token is None:
        raw_token = click.prompt(f"Token for '{service}'", hide_input=True)
    try:
        record = CredentialStore().set(service, raw_token, username=username, host=host)
    except ValueError as exc:
        err_console.print(f"[red]{exc}[/red]")
        sys.exit(1)
    console.print(
        f"[green]Stored credentials for {record.service}[/green] ({mask_token(record.token)})"
    )


@auth.command("logout")
@click.argument("service")
def auth_logout(service: str) -> None:
    """Remove stored credentials for SERVICE."""
    from agent_forge.auth import CredentialStore

    try:
        removed = CredentialStore().delete(service)
    except ValueError as exc:
        err_console.print(f"[red]{exc}[/red]")
        sys.exit(1)
    if removed:
        console.print(f"[green]Removed stored credentials for {service}.[/green]")
    else:
        console.print(f"[dim]No stored credentials found for {service}.[/dim]")


@auth.command("mcp")
@click.argument("server")
@click.option("--scope", "scopes", multiple=True, help="Extra OAuth scope to request (repeatable).")
@click.option(
    "--no-browser", is_flag=True, help="Print the authorization URL instead of opening it."
)
@click.option("--logout", is_flag=True, help="Forget the stored token for SERVER.")
def auth_mcp(server: str, scopes: tuple[str, ...], no_browser: bool, logout: bool) -> None:
    """Authorize an HTTP MCP SERVER from your config with OAuth 2.1.

    Opens your browser at the server's authorization page and stores the token
    on this machine (``~/.agent-forge/mcp-oauth.json``, mode 0600). Runs use it
    on the host; it never enters the sandbox.
    """
    from agent_forge import mcp_oauth
    from agent_forge.config import load_config

    cfg = load_config()
    settings = cfg.mcp.servers.get(server)
    if settings is None or settings.transport != "http":
        err_console.print(f"[red]No HTTP MCP server named '{server}' in [mcp.servers].[/red]")
        sys.exit(1)
    if logout:
        removed = mcp_oauth.logout(settings)
        console.print("[green]Token removed.[/green]" if removed else "[dim]No stored token.[/dim]")
        return
    if not settings.oauth:
        console.print(f"[yellow]Set oauth = true under [mcp.servers.{server}] to use it.[/yellow]")

    def _show(url: str) -> None:
        console.print("Authorize agent-forge in your browser. If it did not open, visit:")
        console.print(url, soft_wrap=True, markup=False)

    try:
        record = asyncio.run(
            mcp_oauth.login(
                settings,
                extra_scopes=list(scopes),
                client_metadata_url=cfg.mcp.oauth_client_metadata_url,
                open_browser=(lambda _url: None) if no_browser else None,
                show_url=_show,
            )
        )
    except mcp_oauth.OAuthError as exc:
        err_console.print(f"[red]Authorization failed:[/red] {exc}")
        sys.exit(1)
    console.print(
        f"[green]Authorized {server}[/green] at {record['issuer']} "
        f"(scopes: {record['scope'] or 'none'})"
    )


@auth.command("import-gh")
def auth_import_gh() -> None:
    """Import an authenticated token from the GitHub CLI (``gh auth token``)."""
    from agent_forge.auth import import_github_cli_token, mask_token

    try:
        record = import_github_cli_token()
    except RuntimeError as exc:
        err_console.print(f"[red]{exc}[/red]")
        sys.exit(1)
    console.print(f"[green]Imported GitHub token[/green] ({mask_token(record.token)})")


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
) -> Any:
    from agent_forge.agent.chat import ChatSessionRuntime

    return ChatSessionRuntime(
        cfg,
        dev_session,
        store,
        approval_mode=cfg.agent.approval_mode,
        approval_gate=approval_gate,
        idle_timeout_seconds=idle_timeout,
    )


@main.command("chat")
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
    "--sandbox-backend",
    default=None,
    type=click.Choice(["docker", "bwrap", "seatbelt", "native", "auto"], case_sensitive=False),
    help="Sandbox backend override.",
)
@click.option("--sandbox-image", default=None, help="Docker image override for the sandbox.")
@click.option("--toolchain", default=None, help="Toolchain preset override.")
@click.option("--max-iterations", default=None, type=int, help="Maximum iterations per turn.")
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
    provider: str | None,
    model: str | None,
    base_url: str | None,
    model_profile: str | None,
    approval_mode: str | None,
    sandbox_backend: str | None,
    sandbox_image: str | None,
    toolchain: str | None,
    max_iterations: int | None,
    idle_timeout: float,
    stream: bool,
    history_file: Path | None,
    subagents: bool | None,
    execution_mode: str | None,
    diagnostics: bool | None,
) -> None:
    """Start or resume an interactive multi-turn terminal session with a warm sandbox."""
    from agent_forge.agent.chat import run_chat_repl
    from agent_forge.agent.session import SessionStore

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
    )

    def _write_stream_chunk(chunk: str) -> None:
        sys.stdout.write(chunk)
        sys.stdout.flush()

    def _emit_status_line(line: str) -> None:
        console.print(f"[dim]{line}[/dim]")

    asyncio.run(
        run_chat_repl(
            runtime,
            output_fn=click.echo,
            stream_fn=_write_stream_chunk if stream else None,
            status_fn=_emit_status_line,
            history_path=history_file,
            stream_tokens=stream,
        )
    )


@main.group("session")
def session_group() -> None:
    """Inspect, compact, and manage durable multi-turn development sessions."""


def _serialize_session_summary(item: Any) -> dict[str, Any]:
    return {
        "id": item.id,
        "repo_path": item.repo_path,
        "title": item.title,
        "provider": item.provider,
        "model": item.model,
        "turns": item.turn_count,
        "messages": item.message_count,
        "total_tokens": item.total_tokens.total_tokens,
        "created_at": item.created_at.isoformat(),
        "updated_at": item.updated_at.isoformat(),
    }


@session_group.command("list")
@click.option(
    "--repo",
    default=None,
    type=click.Path(exists=True, file_okay=False),
    help="Filter sessions by repository path.",
)
@click.option("--limit", default=None, type=int, help="Maximum number of sessions to show.")
@click.option(
    "--sessions-dir",
    type=click.Path(file_okay=False, path_type=Path),
    default=None,
    help="Directory holding stored sessions.",
)
@click.option(
    "--output-format",
    default="text",
    type=click.Choice(["text", "json"], case_sensitive=False),
    help="Output format.",
)
@click.option(
    "--all",
    "show_all",
    is_flag=True,
    default=False,
    help="Include sessions that never ran a turn (for example idle IDE sessions).",
)
def session_list(
    repo: str | None,
    limit: int | None,
    sessions_dir: Path | None,
    output_format: str,
    show_all: bool,
) -> None:
    """List saved interactive and ACP development sessions."""
    from agent_forge.agent.session import SessionStore

    store = SessionStore(base_dir=sessions_dir)
    summaries = store.list_sessions(repo_path=repo)
    hidden = 0
    # JSON output stays complete for scripts; the table hides idle sessions.
    if not show_all and output_format.lower() != "json":
        kept = [s for s in summaries if s.turn_count > 0]
        hidden = len(summaries) - len(kept)
        summaries = kept
    if limit is not None:
        summaries = summaries[:limit]
    if output_format.lower() == "json":
        click.echo(json.dumps([_serialize_session_summary(s) for s in summaries], indent=2))
        return

    if not summaries:
        console.print("[dim]No stored sessions found.[/dim]")
        if hidden:
            console.print(f"[dim]{hidden} empty session(s) hidden; pass --all to show.[/dim]")
        return

    table = Table(title="Development Sessions")
    table.add_column("ID", style="bold")
    table.add_column("Title")
    table.add_column("Model")
    table.add_column("Turns", justify="right")
    table.add_column("Tokens", justify="right")
    table.add_column("Updated")
    for s in summaries:
        table.add_row(
            s.id,
            (s.title[:36] + "...") if len(s.title) > 39 else (s.title or "(empty)"),
            f"{s.provider}/{s.model}",
            str(s.turn_count),
            f"{s.total_tokens.total_tokens:,}",
            s.updated_at.strftime("%Y-%m-%d %H:%M"),
        )
    console.print(table)
    if hidden:
        console.print(f"[dim]{hidden} empty session(s) hidden; pass --all to show.[/dim]")


@session_group.command("show")
@click.argument("session_id")
@click.option(
    "--sessions-dir",
    type=click.Path(file_okay=False, path_type=Path),
    default=None,
    help="Directory holding stored sessions.",
)
@click.option(
    "--output-format",
    default="text",
    type=click.Choice(["text", "json"], case_sensitive=False),
    help="Output format.",
)
def session_show(session_id: str, sessions_dir: Path | None, output_format: str) -> None:
    """Show metadata, turns, and context budget stats for a stored session."""
    from agent_forge.agent.session import SessionStore

    store = SessionStore(base_dir=sessions_dir)
    try:
        dev_session = store.load(session_id)
    except (FileNotFoundError, ValueError) as exc:
        err_console.print(f"[red]{exc}[/red]")
        sys.exit(1)

    engine = dev_session.build_context_engine()
    stats = engine.stats_dict()
    if output_format.lower() == "json":
        payload = {
            **_serialize_session_summary(dev_session.to_summary()),
            "turns_detail": [t.to_dict() for t in dev_session.turns],
            "context_stats": stats,
        }
        click.echo(json.dumps(payload, indent=2))
        return

    table = Table(show_header=False, padding=(0, 2))
    table.add_column("Key", style="bold")
    table.add_column("Value")
    table.add_row("Session ID", dev_session.id)
    table.add_row("Repo", dev_session.repo_path)
    table.add_row("Model", f"{dev_session.provider}/{dev_session.model}")
    table.add_row("Turns", str(len(dev_session.turns)))
    table.add_row("Messages", str(len(dev_session.messages)))
    table.add_row("Compactions", str(stats["compactions"]))
    table.add_row("Working Set Files", str(len(stats["working_set_files"])))
    table.add_row("Total Tokens", f"{dev_session.total_tokens.total_tokens:,}")
    console.print(Panel(table, title=f"Session {dev_session.id}"))


@session_group.command("compact")
@click.argument("session_id")
@click.option(
    "--keep-recent",
    default=None,
    type=int,
    help="Recent turns to keep uncompacted (default: context policy keep_recent_turns).",
)
@click.option(
    "--sessions-dir",
    type=click.Path(file_okay=False, path_type=Path),
    default=None,
    help="Directory holding stored sessions.",
)
@click.option(
    "--output-format",
    default="text",
    type=click.Choice(["text", "json"], case_sensitive=False),
    help="Output format.",
)
def session_compact(
    session_id: str,
    keep_recent: int | None,
    sessions_dir: Path | None,
    output_format: str,
) -> None:
    """Compact an existing stored session offline and persist the snapshot."""
    from agent_forge.agent.chat import ChatSessionRuntime
    from agent_forge.agent.session import SessionStore

    store = SessionStore(base_dir=sessions_dir)
    try:
        dev_session = store.load(session_id)
    except (FileNotFoundError, ValueError) as exc:
        err_console.print(f"[red]{exc}[/red]")
        sys.exit(1)

    cfg = load_config()
    runtime = ChatSessionRuntime(cfg, dev_session, store, approval_mode=dev_session.approval_mode)
    assembly = runtime.compact(keep_recent_turns=keep_recent)
    payload = {
        "session_id": dev_session.id,
        "compaction_epoch": assembly.compaction_epoch,
        "raw_prompt_tokens": assembly.raw_prompt_tokens,
        "assembled_prompt_tokens": assembly.assembled_prompt_tokens,
        "tokens_saved": assembly.tokens_saved,
    }
    if output_format.lower() == "json":
        click.echo(json.dumps(payload, indent=2))
        return
    console.print(
        f"[green]Compacted {dev_session.id}[/green] (epoch {assembly.compaction_epoch}): "
        f"{assembly.raw_prompt_tokens:,} -> {assembly.assembled_prompt_tokens:,} tokens "
        f"(saved {assembly.tokens_saved:,})."
    )


@session_group.command("delete")
@click.argument("session_id")
@click.option(
    "--sessions-dir",
    type=click.Path(file_okay=False, path_type=Path),
    default=None,
    help="Directory holding stored sessions.",
)
@click.option(
    "--output-format",
    default="text",
    type=click.Choice(["text", "json"], case_sensitive=False),
    help="Output format.",
)
def session_delete(session_id: str, sessions_dir: Path | None, output_format: str) -> None:
    """Delete a stored development session from disk."""
    from agent_forge.agent.session import SessionStore

    store = SessionStore(base_dir=sessions_dir)
    try:
        deleted = store.delete(session_id)
    except ValueError as exc:
        err_console.print(f"[red]{exc}[/red]")
        sys.exit(1)

    if output_format.lower() == "json":
        click.echo(json.dumps({"session_id": session_id, "deleted": deleted}, indent=2))
    elif deleted:
        console.print(f"[green]Deleted session {session_id}[/green]")
    else:
        err_console.print(f"[red]Session not found:[/red] {session_id}")
    if not deleted:
        sys.exit(1)


@main.group("memory")
def memory_group() -> None:
    """Inspect and manage persistent repository memory (.agent-forge/memory.md)."""


@memory_group.command("list")
@click.option(
    "--repo",
    default=".",
    type=click.Path(exists=True, file_okay=False),
    help="Repository directory.",
)
@click.option("--category", default=None, help="Filter entries by category.")
@click.option("--query", default="", help="Substring search query.")
@click.option(
    "--output-format",
    default="text",
    type=click.Choice(["text", "json"], case_sensitive=False),
    help="Output format.",
)
def memory_list(
    repo: str,
    category: str | None,
    query: str,
    output_format: str,
) -> None:
    """List persisted learnings stored in repository memory."""
    from agent_forge.agent.memory import RepoMemoryStore

    store = RepoMemoryStore(repo)
    entries = store.search(query) if query.strip() else store.load_entries()
    if category:
        target_cat = category.strip().lower()
        entries = [entry for entry in entries if entry.category == target_cat]
    if output_format.lower() == "json":
        click.echo(
            json.dumps(
                [
                    {
                        "id": entry.id,
                        "category": entry.category,
                        "text": entry.text,
                        "created_at": entry.created_at,
                    }
                    for entry in entries
                ],
                indent=2,
            )
        )
        return
    if not entries:
        console.print(f"[dim]No memory entries found in {store.relative_path}.[/dim]")
        return
    for entry in entries:
        console.print(
            f"[{entry.id}] ({entry.created_at or 'undated'}) [{entry.category}] {entry.text}"
        )


@memory_group.command("add")
@click.argument("text")
@click.option(
    "--repo",
    default=".",
    type=click.Path(exists=True, file_okay=False),
    help="Repository directory.",
)
@click.option("--category", default="general", help="Memory category label.")
@click.option(
    "--output-format",
    default="text",
    type=click.Choice(["text", "json"], case_sensitive=False),
    help="Output format.",
)
def memory_add(text: str, repo: str, category: str, output_format: str) -> None:
    """Persist a concise repository learning into .agent-forge/memory.md."""
    from agent_forge.agent.memory import RepoMemoryStore

    store = RepoMemoryStore(repo)
    try:
        entry, added = store.add(text, category=category)
    except ValueError as exc:
        err_console.print(f"[red]{exc}[/red]")
        sys.exit(1)
    if output_format.lower() == "json":
        click.echo(
            json.dumps(
                {
                    "id": entry.id,
                    "category": entry.category,
                    "text": entry.text,
                    "created_at": entry.created_at,
                    "added": added,
                },
                indent=2,
            )
        )
        return
    status_word = "Saved" if added else "Already present"
    console.print(f"[green]{status_word}[/green] [{entry.id}] [{entry.category}] {entry.text}")


@memory_group.command("remove")
@click.argument("entry_id")
@click.option(
    "--repo",
    default=".",
    type=click.Path(exists=True, file_okay=False),
    help="Repository directory.",
)
def memory_remove(entry_id: str, repo: str) -> None:
    """Remove a persisted memory entry by exact ID or unique prefix."""
    from agent_forge.agent.memory import RepoMemoryStore

    store = RepoMemoryStore(repo)
    if store.remove(entry_id):
        console.print(f"[green]Removed memory entry {entry_id}[/green]")
        return
    err_console.print(f"[red]Memory entry not found:[/red] {entry_id}")
    sys.exit(1)


@memory_group.command("clear")
@click.option(
    "--repo",
    default=".",
    type=click.Path(exists=True, file_okay=False),
    help="Repository directory.",
)
def memory_clear(repo: str) -> None:
    """Clear all entries from repository memory."""
    from agent_forge.agent.memory import RepoMemoryStore

    count = RepoMemoryStore(repo).clear()
    console.print(f"[green]Cleared {count} memory entries[/green]")


# ---------------------------------------------------------------------------
# super
# ---------------------------------------------------------------------------


def _build_super_dispatcher(
    repo: str,
    ledger: Any,
    cfg: ForgeConfig,
    *,
    max_workers: int | None = None,
    verify_command: str | None = None,
    auto_integrate: bool | None = None,
    merge_strategy: Literal["merge", "rebase"] | None = None,
    target_branch: str | None = None,
    provider_override: str | None = None,
    build_worker: bool = True,
) -> Any:
    from agent_forge.orchestration.super_agent_runtime import build_super_dispatcher

    return build_super_dispatcher(
        repo,
        ledger,
        cfg,
        approval_gate=_build_approval_gate(cfg.super_agent.approval_mode),
        max_workers=max_workers,
        verify_command=verify_command,
        auto_integrate=auto_integrate,
        merge_strategy=merge_strategy,
        target_branch=target_branch,
        provider_override=provider_override,
        build_worker=build_worker,
    )


def _super_tickets_need_attention(tickets: list[dict[str, Any]]) -> bool:
    """Return True when any ticket failed or waits on a human decision."""
    return any(item.get("state") in {"failed", "blocked_on_human"} for item in tickets)


def _render_super_tickets_table(tickets: list[dict[str, Any]], title: str) -> None:
    if not tickets:
        console.print("[dim]No Super-Agent tickets recorded.[/dim]")
        return
    table = Table(title=title)
    table.add_column("Ticket", style="cyan")
    table.add_column("State", style="green")
    table.add_column("Kind")
    table.add_column("Risk")
    table.add_column("Title")
    table.add_column("Scope")
    for item in tickets:
        table.add_row(
            str(item.get("ticket_id", "")),
            str(item.get("state", "")),
            str(item.get("kind", "")),
            str(item.get("risk_level", "")),
            str(item.get("title", "")),
            ", ".join(item.get("scope_globs") or []) or "*",
        )
    console.print(table)
    # Show why a ticket stopped, so users need not dig through the ledger JSON.
    for item in tickets:
        reason = str(item.get("blocked_reason") or "").strip()
        if reason and item.get("state") in {"failed", "blocked_on_human"}:
            console.print(
                f"[yellow]{item.get('ticket_id', '')}[/yellow] {item.get('state')}: {reason}",
                soft_wrap=True,
            )


@main.group("super")
def super_group() -> None:
    """Orchestrate multi-ticket project inputs via the Super-Agent engine."""


@super_group.command("run")
@click.argument("prompt")
@click.option("--repo", default=".", type=click.Path(exists=True, file_okay=False))
@click.option("--ledger-dir", type=click.Path(file_okay=False, path_type=Path), default=None)
@click.option(
    "--admission-mode",
    type=click.Choice(["guarded", "strict", "auto"], case_sensitive=False),
    default=None,
)
@click.option("--max-workers", type=int, default=None)
@click.option("--verify-command", default=None)
@click.option("--auto-integrate/--no-auto-integrate", default=None)
@click.option("--plan-only", is_flag=True, help="Route and admit tickets without running workers.")
@click.option("--idempotency-key", default=None)
@click.option("--provider", default=None)
@click.option("--model", default=None)
@click.option(
    "--output-format",
    default="text",
    type=click.Choice(["text", "json"], case_sensitive=False),
)
def super_run(
    prompt: str,
    repo: str,
    ledger_dir: Path | None,
    admission_mode: str | None,
    max_workers: int | None,
    verify_command: str | None,
    auto_integrate: bool | None,
    plan_only: bool,
    idempotency_key: str | None,
    provider: str | None,
    model: str | None,
    output_format: str,
) -> None:
    """Normalize, repartition, and optionally execute a project prompt via Super-Agent."""
    from agent_forge.orchestration.event_stream import JournalEventSink
    from agent_forge.orchestration.events import EventBus
    from agent_forge.orchestration.super_agent_store import (
        build_super_router,
        load_super_ledger,
        serialize_super_state,
    )

    overrides = _build_cli_overrides(model=model, provider=provider, max_iterations=None)
    cfg = load_config(cli_overrides=overrides or None)
    ledger, resolved_dir = load_super_ledger(repo, ledger_dir=ledger_dir, config=cfg)
    bus = EventBus()
    normalized_mode: Literal["guarded", "strict", "auto"] | None = (
        admission_mode.lower()  # type: ignore[assignment]
        if admission_mode
        else None
    )
    router = build_super_router(
        repo, ledger, config=cfg, admission_mode=normalized_mode, event_bus=bus
    )

    async def _run() -> dict[str, Any]:
        sink = JournalEventSink()
        await sink.attach(bus)
        try:
            route = await router.route_input(prompt, source="cli", idempotency_key=idempotency_key)
            if not plan_only and route.admitted_ids:
                dispatcher, _disp_bus = _build_super_dispatcher(
                    repo,
                    ledger,
                    cfg,
                    max_workers=max_workers,
                    verify_command=verify_command,
                    auto_integrate=auto_integrate,
                    provider_override=provider,
                    build_worker=True,
                )
                await dispatcher.run_until_idle(parent_input_id=route.project_input.input_id)
        finally:
            await sink.detach(bus)
        state = serialize_super_state(ledger, resolved_dir)
        state["input_id"] = route.project_input.input_id
        state["admitted_ids"] = list(route.admitted_ids)
        state["blocked_ids"] = list(route.blocked_ids)
        return state

    try:
        payload = asyncio.run(_run())
    except (RuntimeError, ValueError) as exc:
        err_console.print(f"[red]{exc}[/red]")
        sys.exit(1)

    if output_format.lower() == "json":
        click.echo(json.dumps(payload, indent=2))
        return
    console.print(
        f"[bold]Super-Agent Input:[/bold] {payload['input_id']} "
        f"(admitted={len(payload['admitted_ids'])}, blocked={len(payload['blocked_ids'])})"
    )
    _render_super_tickets_table(payload["tickets"], "Super-Agent Tickets")
    if _super_tickets_need_attention(payload["tickets"]):
        err_console.print(
            "Some tickets failed or need you. See `agent-forge super inbox` to resolve them."
        )
        sys.exit(1)


@super_group.command("status")
@click.option("--repo", default=".", type=click.Path(exists=True, file_okay=False))
@click.option("--ledger-dir", type=click.Path(file_okay=False, path_type=Path), default=None)
@click.option("--state", "state_filter", default=None)
@click.option(
    "--output-format",
    default="text",
    type=click.Choice(["text", "json"], case_sensitive=False),
)
def super_status(
    repo: str,
    ledger_dir: Path | None,
    state_filter: str | None,
    output_format: str,
) -> None:
    """Show persisted Super-Agent ticket DAG state and counters."""
    from agent_forge.orchestration.super_agent_store import load_super_ledger, serialize_super_state

    cfg = load_config()
    ledger, resolved_dir = load_super_ledger(repo, ledger_dir=ledger_dir, config=cfg)
    payload = serialize_super_state(ledger, resolved_dir)
    if state_filter:
        wanted = state_filter.strip().lower()
        payload["tickets"] = [t for t in payload["tickets"] if t["state"] == wanted]
    if output_format.lower() == "json":
        click.echo(json.dumps(payload, indent=2))
        return
    _render_super_tickets_table(payload["tickets"], "Super-Agent Status")


@super_group.command("inbox")
@click.option("--repo", default=".", type=click.Path(exists=True, file_okay=False))
@click.option("--ledger-dir", type=click.Path(file_okay=False, path_type=Path), default=None)
@click.option("--all", "include_resolved", is_flag=True, help="Include resolved Inbox items.")
@click.option(
    "--output-format",
    default="text",
    type=click.Choice(["text", "json"], case_sensitive=False),
)
def super_inbox(
    repo: str,
    ledger_dir: Path | None,
    include_resolved: bool,
    output_format: str,
) -> None:
    """List pending Super-Agent Attention Inbox items."""
    from agent_forge.orchestration.super_agent_store import load_super_ledger

    cfg = load_config()
    ledger, _resolved_dir = load_super_ledger(repo, ledger_dir=ledger_dir, config=cfg)
    items = [
        item.model_dump(mode="json")
        for item in ledger.list_inbox(unresolved_only=not include_resolved)
    ]
    if output_format.lower() == "json":
        click.echo(json.dumps({"items": items}, indent=2))
        return
    if not items:
        console.print("[dim]Attention Inbox is empty.[/dim]")
        return
    table = Table(title="Super-Agent Attention Inbox")
    table.add_column("Item ID", style="cyan")
    table.add_column("Kind")
    table.add_column("Resolved")
    table.add_column("Tickets")
    table.add_column("Summary")
    for item in items:
        table.add_row(
            item["item_id"],
            item["kind"],
            "yes" if item["resolved"] else "no",
            ", ".join(item["ticket_ids"]),
            item["summary"],
        )
    console.print(table)


@super_group.command("approve")
@click.argument("item_id")
@click.option("--repo", default=".", type=click.Path(exists=True, file_okay=False))
@click.option("--ledger-dir", type=click.Path(file_okay=False, path_type=Path), default=None)
@click.option(
    "--decision",
    default="approve",
    type=click.Choice(["approve", "reject"], case_sensitive=False),
)
@click.option("--note", default="")
@click.option(
    "--output-format",
    default="text",
    type=click.Choice(["text", "json"], case_sensitive=False),
)
def super_approve(
    item_id: str,
    repo: str,
    ledger_dir: Path | None,
    decision: str,
    note: str,
    output_format: str,
) -> None:
    """Resolve a Super-Agent Attention Inbox escalation item."""
    from agent_forge.orchestration.super_agent import AttentionBudget
    from agent_forge.orchestration.super_agent_store import load_super_ledger, serialize_super_state

    cfg = load_config()
    ledger, resolved_dir = load_super_ledger(repo, ledger_dir=ledger_dir, config=cfg)
    normalized: Literal["approve", "reject"] = (
        "approve" if decision.lower() == "approve" else "reject"
    )
    try:
        updated = AttentionBudget().resolve_item(ledger, item_id, normalized, resolution_note=note)
    except KeyError:
        err_console.print(f"[red]Inbox item not found:[/red] {item_id}")
        sys.exit(1)

    if output_format.lower() == "json":
        payload = serialize_super_state(ledger, resolved_dir)
        payload["transitioned_ids"] = [t.ticket_id for t in updated]
        click.echo(json.dumps(payload, indent=2))
        return
    console.print(
        f"[green]Resolved[/green] {item_id} ({normalized}); updated {len(updated)} ticket(s)."
    )


@super_group.command("integrate")
@click.option("--repo", default=".", type=click.Path(exists=True, file_okay=False))
@click.option("--ledger-dir", type=click.Path(file_okay=False, path_type=Path), default=None)
@click.option("--target", default=None, help="Target branch (defaults to current HEAD).")
@click.option(
    "--strategy",
    type=click.Choice(["merge", "rebase"], case_sensitive=False),
    default=None,
)
@click.option(
    "--ticket",
    "ticket_ids",
    multiple=True,
    help="Integrate only this ticket, even one no verifier checked. Repeat for more.",
)
@click.option(
    "--output-format",
    default="text",
    type=click.Choice(["text", "json"], case_sensitive=False),
)
def super_integrate(
    repo: str,
    ledger_dir: Path | None,
    target: str | None,
    strategy: str | None,
    ticket_ids: tuple[str, ...],
    output_format: str,
) -> None:
    """Integrate verified READY_FOR_REVIEW Super-Agent tickets in dependency order.

    Tickets that ran with no verify command are skipped unless named with --ticket.
    """
    from agent_forge.orchestration.super_agent import TicketState
    from agent_forge.orchestration.super_agent_store import load_super_ledger, serialize_super_state

    cfg = load_config()
    ledger, resolved_dir = load_super_ledger(repo, ledger_dir=ledger_dir, config=cfg)
    chosen_strategy: Literal["merge", "rebase"] | None = (
        strategy.lower()  # type: ignore[assignment]
        if strategy
        else None
    )
    dispatcher, _bus = _build_super_dispatcher(
        repo,
        ledger,
        cfg,
        merge_strategy=chosen_strategy,
        target_branch=target,
        build_worker=False,
    )
    outcomes = asyncio.run(
        dispatcher.integrate_ready_tickets(ticket_ids=list(ticket_ids) if ticket_ids else None)
    )
    integrated_ids = [
        o.ticket.ticket_id for o in outcomes if o.ticket.state == TicketState.INTEGRATED
    ]
    blocked_ids = [o.ticket.ticket_id for o in outcomes if o.ticket.state != TicketState.INTEGRATED]
    if output_format.lower() == "json":
        payload = serialize_super_state(ledger, resolved_dir)
        payload["integrated_ids"] = integrated_ids
        payload["blocked_ids"] = blocked_ids
        click.echo(json.dumps(payload, indent=2))
    else:
        console.print(
            f"[bold]Integrated:[/bold] {len(integrated_ids)} | "
            f"[yellow]Blocked:[/yellow] {len(blocked_ids)}"
        )
    if blocked_ids:
        sys.exit(1)


# ---------------------------------------------------------------------------
# system
# ---------------------------------------------------------------------------


def _load_system_or_exit(spec_path: Path) -> Any:
    from pydantic import ValidationError

    from agent_forge.systems.schema import load_system_spec

    try:
        return load_system_spec(spec_path)
    except (FileNotFoundError, ValueError, ValidationError) as exc:
        err_console.print(f"[red]Invalid system spec:[/red] {exc}")
        sys.exit(1)


@main.group("system")
def system_group() -> None:
    """Validate, plan, and dry-run declarative multi-agent system.yaml manifests."""


@system_group.command("validate")
@click.argument("spec_path", type=click.Path(dir_okay=False, path_type=Path))
@click.option(
    "--output-format",
    default="text",
    type=click.Choice(["text", "json"], case_sensitive=False),
)
def system_validate(spec_path: Path, output_format: str) -> None:
    """Validate topology, bindings, budgets, and security policies of SPEC_PATH."""
    from agent_forge.systems.validator import validate_system

    spec = _load_system_or_exit(spec_path)
    report = validate_system(spec)
    if output_format.lower() == "json":
        click.echo(json.dumps(report.to_dict(), indent=2))
    elif report.valid:
        console.print(
            f"[green]Valid[/green] {spec.metadata.name} ({len(spec.agents)} agent(s), "
            f"digest={report.spec_digest[:12]})"
        )
    else:
        for issue in report.issues:
            color = "red" if issue.level == "error" else "yellow"
            err_console.print(
                f"[{color}]{issue.level.upper()}[/{color}] [{issue.code}] "
                f"{issue.path}: {issue.message}"
            )
    if not report.valid:
        sys.exit(1)


@system_group.command("plan")
@click.argument("spec_path", type=click.Path(dir_okay=False, path_type=Path))
@click.option(
    "--output-format",
    default="text",
    type=click.Choice(["text", "json", "mermaid"], case_sensitive=False),
)
def system_plan(spec_path: Path, output_format: str) -> None:
    """Compute parallel execution stages and Mermaid topology for SPEC_PATH."""
    from agent_forge.systems.simulator import build_execution_plan
    from agent_forge.systems.validator import SystemValidationError

    spec = _load_system_or_exit(spec_path)
    try:
        plan = build_execution_plan(spec)
    except SystemValidationError as exc:
        err_console.print(f"[red]{exc}[/red]")
        sys.exit(1)

    fmt = output_format.lower()
    if fmt == "json":
        click.echo(json.dumps(plan.to_dict(), indent=2))
        return
    if fmt == "mermaid":
        click.echo(plan.mermaid_diagram)
        return
    table = Table(title=f"System Execution Plan: {plan.system_name}")
    table.add_column("Stage", justify="right", style="cyan")
    table.add_column("Agents", style="green")
    for stage in plan.stages:
        table.add_row(str(stage.stage_index), ", ".join(stage.agent_ids))
    console.print(table)
    console.print(
        f"Max concurrency: {plan.max_effective_concurrency} | "
        f"Est. max tokens: {plan.estimated_max_tokens:,}"
    )


@system_group.command("run")
@click.argument("spec_path", type=click.Path(dir_okay=False, path_type=Path))
@click.option("--goal", required=True, help="Input goal or task passed to the system.")
@click.option("--repo", default=".", type=click.Path(exists=True, file_okay=False))
@click.option(
    "--dry-run/--live",
    default=True,
    help=(
        "Simulate safely without model calls (default). --live is not available yet: "
        "the CLI has no real worker, so it exits with an error."
    ),
)
@click.option(
    "--output-format",
    default="text",
    type=click.Choice(["text", "json"], case_sensitive=False),
)
def system_run(
    spec_path: Path,
    goal: str,
    repo: str,
    dry_run: bool,
    output_format: str,
) -> None:
    """Execute or locally dry-run SPEC_PATH against REPO."""
    import logging

    from agent_forge.observability.logger import setup_logging
    from agent_forge.systems.simulator import SIMULATION_NOTICE, simulate_system
    from agent_forge.systems.validator import SystemValidationError

    if not dry_run:
        err_console.print(
            "[red]agent-forge system run --live is not available yet.[/red] "
            "The CLI has no real worker, so a live run would still be simulated. "
            "Drop --live to run the dry-run simulation, or use `agent-forge super run` "
            "for real model execution. Real system execution is planned in Milestone 22."
        )
        sys.exit(2)

    spec = _load_system_or_exit(spec_path)
    prev_level: int | None = None
    if output_format.lower() == "json":
        setup_logging(level="WARNING")
        prev_level = logging.getLogger().level
        logging.getLogger().setLevel(logging.WARNING)
    try:
        report = asyncio.run(simulate_system(spec, goal=goal, repo_path=repo, dry_run=dry_run))
    except SystemValidationError as exc:
        err_console.print(f"[red]{exc}[/red]")
        sys.exit(1)
    finally:
        if prev_level is not None:
            logging.getLogger().setLevel(prev_level)

    if output_format.lower() == "json":
        click.echo(json.dumps(report.to_dict(), indent=2))
    elif report.simulated:
        badge = "[yellow]SIMULATED[/yellow]" if report.passed else "[red]FAIL[/red]"
        console.print(f"{badge} {report.summary}")
        err_console.print(f"[yellow]{SIMULATION_NOTICE}[/yellow]")
    else:
        badge = "[green]PASS[/green]" if report.passed else "[red]FAIL[/red]"
        console.print(f"{badge} {report.summary}")
    if not report.passed:
        sys.exit(1)


# ---------------------------------------------------------------------------
# deploy
# ---------------------------------------------------------------------------


def _resolve_control_plane_connection(
    url: str | None,
    api_key: str | None,
) -> tuple[str, str]:
    resolved_url = (
        url or os.environ.get("AGENT_FORGE_CONTROL_PLANE_URL") or "http://127.0.0.1:8000"
    ).rstrip("/")
    resolved_key = api_key if api_key is not None else os.environ.get("AGENT_FORGE_API_KEY", "")
    return resolved_url, resolved_key


def _execute_control_plane_call(coro: Any) -> Any:
    import httpx

    from agent_forge.service.client import HostedServiceClientError

    try:
        return asyncio.run(coro)
    except HostedServiceClientError as exc:
        code_prefix = f"[{exc.code}] " if exc.code else ""
        err_console.print(f"[red]Control plane error ({exc.status_code}):[/red] {code_prefix}{exc}")
        sys.exit(1)
    except (httpx.HTTPError, OSError, TimeoutError, ValueError, RuntimeError) as exc:
        err_console.print(f"[red]Control plane request failed:[/red] {exc}")
        sys.exit(1)


@main.group("deploy")
def deploy_group() -> None:
    """Deploy, promote, roll back, and run systems on the managed control plane."""


@deploy_group.command("apply")
@click.argument("spec_path", type=click.Path(dir_okay=False, path_type=Path))
@click.option("--url", default=None, help="Control-plane URL (env: AGENT_FORGE_CONTROL_PLANE_URL).")
@click.option("--api-key", default=None, help="API key (env: AGENT_FORGE_API_KEY).")
@click.option("--tenant", default=None, help="Tenant header for local auth-disabled dev servers.")
@click.option(
    "--strategy",
    default="replace",
    type=click.Choice(["replace", "canary"], case_sensitive=False),
)
@click.option("--canary-weight", default=10, type=int, help="Canary traffic percentage (1-99).")
@click.option("--notes", default="", help="Optional revision notes.")
@click.option(
    "--output-format",
    default="text",
    type=click.Choice(["text", "json"], case_sensitive=False),
)
def deploy_apply(
    spec_path: Path,
    url: str | None,
    api_key: str | None,
    tenant: str | None,
    strategy: str,
    canary_weight: int,
    notes: str,
    output_format: str,
) -> None:
    """Validate SPEC_PATH locally and deploy a versioned revision to the control plane."""
    from agent_forge.service.client import ControlPlaneClient
    from agent_forge.service.control_plane_models import SystemDeployRequest
    from agent_forge.systems.validator import validate_system

    spec = _load_system_or_exit(spec_path)
    report = validate_system(spec)
    if not report.valid:
        for issue in report.errors:
            err_console.print(f"[red][{issue.code}][/red] {issue.path}: {issue.message}")
        sys.exit(1)

    base_url, key = _resolve_control_plane_connection(url, api_key)
    raw_yaml = spec_path.read_text(encoding="utf-8")
    norm_strategy: Literal["replace", "canary"] = (
        "canary" if strategy.lower() == "canary" else "replace"
    )

    async def _run() -> Any:
        client = ControlPlaneClient(base_url=base_url, api_key=key, tenant_id=tenant)
        try:
            return await client.deploy_system(
                SystemDeployRequest(
                    spec_yaml=raw_yaml,
                    strategy=norm_strategy,
                    canary_weight=canary_weight,
                    notes=notes,
                )
            )
        finally:
            await client.aclose()

    dep = _execute_control_plane_call(_run())
    if output_format.lower() == "json":
        click.echo(json.dumps(dep.model_dump(mode="json"), indent=2))
        return
    canary_info = (
        f" | canary=rev {dep.canary_revision.revision_number} ({dep.canary_weight}%)"
        if dep.canary_revision is not None
        else ""
    )
    console.print(
        f"[green]Deployed[/green] {dep.system_name} (tenant={dep.tenant_id}): "
        f"stable=rev {dep.stable_revision.revision_number}{canary_info}"
    )


@deploy_group.command("list")
@click.option("--url", default=None, help="Control-plane URL (env: AGENT_FORGE_CONTROL_PLANE_URL).")
@click.option("--api-key", default=None, help="API key (env: AGENT_FORGE_API_KEY).")
@click.option("--tenant", default=None, help="Tenant header for local auth-disabled dev servers.")
@click.option(
    "--output-format",
    default="text",
    type=click.Choice(["text", "json"], case_sensitive=False),
)
def deploy_list(
    url: str | None,
    api_key: str | None,
    tenant: str | None,
    output_format: str,
) -> None:
    """List systems registered for the authenticated tenant."""
    from agent_forge.service.client import ControlPlaneClient

    base_url, key = _resolve_control_plane_connection(url, api_key)

    async def _run() -> Any:
        client = ControlPlaneClient(base_url=base_url, api_key=key, tenant_id=tenant)
        try:
            return await client.list_systems()
        finally:
            await client.aclose()

    result = _execute_control_plane_call(_run())
    if output_format.lower() == "json":
        click.echo(json.dumps(result.model_dump(mode="json"), indent=2))
        return
    table = Table(title=f"Deployed Systems ({result.tenant_id})")
    table.add_column("System")
    table.add_column("Stable Rev", justify="right")
    table.add_column("Canary")
    table.add_column("Updated By")
    for dep in result.systems:
        canary_col = (
            f"rev {dep.canary_revision.revision_number} ({dep.canary_weight}%)"
            if dep.canary_revision is not None
            else "-"
        )
        table.add_row(
            dep.system_name,
            str(dep.stable_revision.revision_number),
            canary_col,
            dep.updated_by,
        )
    console.print(table)


@deploy_group.command("status")
@click.argument("system_name")
@click.option("--url", default=None, help="Control-plane URL (env: AGENT_FORGE_CONTROL_PLANE_URL).")
@click.option("--api-key", default=None, help="API key (env: AGENT_FORGE_API_KEY).")
@click.option("--tenant", default=None, help="Tenant header for local auth-disabled dev servers.")
@click.option(
    "--output-format",
    default="text",
    type=click.Choice(["text", "json"], case_sensitive=False),
)
def deploy_status(
    system_name: str,
    url: str | None,
    api_key: str | None,
    tenant: str | None,
    output_format: str,
) -> None:
    """Inspect active revisions for SYSTEM_NAME on the control plane."""
    from agent_forge.service.client import ControlPlaneClient

    base_url, key = _resolve_control_plane_connection(url, api_key)

    async def _run() -> Any:
        client = ControlPlaneClient(base_url=base_url, api_key=key, tenant_id=tenant)
        try:
            return await client.get_system(system_name)
        finally:
            await client.aclose()

    dep = _execute_control_plane_call(_run())
    if output_format.lower() == "json":
        click.echo(json.dumps(dep.model_dump(mode="json"), indent=2))
        return
    console.print(
        f"[bold]{dep.system_name}[/bold] (tenant={dep.tenant_id}) — "
        f"stable=rev {dep.stable_revision.revision_number}"
    )


@deploy_group.command("promote")
@click.argument("system_name")
@click.option("--url", default=None, help="Control-plane URL (env: AGENT_FORGE_CONTROL_PLANE_URL).")
@click.option("--api-key", default=None, help="API key (env: AGENT_FORGE_API_KEY).")
@click.option("--tenant", default=None, help="Tenant header for local auth-disabled dev servers.")
@click.option("--notes", default="", help="Optional promotion notes.")
@click.option(
    "--output-format",
    default="text",
    type=click.Choice(["text", "json"], case_sensitive=False),
)
def deploy_promote(
    system_name: str,
    url: str | None,
    api_key: str | None,
    tenant: str | None,
    notes: str,
    output_format: str,
) -> None:
    """Promote active canary revision of SYSTEM_NAME to stable."""
    from agent_forge.service.client import ControlPlaneClient

    base_url, key = _resolve_control_plane_connection(url, api_key)

    async def _run() -> Any:
        client = ControlPlaneClient(base_url=base_url, api_key=key, tenant_id=tenant)
        try:
            return await client.promote_system(system_name, notes=notes)
        finally:
            await client.aclose()

    dep = _execute_control_plane_call(_run())
    if output_format.lower() == "json":
        click.echo(json.dumps(dep.model_dump(mode="json"), indent=2))
        return
    console.print(
        f"[green]Promoted[/green] {dep.system_name} to stable "
        f"rev {dep.stable_revision.revision_number}"
    )


@deploy_group.command("rollback")
@click.argument("system_name")
@click.option("--revision", default=None, type=int, help="Explicit target revision number.")
@click.option("--url", default=None, help="Control-plane URL (env: AGENT_FORGE_CONTROL_PLANE_URL).")
@click.option("--api-key", default=None, help="API key (env: AGENT_FORGE_API_KEY).")
@click.option("--tenant", default=None, help="Tenant header for local auth-disabled dev servers.")
@click.option("--notes", default="", help="Optional rollback reason.")
@click.option(
    "--output-format",
    default="text",
    type=click.Choice(["text", "json"], case_sensitive=False),
)
def deploy_rollback(
    system_name: str,
    revision: int | None,
    url: str | None,
    api_key: str | None,
    tenant: str | None,
    notes: str,
    output_format: str,
) -> None:
    """Roll back SYSTEM_NAME to its previous or specified revision."""
    from agent_forge.service.client import ControlPlaneClient

    base_url, key = _resolve_control_plane_connection(url, api_key)

    async def _run() -> Any:
        client = ControlPlaneClient(base_url=base_url, api_key=key, tenant_id=tenant)
        try:
            return await client.rollback_system(system_name, target_revision=revision, notes=notes)
        finally:
            await client.aclose()

    dep = _execute_control_plane_call(_run())
    if output_format.lower() == "json":
        click.echo(json.dumps(dep.model_dump(mode="json"), indent=2))
        return
    console.print(
        f"[yellow]Rolled back[/yellow] {dep.system_name} to stable "
        f"rev {dep.stable_revision.revision_number}"
    )


@deploy_group.command("run")
@click.argument("system_name")
@click.option("--goal", required=True, help="Goal prompt dispatched to the deployed system.")
@click.option("--idempotency-key", default=None, help="Optional idempotency key.")
@click.option(
    "--track",
    default=None,
    type=click.Choice(["stable", "canary"], case_sensitive=False),
)
@click.option("--dry-run/--live", default=True, help="Execute safely in simulation mode.")
@click.option("--wait/--no-wait", default=False, help="Poll until execution completes.")
@click.option("--url", default=None, help="Control-plane URL (env: AGENT_FORGE_CONTROL_PLANE_URL).")
@click.option("--api-key", default=None, help="API key (env: AGENT_FORGE_API_KEY).")
@click.option("--tenant", default=None, help="Tenant header for local auth-disabled dev servers.")
@click.option(
    "--output-format",
    default="text",
    type=click.Choice(["text", "json"], case_sensitive=False),
)
def deploy_run(
    system_name: str,
    goal: str,
    idempotency_key: str | None,
    track: str | None,
    dry_run: bool,
    wait: bool,
    url: str | None,
    api_key: str | None,
    tenant: str | None,
    output_format: str,
) -> None:
    """Dispatch a durable goal execution against SYSTEM_NAME on the control plane."""
    from agent_forge.service.client import ControlPlaneClient
    from agent_forge.service.control_plane_models import SystemDispatchRequest

    base_url, key = _resolve_control_plane_connection(url, api_key)
    norm_track: Literal["stable", "canary"] | None = None
    if track is not None:
        norm_track = "canary" if track.lower() == "canary" else "stable"

    async def _run() -> Any:
        client = ControlPlaneClient(base_url=base_url, api_key=key, tenant_id=tenant)
        try:
            exe = await client.dispatch_execution(
                system_name,
                SystemDispatchRequest(
                    goal=goal,
                    track=norm_track,
                    dry_run=dry_run,
                    idempotency_key=idempotency_key,
                ),
                idempotency_key=idempotency_key,
            )
            if wait:
                return await client.wait_for_execution(exe.execution_id)
            return exe
        finally:
            await client.aclose()

    exe = _execute_control_plane_call(_run())
    if output_format.lower() == "json":
        click.echo(json.dumps(exe.model_dump(mode="json"), indent=2))
        return
    outcome = f" outcome={exe.outcome}" if exe.outcome else ""
    console.print(
        f"[bold]{exe.execution_id}[/bold] {exe.system_name} rev {exe.revision_number} "
        f"({exe.track}) — status={exe.status}{outcome}"
    )
    if exe.simulated:
        from agent_forge.systems.simulator import SIMULATION_NOTICE

        err_console.print(f"[yellow]{SIMULATION_NOTICE}[/yellow]")
    elif exe.result is None:
        err_console.print(
            "[yellow]Result pending. A control plane without a configured executor runs "
            "the stub simulator and calls no model. Use --wait to see the outcome.[/yellow]"
        )


if __name__ == "__main__":
    main()
