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
    from agent_forge_cloud.systems.simulator import SIMULATION_NOTICE, simulate_system
    from agent_forge_cloud.systems.validator import SystemValidationError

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
