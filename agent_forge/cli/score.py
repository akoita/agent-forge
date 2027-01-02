"""`agent-forge score`: run your own agent on a file of cases and count what passes."""

from __future__ import annotations

import asyncio
import json
import sys
from pathlib import Path
from typing import TYPE_CHECKING

import click

if TYPE_CHECKING:
    from agent_forge.scoring import Scored


@click.group("score")
def score_group() -> None:
    """Score your own agent on a file of cases."""


@score_group.command("run")
@click.argument("target")
@click.argument("cases_file", type=click.Path(exists=True, dir_okay=False, path_type=Path))
@click.option(
    "--report", type=click.Path(dir_okay=False, path_type=Path), help="Write the report as JSON."
)
@click.option(
    "--repeat", default=1, show_default=True, type=click.IntRange(min=1), help="Tries per case."
)
@click.option(
    "--jobs", default=1, show_default=True, type=click.IntRange(min=1), help="Tries run at once."
)
@click.option("--only", multiple=True, metavar="ID", help="Run only this case. Repeatable.")
@click.option(
    "--max-cost-usd", type=click.FloatRange(min=0), help="Start no more tries once this is spent."
)
@click.option(
    "--min-pass-rate",
    default=1.0,
    show_default=True,
    type=click.FloatRange(0, 1),
    help="Exit with 1 when fewer tries than this share pass.",
)
def run_command(
    target: str,
    cases_file: Path,
    report: Path | None,
    repeat: int,
    jobs: int,
    only: tuple[str, ...],
    max_cost_usd: float | None,
    min_pass_rate: float,
) -> None:
    """Run TARGET on every case of CASES_FILE.

    TARGET is an agent, or a function that returns one or answers a case, in
    your own program: path/to/app.py:agent or package.module:agent. Your program
    is imported as `python` would do.
    """
    from agent_forge.scoring import load_cases, load_target, score

    try:
        cases = load_cases(cases_file)
        unknown = sorted(set(only) - {case.id for case in cases})
        if unknown:
            raise click.ClickException(f"{cases_file} has no case {', '.join(unknown)}")
        found, module = load_target(target)
        result = asyncio.run(
            score(
                found,
                [case for case in cases if not only or case.id in only],
                name=target,
                functions=module,
                repeat=repeat,
                jobs=jobs,
                max_cost_usd=max_cost_usd,
                on_scored=_print_scored,
            )
        )
    except ValueError as exc:
        raise click.ClickException(str(exc)) from exc
    if result.not_run:
        click.echo(f"{len(result.not_run)} not run: the cost limit was reached.")
    click.echo(
        f"{result.passed} of {result.total} passed ({result.pass_rate:.0%}), "
        f"${result.cost_usd:.4f}, {result.seconds:.1f} s"
    )
    if report is not None:
        report.write_text(
            json.dumps(result.to_json(), indent=2, ensure_ascii=False) + "\n", encoding="utf-8"
        )
        click.echo(f"Report: {report}")
    if result.pass_rate < min_pass_rate:
        sys.exit(1)


def _print_scored(scored: Scored) -> None:
    from agent_forge.visible_text import one_line

    mark = "pass" if scored.passed else "FAIL"
    click.echo(f"{mark}  {scored.case}  ${scored.cost_usd:.4f}  {scored.seconds:.1f} s")
    if scored.reason:
        click.echo(f"      {one_line(' '.join(scored.reason.split()))[:400]}")


@score_group.command("compare")
@click.argument("before", type=click.Path(exists=True, dir_okay=False, path_type=Path))
@click.argument("after", type=click.Path(exists=True, dir_okay=False, path_type=Path))
def compare_command(before: Path, after: Path) -> None:
    """Show what got better or worse between two reports.

    Exits with 1 when a case got worse.
    """
    from agent_forge.scoring import compare, load_report

    try:
        found = compare(load_report(before), load_report(after))
    except ValueError as exc:
        raise click.ClickException(str(exc)) from exc
    for title, ids in (
        ("better", found.improved),
        ("worse", found.worse),
        ("not compared (new, removed or changed)", found.not_compared),
    ):
        if ids:
            click.echo(f"{title}: {', '.join(ids)}")
    click.echo(f"same: {len(found.same)}")
    click.echo(
        f"pass rate {found.before_rate:.0%} -> {found.after_rate:.0%}, "
        f"cost ${found.before_cost_usd:.4f} -> ${found.after_cost_usd:.4f}"
    )
    if found.worse:
        sys.exit(1)
