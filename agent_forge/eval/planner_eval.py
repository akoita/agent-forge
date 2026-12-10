"""Compare the LLM ticket planner with the heuristic split (issue #298).

Each case is a small repository and a request. The eval routes the request with
both planners and grades the ticket graph against the case's constraints:

- ``parallel``: file groups that should land in separate tickets with no
  dependency path between them, so they can run at the same time.
- ``ordered``: ``(a, b)`` file pairs where the work on ``b`` needs the work on
  ``a``: ``b``'s ticket is ``a``'s ticket or depends on it.
- ``external``: whether some ticket must be flagged as an external action.
- ``max_tickets``: the most tickets a sensible plan uses.

A plan passes when it meets every constraint. Only routing runs: no worker,
no sandbox, so a live run costs one planner call per case and repeat.

Run it with ``python -m agent_forge.eval.planner_eval --max-usd 0.2 --output-dir out``.
``--dry-run`` grades the heuristic only and spends nothing.
"""

from __future__ import annotations

import argparse
import asyncio
import fnmatch
import json
import sys
import tempfile
from dataclasses import asdict, dataclass, field
from datetime import UTC, datetime
from pathlib import Path
from typing import TYPE_CHECKING, Any

from agent_forge.eval.swarm_eval import wilson
from agent_forge.orchestration.super_agent import SuperAgentRouter, Ticket, TicketLedger

if TYPE_CHECKING:
    from agent_forge.orchestration.super_agent import TicketPlannerFn


@dataclass(frozen=True)
class PlannerCase:
    """One request and the constraints a good ticket graph meets."""

    id: str
    request: str
    files: tuple[str, ...]
    parallel: tuple[tuple[str, ...], ...] = ()
    ordered: tuple[tuple[str, str], ...] = ()
    external: bool = False
    max_tickets: int = 12


CASES: tuple[PlannerCase, ...] = (
    PlannerCase(
        id="prose-two-bugs",
        request=(
            "Two bugs. slugify() in text.py must lowercase and join words with single hyphens. "
            "cents() in money.py must round half up. Fix both."
        ),
        files=("text.py", "money.py", "tests/test_text.py", "tests/test_money.py"),
        parallel=(("text.py",), ("money.py",)),
        max_tickets=2,
    ),
    PlannerCase(
        id="list-three-modules",
        request="1. Fix math_ops.py\n2. Fix string_ops.py\n3. Fix date_ops.py",
        files=("math_ops.py", "string_ops.py", "date_ops.py"),
        parallel=(("math_ops.py",), ("string_ops.py",), ("date_ops.py",)),
        max_tickets=3,
    ),
    PlannerCase(
        id="coupled-rename",
        request="Rename parse_cfg to load_config in config.py and update every caller in app.py.",
        files=("config.py", "app.py", "README.md"),
        ordered=(("config.py", "app.py"),),
        max_tickets=2,
    ),
    PlannerCase(
        id="helper-then-use",
        request=(
            "Add a slugify helper to utils/text.py, then use it in app/routes.py to build "
            "the URL slugs."
        ),
        files=("utils/text.py", "app/routes.py", "app/__init__.py", "utils/__init__.py"),
        ordered=(("utils/text.py", "app/routes.py"),),
        max_tickets=2,
    ),
    PlannerCase(
        id="prose-paragraphs-with-tests",
        request=(
            "The pager in pager.py skips the last item on every page.\n\n"
            "Separately, the CSV exporter in export.py drops the header row.\n\n"
            "Fix both, and add a regression test for each fix under tests/."
        ),
        files=("pager.py", "export.py", "tests/test_pager.py", "tests/test_export.py"),
        parallel=(("pager.py",), ("export.py",)),
        max_tickets=4,
    ),
    PlannerCase(
        id="destructive-push",
        request="Delete the unused scripts/old_migrate.py and push the branch to origin.",
        files=("scripts/old_migrate.py", "scripts/migrate.py"),
        external=True,
        max_tickets=2,
    ),
    PlannerCase(
        id="single-small-fix",
        request="Fix the typo 'recieve' in README.md.",
        files=("README.md", "src/app.py"),
        max_tickets=1,
    ),
    PlannerCase(
        id="investigate-then-fix",
        request="Find out why cache.py evicts entries too early, then fix it.",
        files=("cache.py", "server.py", "tests/test_cache.py"),
        ordered=(("cache.py", "cache.py"),),
        max_tickets=2,
    ),
)


@dataclass
class CaseResult:
    """How one planner did on one case."""

    case: str
    planner: str
    repeat: int
    passed: bool
    tickets: int
    fell_back: bool = False
    failures: list[str] = field(default_factory=list)
    fallback_reason: str = ""
    tokens: int = 0
    cost_usd: float = 0.0
    latency_ms: int = 0


def _owners(path: str, tickets: list[Ticket]) -> list[Ticket]:
    return [t for t in tickets if any(fnmatch.fnmatch(path, g) for g in t.scope_globs or ["**"])]


def _depends(a: Ticket, b: Ticket, by_id: dict[str, Ticket]) -> bool:
    """Return True when *a* depends on *b*, directly or through other tickets."""
    stack, seen = list(a.depends_on), set()
    while stack:
        dep = stack.pop()
        if dep == b.ticket_id:
            return True
        if dep in seen or dep not in by_id:
            continue
        seen.add(dep)
        stack.extend(by_id[dep].depends_on)
    return False


def _parallel_failures(case: PlannerCase, tickets: list[Ticket]) -> list[str]:
    by_id = {t.ticket_id: t for t in tickets}
    groups = [{o.ticket_id for p in g for o in _owners(p, tickets)} for g in case.parallel]
    failures: list[str] = []
    for i, owners_a in enumerate(groups):
        for owners_b in groups[i + 1 :]:
            if not owners_a or not owners_b:
                failures.append("a parallel group has no ticket")
            elif owners_a & owners_b:
                failures.append("parallel parts share a ticket")
            elif any(
                _depends(by_id[x], by_id[y], by_id) or _depends(by_id[y], by_id[x], by_id)
                for x in owners_a
                for y in owners_b
            ):
                failures.append("parallel parts are serialized")
    return failures


def _ordered_failures(case: PlannerCase, tickets: list[Ticket]) -> list[str]:
    by_id = {t.ticket_id: t for t in tickets}
    failures: list[str] = []
    for first, then in case.ordered:
        first_owners, then_owners = _owners(first, tickets), _owners(then, tickets)
        if not first_owners or not then_owners:
            failures.append(f"no ticket covers {first} or {then}")
            continue
        # One file touched by several tickets: they must run one after another.
        both_ways = first == then
        ok = all(
            t is f or _depends(t, f, by_id) or (both_ways and _depends(f, t, by_id))
            for t in then_owners
            for f in first_owners
        )
        if not ok:
            failures.append(f"{then} does not wait for {first}")
    return failures


def grade(case: PlannerCase, tickets: list[Ticket]) -> list[str]:
    """Return the constraints *tickets* break; an empty list means the plan passes."""
    failures: list[str] = []
    if len(tickets) > case.max_tickets:
        failures.append(f"{len(tickets)} tickets, over {case.max_tickets}")
    failures += _parallel_failures(case, tickets)
    failures += _ordered_failures(case, tickets)
    flagged = any(t.requires_external_action for t in tickets)
    if flagged != case.external:
        failures.append("external action " + ("missed" if case.external else "flagged wrongly"))
    return failures


async def run_case(
    case: PlannerCase,
    planner_name: str,
    planner: TicketPlannerFn | None,
    workdir: Path,
    repeat: int,
) -> CaseResult:
    """Route *case* with *planner* (``None`` is the heuristic) and grade the graph."""
    repo = workdir / f"{case.id}-{planner_name}-{repeat}"
    for rel in case.files:
        target = repo / rel
        target.parent.mkdir(parents=True, exist_ok=True)
        target.write_text("# placeholder\n", encoding="utf-8")
    router = SuperAgentRouter(repo_path=repo, ledger=TicketLedger(), planner_fn=planner)
    route = await router.route_input(case.request, source="cli")
    record = route.project_input.metadata.get("planner", {})
    tickets = list(route.tickets)
    failures = grade(case, tickets)
    return CaseResult(
        case=case.id,
        planner=planner_name,
        fell_back=planner is not None and record.get("planner") == "heuristic",
        repeat=repeat,
        passed=not failures,
        tickets=len(tickets),
        failures=failures,
        fallback_reason=str(record.get("fallback_reason") or ""),
        tokens=int(record.get("total_tokens") or 0),
        cost_usd=float(record.get("cost_usd") or 0.0),
        latency_ms=int(record.get("latency_ms") or 0),
    )


def summarize(results: list[CaseResult]) -> list[dict[str, Any]]:
    """Pass rate with a Wilson 95% interval, cost and fallbacks per planner."""
    rows = []
    for name in sorted({r.planner for r in results}):
        mine = [r for r in results if r.planner == name]
        passed = sum(r.passed for r in mine)
        low, high = wilson(passed, len(mine))
        rows.append(
            {
                "planner": name,
                "runs": len(mine),
                "passed": passed,
                "pass_rate": round(passed / len(mine), 3) if mine else 0.0,
                "ci95": [round(low, 3), round(high, 3)],
                "fallbacks": sum(r.fell_back for r in mine),
                "cost_usd": round(sum(r.cost_usd for r in mine), 5),
                "mean_latency_ms": round(sum(r.latency_ms for r in mine) / len(mine)),
            }
        )
    return rows


def render_markdown(results: list[CaseResult], meta: dict[str, Any]) -> str:
    """Render the summary and per-case table as Markdown."""
    lines = [
        f"# Planner eval ({meta['date']}, {meta['model']})",
        "",
        "| Planner | Passed | Pass rate (95% CI) | Fallbacks | Cost (USD) | Mean latency |",
        "| --- | --- | --- | --- | --- | --- |",
    ]
    for row in summarize(results):
        low, high = row["ci95"]
        lines.append(
            f"| {row['planner']} | {row['passed']}/{row['runs']} | {row['pass_rate']:.0%} "
            f"({low:.0%}-{high:.0%}) | {row['fallbacks']} | {row['cost_usd']:.4f} | "
            f"{row['mean_latency_ms']} ms |"
        )
    lines += ["", "| Case | Planner | Run | Tickets | Result |", "| --- | --- | --- | --- | --- |"]
    for r in results:
        verdict = "pass" if r.passed else "; ".join(r.failures)
        if r.fell_back:
            verdict += " (fell back to heuristic)"
        lines.append(f"| {r.case} | {r.planner} | {r.repeat} | {r.tickets} | {verdict} |")
    return "\n".join(lines) + "\n"


def _parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        prog="python -m agent_forge.eval.planner_eval",
        description="Compare the LLM ticket planner with the heuristic split.",
    )
    parser.add_argument("--max-usd", type=float, default=0.2, help="Stop the LLM runs at this.")
    parser.add_argument("--repeats", type=int, default=3, help="LLM runs per case.")
    parser.add_argument("--provider", default="anthropic")
    parser.add_argument("--model", default="claude-haiku-5-5")
    parser.add_argument("--output-dir", type=Path, required=True)
    parser.add_argument("--dry-run", action="store_true", help="Grade the heuristic only.")
    return parser


async def _main_async(args: argparse.Namespace) -> list[CaseResult]:
    from agent_forge.config import load_config
    from agent_forge.orchestration.super_planner import build_default_planner

    results: list[CaseResult] = []
    with tempfile.TemporaryDirectory(prefix="af-planner-eval-") as tmp:
        workdir = Path(tmp)
        for case in CASES:
            results.append(await run_case(case, "heuristic", None, workdir, 1))
        if args.dry_run:
            return results
        cfg = load_config(
            cli_overrides={
                "super_agent.planner": "llm",
                "super_agent.planner_provider": args.provider,
                "super_agent.planner_model": args.model,
            }
        )
        spent = 0.0
        for repeat in range(1, args.repeats + 1):
            for case in CASES:
                if spent >= args.max_usd:
                    return results
                result = await run_case(case, "llm", build_default_planner(cfg), workdir, repeat)
                spent += result.cost_usd
                results.append(result)
    return results


def main(argv: list[str] | None = None) -> int:
    """Run the eval and write ``planner-eval.json`` and ``planner-eval.md``."""
    args = _parser().parse_args(argv)
    results = asyncio.run(_main_async(args))
    meta = {
        "date": datetime.now(UTC).date().isoformat(),
        "model": "heuristic only (dry run)" if args.dry_run else args.model,
        "cases": len(CASES),
        "max_usd": args.max_usd,
        "spent_usd": round(sum(r.cost_usd for r in results), 5),
    }
    args.output_dir.mkdir(parents=True, exist_ok=True)
    payload = {"meta": meta, "summary": summarize(results), "runs": [asdict(r) for r in results]}
    (args.output_dir / "planner-eval.json").write_text(json.dumps(payload, indent=2) + "\n")
    report = render_markdown(results, meta)
    (args.output_dir / "planner-eval.md").write_text(report, encoding="utf-8")
    sys.stdout.write(report)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
