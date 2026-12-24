#!/usr/bin/env python3
"""Run the small live qualification suite for one model profile under a hard spend cap.

The suite has two parts:

1. The in-repo smoke corpus (``agent-forge models benchmark --suite smoke``).
2. A pinned Terminal-Bench 2.0 smoke subset through the Harbor adapter.

Both parts share one spend ledger (``plugins.harbor_adapter.budget``). The
corpus reserves its worst case up front from its token cap, then settles with
its reported cost; each Harbor trial reserves its own cap. When the ledger is
spent, the remaining trials do not start.

The script writes ``summary.json`` and ``summary.md`` to ``--out-dir`` and
compares the verified rates with ``--baseline``. Exit codes: 0 pass,
3 regression beyond ``--threshold``, other non-zero on errors.

Usage::

    python scripts/live_qualification.py --profile anthropic-haiku55 \\
        --tb-dir /path/to/terminal-bench-2 --tb-task fix-git --tb-task prove-plus-comm \\
        --spend-cap-usd 0.50 --out-dir live-qual
"""

from __future__ import annotations

import argparse
import datetime as dt
import json
import os
import subprocess
import sys
from pathlib import Path
from typing import Any

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))

from agent_forge.config import load_config  # noqa: E402
from agent_forge.llm.base import TokenUsage  # noqa: E402
from agent_forge.llm.qualification import resolve_model_profile  # noqa: E402
from agent_forge.observability.cost import _estimate_cost  # noqa: E402
from plugins.harbor_adapter.budget import SpendCapReachedError, SpendLedger  # noqa: E402

SMOKE_TASKS = 4
"""Tasks in the in-repo smoke suite; used to bound the corpus reservation."""


def _git_commit() -> str:
    res = subprocess.run(  # noqa: S603
        ["git", "-C", str(ROOT), "rev-parse", "HEAD"],  # noqa: S607
        capture_output=True,
        text=True,
        check=False,
    )
    return res.stdout.strip() or "unknown"


def corpus_worst_case_usd(model: str, max_tokens: int, attempts: int) -> float:
    """Price every smoke attempt as if it spent its whole token cap on output."""
    usage = TokenUsage(prompt_tokens=0, completion_tokens=max_tokens, total_tokens=max_tokens)
    return _estimate_cost(usage, model) * SMOKE_TASKS * attempts


def run_corpus(args: argparse.Namespace, ledger: SpendLedger, model: str) -> dict[str, Any]:
    """Run the in-repo smoke corpus and settle its cost on the ledger."""
    worst = corpus_worst_case_usd(model, args.corpus_max_tokens, 1)
    try:
        reservation = ledger.reserve(worst, label=f"corpus:{args.profile}")
    except SpendCapReachedError as exc:
        return {"status": "skipped", "reason": str(exc)}
    if reservation.granted_usd + 1e-9 < worst:
        ledger.settle(reservation, 0.0)
        return {"status": "skipped", "reason": "not enough budget left for the corpus"}
    out = args.out_dir / "corpus.json"
    cmd = [
        sys.executable,
        "-m",
        "agent_forge.cli",
        "models",
        "benchmark",
        "--profile",
        args.profile,
        "--suite",
        "smoke",
        "--attempts",
        "1",
        "--max-tokens",
        str(args.corpus_max_tokens),
        "--output-json",
        str(out),
    ]
    if args.sandbox_backend:
        cmd += ["--sandbox-backend", args.sandbox_backend]
    proc = subprocess.run(cmd, cwd=ROOT, check=False)  # noqa: S603
    if not out.is_file():
        # Keep the full reservation: the cost is unknown.
        return {"status": "error", "reason": f"benchmark exited {proc.returncode}"}
    report = json.loads(out.read_text())
    prof = next((p for p in report["profiles"] if p["profile"] == args.profile), None)
    if prof is None:
        return {"status": "error", "reason": "profile missing from report"}
    ledger.settle(reservation, float(prof.get("total_cost_usd") or 0.0))
    return {
        "status": prof["status"],
        "attempts": prof["attempts"],
        "verified": prof["verified_fixes"],
        "verified_rate": prof["verified_rate"],
        "cost_usd": prof.get("total_cost_usd") or 0.0,
    }


def run_terminal_bench(args: argparse.Namespace) -> dict[str, Any]:
    """Run the pinned Terminal-Bench subset through Harbor with the shared ledger."""
    if not args.tb_task:
        return {"status": "skipped", "reason": "no Terminal-Bench tasks selected"}
    tasks_dir = args.out_dir / "tb-tasks"
    tasks_dir.mkdir(parents=True, exist_ok=True)
    for task in args.tb_task:
        link = tasks_dir / task
        if not link.exists():
            link.symlink_to((args.tb_dir / task).resolve())
    job = "tb-smoke"
    cmd = [
        "harbor",
        "run",
        "-p",
        str(tasks_dir),
        "--agent",
        args.harbor_agent,
        "--model",
        args.profile,
        "--ak",
        f"max_cost_usd={args.tb_trial_cap_usd}",
        "--ak",
        f"spend_ledger={args.ledger}",
        "--ak",
        f"spend_cap_usd={args.spend_cap_usd}",
        "-n",
        "1",
        "-o",
        str(args.out_dir / "jobs"),
        "--job-name",
        job,
        "-y",
    ]
    env = {
        **os.environ,
        "PYTHONPATH": os.pathsep.join(filter(None, [str(ROOT), os.environ.get("PYTHONPATH")])),
    }
    subprocess.run(cmd, cwd=ROOT, env=env, check=False)  # noqa: S603
    rewards: dict[str, float | None] = {}
    cost = 0.0
    for trial in sorted((args.out_dir / "jobs" / job).glob("*/")):
        name = trial.name.rsplit("__", 1)[0]
        reward_file = trial / "verifier" / "reward.txt"
        rewards[name] = float(reward_file.read_text().strip()) if reward_file.is_file() else None
        result = trial / "agent" / "agent-forge-result.json"
        if result.is_file():
            cost += float(json.loads(result.read_text()).get("cost_usd") or 0.0)
    passed = sum(1 for r in rewards.values() if r and r >= 1.0)
    return {
        "status": "completed" if rewards else "error",
        "tasks": len(args.tb_task),
        "passed": passed,
        "pass_rate": passed / len(args.tb_task),
        "rewards": rewards,
        "cost_usd": round(cost, 6),
    }


def compare(summary: dict[str, Any], baseline: dict[str, Any], threshold: float) -> list[str]:
    """Return a line per metric whose drop from the baseline exceeds *threshold*."""
    base = baseline.get(summary["profile"], {})
    drops = []
    for key, value in (
        ("corpus_verified_rate", summary["corpus"].get("verified_rate")),
        ("tb_pass_rate", summary["terminal_bench"].get("pass_rate")),
    ):
        ref = base.get(key)
        if ref is not None and value is not None and ref - value > threshold:
            drops.append(f"{key}: {value:.2f} vs baseline {ref:.2f}")
    return drops


def to_markdown(summary: dict[str, Any]) -> str:
    """Render one summary as a short Markdown table."""
    corpus, tb = summary["corpus"], summary["terminal_bench"]
    lines = [
        f"### Live qualification: `{summary['profile']}`",
        "",
        "| Part | Result | Cost |",
        "| --- | --- | --- |",
        f"| In-repo smoke corpus | {corpus.get('verified', corpus.get('status'))}"
        f"/{corpus.get('attempts', '-')} verified | ${corpus.get('cost_usd', 0):.4f} |",
        f"| Terminal-Bench 2.0 smoke | {tb.get('passed', tb.get('status'))}"
        f"/{tb.get('tasks', '-')} passed | ${tb.get('cost_usd', 0):.4f} |",
        "",
        f"Ledger total: ${summary['ledger_committed_usd']:.4f} of ${summary['spend_cap_usd']:.2f}.",
    ]
    if summary["regressions"]:
        lines += ["", "**Regression:** " + "; ".join(summary["regressions"])]
    return "\n".join(lines) + "\n"


def main(argv: list[str] | None = None) -> int:
    """Run the suite and return the process exit code."""
    parser = argparse.ArgumentParser(description=__doc__.split("\n\n")[0])
    parser.add_argument("--profile", required=True)
    parser.add_argument("--spend-cap-usd", type=float, required=True)
    parser.add_argument("--out-dir", type=Path, required=True)
    parser.add_argument("--ledger", type=Path, help="Defaults to <out-dir>/ledger.json.")
    parser.add_argument("--tb-dir", type=Path, help="Terminal-Bench 2.0 checkout.")
    parser.add_argument("--tb-task", action="append", default=[])
    parser.add_argument("--tb-trial-cap-usd", type=float, default=0.10)
    parser.add_argument("--corpus-max-tokens", type=int, default=60_000)
    parser.add_argument("--skip-corpus", action="store_true")
    parser.add_argument("--sandbox-backend")
    parser.add_argument(
        "--harbor-agent", default="plugins.harbor_adapter.agent:AgentForgeHarborAgent"
    )
    parser.add_argument("--baseline", type=Path)
    parser.add_argument("--threshold", type=float, default=0.25)
    args = parser.parse_args(argv)

    args.out_dir.mkdir(parents=True, exist_ok=True)
    args.ledger = (args.ledger or args.out_dir / "ledger.json").resolve()
    if args.tb_task and not args.tb_dir:
        parser.error("--tb-task needs --tb-dir")
    ledger = SpendLedger(args.ledger, args.spend_cap_usd)
    model = resolve_model_profile(load_config(), args.profile).model

    corpus = {"status": "skipped", "reason": "--skip-corpus"}
    if not args.skip_corpus:
        corpus = run_corpus(args, ledger, model)
    summary: dict[str, Any] = {
        "date": dt.datetime.now(dt.UTC).strftime("%Y-%m-%d"),
        "harness_commit": _git_commit(),
        "profile": args.profile,
        "model_id": model,
        "spend_cap_usd": args.spend_cap_usd,
        "corpus": corpus,
        "terminal_bench": run_terminal_bench(args),
    }
    summary["ledger_committed_usd"] = round(ledger.committed_usd(), 6)
    baseline = json.loads(args.baseline.read_text()) if args.baseline else {}
    summary["regressions"] = compare(summary, baseline, args.threshold)
    (args.out_dir / "summary.json").write_text(json.dumps(summary, indent=2) + "\n")
    (args.out_dir / "summary.md").write_text(to_markdown(summary))
    print(to_markdown(summary))
    return 3 if summary["regressions"] else 0


if __name__ == "__main__":
    raise SystemExit(main())
