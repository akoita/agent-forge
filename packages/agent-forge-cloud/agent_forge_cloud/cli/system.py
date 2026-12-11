"""`agent-forge system`: validate, plan and run system specs."""

from __future__ import annotations

import asyncio
import json
import sys
from pathlib import Path
from typing import Any

import click
from rich.table import Table

from agent_forge.cli._console import console, err_console

# ---------------------------------------------------------------------------
# system
# ---------------------------------------------------------------------------


def _load_system_or_exit(spec_path: Path) -> Any:
    from pydantic import ValidationError

    from agent_forge_cloud.systems.schema import load_system_spec

    try:
        return load_system_spec(spec_path)
    except (FileNotFoundError, ValueError, ValidationError) as exc:
        err_console.print(f"[red]Invalid system spec:[/red] {exc}")
        sys.exit(1)


@click.group("system")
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
    from agent_forge_cloud.systems.validator import validate_system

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
    from agent_forge_cloud.systems.simulator import build_execution_plan
    from agent_forge_cloud.systems.validator import SystemValidationError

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
        "Simulate without model calls (default), or run real agents with --live. A live run "
        "works on a scratch copy of --repo; keys come from the environment variables each "
        "agent declares under `secrets`."
    ),
)
@click.option(
    "--apply",
    "apply_patch",
    is_flag=True,
    help="With --live: apply the merged patch to --repo when the system's contract passes.",
)
@click.option(
    "--keep-workspace",
    is_flag=True,
    help="With --live: keep the scratch workspace and print its path.",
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
    apply_patch: bool,
    keep_workspace: bool,
    output_format: str,
) -> None:
    """Run SPEC_PATH against REPO: a dry-run simulation, or real agents with --live."""
    import logging

    from agent_forge.observability.logger import setup_logging
    from agent_forge_cloud.systems.local_run import LocalRunError, run_system
    from agent_forge_cloud.systems.simulator import SIMULATION_NOTICE
    from agent_forge_cloud.systems.validator import SystemValidationError

    if dry_run and (apply_patch or keep_workspace):
        err_console.print("[red]--apply and --keep-workspace need --live.[/red]")
        sys.exit(2)
    spec = _load_system_or_exit(spec_path)
    as_json = output_format.lower() == "json"
    if as_json:
        setup_logging(level="WARNING")
        logging.getLogger().setLevel(logging.WARNING)
    try:
        report = asyncio.run(
            run_system(
                spec,
                goal=goal,
                repo=repo,
                live=not dry_run,
                apply=apply_patch,
                keep_workspace=keep_workspace,
            )
        )
    except (SystemValidationError, LocalRunError) as exc:
        err_console.print(f"[red]{exc}[/red]")
        sys.exit(1)

    passed = bool(report.get("simulation_passed" if dry_run else "contract_passed"))
    if as_json:
        click.echo(json.dumps(report, indent=2, default=str))
    elif dry_run:
        badge = "[yellow]SIMULATED[/yellow]" if passed else "[red]FAIL[/red]"
        console.print(f"{badge} {report.get('summary', '')}")
        err_console.print(f"[yellow]{SIMULATION_NOTICE}[/yellow]")
    else:
        _print_live_report(report, repo=repo)
    if not passed:
        sys.exit(1)


def _print_live_report(report: dict[str, Any], *, repo: str) -> None:
    table = Table(title="Agents")
    for column in ("Agent", "Role", "State", "Verified", "Reason"):
        table.add_column(column)
    for step in report.get("steps", []):
        table.add_row(
            str(step.get("agent_id", "")),
            str(step.get("role", "")),
            str(step.get("state", "")),
            "yes" if step.get("verified") else "no",
            str(step.get("reason") or ""),
        )
    console.print(table)
    badge = "[green]PASS[/green]" if report.get("contract_passed") else "[red]FAIL[/red]"
    console.print(f"{badge} {report.get('summary', '')}")
    patch = str(report.get("patch") or "")
    files = sorted({line[6:] for line in patch.splitlines() if line.startswith("+++ b/")})
    if report.get("applied"):
        console.print(f"Applied the patch to {repo}: {', '.join(files)}")
    elif files:
        console.print(
            f"Patch touches {', '.join(files)}. Re-run with --apply to write it to {repo}, "
            "or --output-format json to get it."
        )
    if report.get("workspace"):
        console.print(f"Workspace kept at {report['workspace']}")
