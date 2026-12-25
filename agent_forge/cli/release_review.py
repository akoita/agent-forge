"""`agent-forge release-review`: compare a release with its frozen Release record (#862)."""

from __future__ import annotations

import asyncio
import json
from pathlib import Path

import click

_EXIT = {"keep": 0, "adjust": 1, "roll back": 1, "wait": 2}


@click.command("release-review")
@click.argument("record", type=click.Path(exists=True, dir_okay=False, path_type=Path))
@click.option(
    "--version", "version", default="", help="Released version (default: from the title)."
)
@click.option(
    "--gather",
    is_flag=True,
    help="Run each signal's command in a sandbox, on the published package.",
)
@click.option(
    "--allow-host",
    "hosts",
    multiple=True,
    help="With --gather: a host the commands may reach besides the package registries. Repeat it.",
)
@click.option("--write", is_flag=True, help="Write the results into the record's Results section.")
@click.option(
    "--output-format",
    default="text",
    type=click.Choice(["text", "json"], case_sensitive=False),
    help="Output format.",
)
def release_review_command(
    record: Path,
    version: str,
    gather: bool,
    hosts: tuple[str, ...],
    write: bool,
    output_format: str,
) -> None:
    """Review a release against the plan its owner froze, and propose a decision.

    Exits 0 for keep, 1 for adjust or roll back, 2 when no decision is possible yet.
    The proposal is advice: the record's owner decides.
    """
    from agent_forge.release_review import (
        ReleaseRecordError,
        load_release_record,
        review_release,
        sandbox_runner,
        write_results,
    )

    try:
        loaded = load_release_record(record, version=version)
    except ReleaseRecordError as exc:
        raise click.ClickException(str(exc)) from exc
    run = None
    if gather:
        from agent_forge.agent.runner import build_sandbox_config
        from agent_forge.config import load_config

        run = sandbox_runner(build_sandbox_config(load_config()), hosts=hosts)
    review = asyncio.run(review_release(loaded, run))
    if write:
        write_results(review)
    if output_format.lower() == "json":
        click.echo(json.dumps(review.to_json(), indent=2, default=str))
        raise SystemExit(_EXIT[review.proposal.decision])
    plan = {
        "frozen": "frozen, unchanged",
        "not frozen": "never frozen",
        "changed": "EDITED after it was frozen",
    }[loaded.frozen]
    click.echo(f"{loaded.title} (version {loaded.version or 'unknown'}). Plan: {plan}.")
    for item in review.results:
        how = "by hand" if item.by_hand else "command"
        detail = f"  {item.actual}" if item.actual else ""
        click.echo(f"  {item.id:<4} {item.verdict:<20} {how:<8}{detail}")
    click.echo(f"Proposal: {review.proposal.decision}. {review.proposal.reason}")
    owner = loaded.owner or "the record's owner"
    click.echo(f"{owner} decides, in the record's Decision section.")
    if write:
        click.echo(f"Results written to {record}.")
    raise SystemExit(_EXIT[review.proposal.decision])
