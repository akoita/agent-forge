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


def format_spec_errors(exc: Exception) -> str:
    """One line per problem, each naming the field path, for a failed spec load."""
    from pydantic import ValidationError

    if not isinstance(exc, ValidationError):
        return str(exc)
    lines = []
    for err in exc.errors():
        where = ".".join(str(part) for part in err["loc"]) or "(top level)"
        message = err["msg"]
        if err["type"] == "extra_forbidden":
            message = "unknown field; check the spelling against `agent-forge system schema`"
        elif err["type"] == "missing":
            message = "required field is missing"
        lines.append(f"  {where}: {message}")
    return f"{exc.error_count()} problem(s):\n" + "\n".join(lines)


def _load_system_or_exit(spec_path: Path) -> Any:
    from pydantic import ValidationError

    from agent_forge_cloud.systems.schema import load_system_spec

    try:
        return load_system_spec(spec_path)
    except (FileNotFoundError, ValueError, ValidationError) as exc:
        err_console.print(f"[red]Invalid system spec:[/red] {format_spec_errors(exc)}")
        sys.exit(1)


@click.group("system")
def system_group() -> None:
    """Validate, plan, and dry-run declarative multi-agent system.yaml manifests."""


@system_group.command("schema")
@click.option(
    "--output",
    type=click.Path(dir_okay=False, path_type=Path),
    default=None,
    help="Write the schema to this file instead of printing it.",
)
def system_schema(output: Path | None) -> None:
    """Print the JSON Schema of system.yaml, for editor completion and checks."""
    from agent_forge_cloud.systems.templates import system_json_schema

    text = json.dumps(system_json_schema(), indent=2, sort_keys=True) + "\n"
    if output is None:
        click.echo(text, nl=False)
        return
    output.write_text(text, encoding="utf-8")
    console.print(f"Wrote {output}")


@system_group.command("init")
@click.argument(
    "path", type=click.Path(dir_okay=False, path_type=Path), default=Path("system.yaml")
)
@click.option(
    "--template",
    type=click.Choice(["single", "pipeline", "parallel"], case_sensitive=False),
    default="single",
    show_default=True,
    help="single: one agent. pipeline: implement, then document. parallel: two scoped agents.",
)
@click.option("--name", default=None, help="System name (default: the folder's name).")
@click.option("--verify", default="python3 -m pytest -q", show_default=True, help="Check command.")
@click.option(
    "--provider",
    default=None,
    help="Model provider for every agent (default: your configured provider).",
)
@click.option(
    "--model",
    default=None,
    help="Model id for every agent (default: the provider's default model).",
)
@click.option("--force", is_flag=True, help="Overwrite PATH if it exists.")
def system_init(
    path: Path,
    template: str,
    name: str | None,
    verify: str,
    provider: str | None,
    model: str | None,
    force: bool,
) -> None:
    """Write a commented, valid starter system.yaml to PATH."""
    import re

    from agent_forge.config import load_config
    from agent_forge_cloud.systems.schema import parse_system_yaml
    from agent_forge_cloud.systems.templates import render_template
    from agent_forge_cloud.systems.validator import validate_system

    if path.exists() and not force:
        err_console.print(f"[red]{path} exists.[/red] Pass --force to overwrite it.")
        sys.exit(1)
    cfg = load_config()
    if provider and provider not in cfg.providers:
        known = ", ".join(sorted(cfg.providers))
        err_console.print(f"[red]Unknown provider {provider!r}.[/red] Known providers: {known}.")
        sys.exit(1)
    provider = provider or cfg.agent.default_provider
    settings = cfg.providers.get(provider)
    if not model:
        same_provider = provider == cfg.agent.default_provider
        model = cfg.agent.default_model if same_provider or settings is None else ""
        model = model or (settings.default_model if settings is not None else "")
    key_env = settings.api_key_env if settings is not None and settings.api_key_env else ""
    raw_name = name or path.resolve().parent.name
    system_name = re.sub(r"[^a-z0-9-]+", "-", raw_name.lower()).strip("-")[:63] or "my-system"
    text = render_template(
        template,
        name=system_name,
        path=str(path),
        provider=provider,
        model=model,
        key_env=key_env or "GEMINI_API_KEY",
        verify=verify,
        backend="native",
    )
    report = validate_system(parse_system_yaml(text))
    if not report.valid:  # a template bug, never the user's input
        err_console.print(f"[red]Template {template} is invalid:[/red] {report.issues}")
        sys.exit(1)
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(text, encoding="utf-8")
    console.print(
        f"Wrote {path} ({template}, {provider}/{model}). "
        f'Next: agent-forge system run {path} --goal "..." --repo .'
    )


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
