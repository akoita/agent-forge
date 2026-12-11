"""`agent-forge models`: validate, benchmark and list model profiles."""

from __future__ import annotations

import asyncio
import json
import os
import sys
from contextlib import redirect_stdout
from dataclasses import asdict
from pathlib import Path
from typing import TYPE_CHECKING, Any

import click
from rich.table import Table

from agent_forge.config import USER_CONFIG_DIR, ForgeConfig, load_config
from agent_forge.llm.credentials import resolve_api_key

if TYPE_CHECKING:
    from typing import Literal

from agent_forge.cli._console import console
from agent_forge.cli.run_support import _apply_model_profile, _run_agent


@click.group()
def models() -> None:
    """Inspect and qualify configured models."""


@models.command("validate")
@click.argument("profile")
@click.option("--live", is_flag=True, help="Allow a limited, two-turn provider API probe.")
@click.option("--fix-repo", type=click.Path(exists=True, file_okay=False, path_type=Path))
@click.option("--fix-task", help="Coding task for an independently graded fixture.")
@click.option("--verify-command", help="Check to run on a fresh checkout with the candidate patch.")
@click.option(
    "--sandbox-backend",
    default=None,
    type=click.Choice(
        ["docker", "bwrap", "seatbelt", "native", "auto", "remote"], case_sensitive=False
    ),
    help="Sandbox backend for the --fix-repo coding probe.",
)
def validate_model(
    profile: str,
    live: bool,
    fix_repo: Path | None,
    fix_task: str | None,
    verify_command: str | None,
    sandbox_backend: str | None,
) -> None:
    """Report tool and coding qualification for a configured model profile."""
    from agent_forge.llm.qualification import qualification_report

    _validate_fix_options(live, fix_repo, fix_task, verify_command)
    config = load_config(
        cli_overrides={"sandbox.backend": sandbox_backend.lower()} if sandbox_backend else None
    )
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
    # Ten steps lets a small model read, edit and re-test a one-line fix; the
    # token cap below still bounds spend.
    run_config.agent.max_iterations = min(run_config.agent.max_iterations, 10)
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
