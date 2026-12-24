"""Measure harness changes against the default on the benchmark corpus (#507, #508).

Each variant changes one thing: the tool set or a prompt rule. Every variant
runs the same tasks, attempts and limits, so verified rate, cost and steps
compare directly. The run stops starting new variants once the spend cap is
reached.

Usage::

    python -m agent_forge.eval.harness_ablation --model claude-haiku-5-5 \\
        --provider anthropic --attempts 3 --max-usd 2 --output-dir /tmp/ablation

An effort sweep names its levels::

    python -m agent_forge.eval.harness_ablation --model claude-sonnet-5-6 \\
        --variant effort_low --variant effort_medium --variant effort_high
"""

from __future__ import annotations

import argparse
import asyncio
import json
import math
import statistics
from typing import TYPE_CHECKING, Any

from agent_forge.eval.benchmark import DEFAULT_VARIANT, HarnessVariant, run_benchmark

if TYPE_CHECKING:
    from agent_forge.config import ForgeConfig
    from agent_forge.eval.benchmark import BenchmarkReport

VARIANTS: dict[str, HarnessVariant] = {
    "default": DEFAULT_VARIANT,
    "trimmed_tools": HarnessVariant(
        name="trimmed_tools",
        drop_tools=frozenset({"apply_patch", "list_directory", "search_codebase"}),
    ),
    "no_verify_rule": HarnessVariant(name="no_verify_rule", verify_rule=False),
    "no_guidelines": HarnessVariant(name="no_guidelines", guidelines=False),
    **{
        f"effort_{level}": HarnessVariant(name=f"effort_{level}", reasoning_effort=level)
        for level in ("low", "medium", "high", "xhigh")
    },
}
"""The variants of issues #507 (tools) and #508 (verify rule), the shared
guidelines, and an effort sweep.

``effort_*`` sends that effort level on every model call. ``default`` sends
none, so the model runs at its own default (``high`` on Fable, ``medium`` on Sonnet and Opus 5.6).
"""

DEFAULT_VARIANTS = ("default", "trimmed_tools", "no_verify_rule")
"""Variants run when ``--variant`` is not given."""

_PROFILE = "ablation"


def wilson_interval(successes: int, total: int, z: float = 1.96) -> tuple[float, float]:
    """95% Wilson score interval for a success rate."""
    if total == 0:
        return 0.0, 0.0
    p = successes / total
    denom = 1 + z * z / total
    centre = (p + z * z / (2 * total)) / denom
    half = z * math.sqrt(p * (1 - p) / total + z * z / (4 * total * total)) / denom
    return max(0.0, centre - half), min(1.0, centre + half)


def summarize(name: str, report: BenchmarkReport) -> dict[str, Any]:
    """One table row for a variant's report."""
    results = [r for profile in report.profiles for r in profile.results]
    verified = sum(1 for r in results if r.verified)
    low, high = wilson_interval(verified, len(results))
    return {
        "variant": name,
        "runs": len(results),
        "verified": verified,
        "ci_low": round(low, 3),
        "ci_high": round(high, 3),
        "mean_cost_usd": round(statistics.fmean(r.estimated_cost_usd for r in results), 6)
        if results
        else 0.0,
        "total_cost_usd": round(sum(r.estimated_cost_usd for r in results), 6),
        "mean_tokens": round(statistics.fmean(r.total_tokens for r in results)) if results else 0,
        "mean_steps": round(statistics.fmean(r.iterations for r in results), 2) if results else 0,
        "mean_tool_calls": round(statistics.fmean(r.tool_calls for r in results), 2)
        if results
        else 0,
        "tool_errors": sum(r.tool_errors for r in results),
        "mean_latency_seconds": round(statistics.fmean(r.latency_seconds for r in results), 1)
        if results
        else 0.0,
        "failed_tasks": sorted({r.task_id for r in results if not r.verified}),
    }


def render_markdown(rows: list[dict[str, Any]], meta: dict[str, Any]) -> str:
    """The results table as Markdown."""
    lines = [
        f"Model `{meta['model']}`, {meta['tasks']} tasks x {meta['attempts']} attempts, "
        f"max {meta['max_iterations']} steps, cap ${meta['max_usd']:.2f}, "
        f"spent ${meta['spent_usd']:.4f}.",
        "",
        "| Variant | Runs | Verified | 95% CI | Mean cost | Mean tokens | Mean steps "
        "| Tool calls | Tool errors | Failed tasks |",
        "| --- | --- | --- | --- | --- | --- | --- | --- | --- | --- |",
    ]
    for r in rows:
        rate = r["verified"] / r["runs"] if r["runs"] else 0.0
        lines.append(
            f"| `{r['variant']}` | {r['runs']} | {r['verified']} ({rate:.0%}) "
            f"| {r['ci_low']:.0%} to {r['ci_high']:.0%} | ${r['mean_cost_usd']:.4f} "
            f"| {r['mean_tokens']:,} | {r['mean_steps']} | {r['mean_tool_calls']} "
            f"| {r['tool_errors']} | {', '.join(r['failed_tasks']) or 'none'} |"
        )
    return "\n".join(lines) + "\n"


def _config(provider: str, model: str) -> ForgeConfig:
    from agent_forge.config import ModelProfileSettings, load_config

    cfg = load_config()
    cfg.model_profiles[_PROFILE] = ModelProfileSettings(provider=provider, model=model)
    return cfg


async def run_ablation(args: argparse.Namespace) -> tuple[list[dict[str, Any]], float]:
    """Run each chosen variant in turn until the cap is reached."""
    cfg = _config(args.provider, args.model)
    rows: list[dict[str, Any]] = []
    spent = 0.0
    for name in args.variants:
        if spent >= args.max_usd:
            print(f"cap reached (${spent:.4f}); skipping {name}")
            continue
        report = await run_benchmark(
            cfg,
            profile_names=[_PROFILE],
            task_ids=args.tasks or None,
            suite=None if args.tasks else args.suite,
            attempts=args.attempts,
            max_iterations=args.max_iterations,
            max_tokens_per_run=args.max_tokens,
            timeout_seconds=args.timeout,
            max_concurrency=args.concurrency,
            variant=VARIANTS[name],
        )
        row = summarize(name, report)
        spent += row["total_cost_usd"]
        rows.append(row)
        if args.output_dir is not None:
            args.output_dir.mkdir(parents=True, exist_ok=True)
            (args.output_dir / f"{name}.json").write_text(report.model_dump_json(indent=2))
        print(json.dumps(row))
    return rows, spent


def _parser() -> argparse.ArgumentParser:
    from pathlib import Path

    parser = argparse.ArgumentParser(prog="python -m agent_forge.eval.harness_ablation")
    parser.add_argument("--provider", default="anthropic")
    parser.add_argument("--model", default="claude-haiku-5-5")
    parser.add_argument("--suite", choices=("smoke", "full"), default=None)
    parser.add_argument("--task", dest="tasks", action="append", default=[])
    parser.add_argument("--attempts", type=int, default=3)
    parser.add_argument("--max-iterations", type=int, default=15)
    parser.add_argument("--max-tokens", type=int, default=150_000)
    parser.add_argument("--timeout", type=int, default=300)
    parser.add_argument("--concurrency", type=int, default=2)
    parser.add_argument("--max-usd", type=float, default=2.0)
    parser.add_argument("--variant", dest="variants", action="append", choices=list(VARIANTS))
    parser.add_argument("--output-dir", type=Path, default=None)
    return parser


def main(argv: list[str] | None = None) -> int:
    """Run the ablation and write ``ablation.md`` and ``ablation.json``."""
    args = _parser().parse_args(argv)
    args.variants = args.variants or list(DEFAULT_VARIANTS)
    rows, spent = asyncio.run(run_ablation(args))
    meta = {
        "model": args.model,
        "tasks": rows[0]["runs"] // max(1, args.attempts) if rows else 0,
        "attempts": args.attempts,
        "max_iterations": args.max_iterations,
        "max_usd": args.max_usd,
        "spent_usd": spent,
    }
    markdown = render_markdown(rows, meta)
    print(markdown)
    if args.output_dir is not None:
        (args.output_dir / "ablation.md").write_text(markdown)
        (args.output_dir / "ablation.json").write_text(
            json.dumps({"meta": meta, "rows": rows}, indent=2)
        )
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
