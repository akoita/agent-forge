"""`agent-forge factory-report`: one month of factory metrics for a project (#861)."""

from __future__ import annotations

import json
from pathlib import Path

import click


@click.command("factory-report")
@click.option(
    "--repo",
    default=".",
    type=click.Path(exists=True, file_okay=False),
    help="Repository directory.",
)
@click.option("--month", default=None, help="Month as YYYY-MM. Default: this month.")
@click.option(
    "--sessions-dir",
    type=click.Path(file_okay=False, path_type=Path),
    default=None,
    help="Directory holding stored sessions.",
)
@click.option(
    "--output-format",
    default="text",
    type=click.Choice(["text", "json", "markdown"], case_sensitive=False),
    help="Output format.",
)
def factory_report_command(
    repo: str, month: str | None, sessions_dir: Path | None, output_format: str
) -> None:
    """Report what verified changes cost this month, and what they asked of people.

    Read from this computer only: nothing is sent, and the remote is not asked.
    """
    from agent_forge.agent.session import SessionStore
    from agent_forge.factory_metrics import FactoryMonthError, factory_report, render_markdown
    from agent_forge.visible_text import one_line

    try:
        report = factory_report(repo, month=month, session_store=SessionStore(sessions_dir))
    except FactoryMonthError as exc:
        raise click.UsageError(str(exc)) from exc
    fmt = output_format.lower()
    if fmt == "json":
        click.echo(json.dumps(report.to_json(), indent=2))
        return
    text = render_markdown(report, project=Path(repo).resolve().name)
    if fmt == "markdown":
        click.echo(text, nl=False)
        return
    click.echo(f"Factory report for {report.month}")
    for line in text.splitlines():
        if line.startswith("| ") and not line.startswith(("| Measure", "| ---")):
            name, value = (cell.strip() for cell in line.strip("|").split("|", 1))
            click.echo(f"  {name + ':':<38}{value.rstrip('| ').strip()}")
    for item in report.rollbacks:
        title = one_line(" ".join(item.title.split()))
        click.echo(
            f"  Rolled back {item.date[:10]}: {title} "
            f"({item.commit[:7]} reverted by {item.reverted_by[:7]})"
        )
    for note in report.notes:
        click.echo(note)
