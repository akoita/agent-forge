"""Single session, single session with subagents, and Super-Agent, live (issue #301).

Each configuration runs the same task through the product's own command, on a
fresh copy of the task repository, with the same model and token budget:

- ``single``: ``agent-forge run --no-subagents``.
- ``subagents``: ``agent-forge run --subagents``; the agent decides whether to
  delegate, and the count of ``spawn_subagent`` calls is recorded.
- ``super_agent``: ``agent-forge super run --auto-integrate`` with the task's
  verify command: the planner splits the request, workers run in worktrees,
  each patch is checked independently and verified tickets merge.

The result is then checked with the task's hidden tests in an offline sandbox.
The eval reports verified completion (Wilson 95% interval), cost, wall time,
merge conflicts and human interruptions (Super-Agent inbox items).

Run it with ``python -m agent_forge.eval.orchestration_eval --max-usd 1
--output-dir out``. ``--dry-run`` replaces the model with the known-good fix
and spends nothing.
"""

from __future__ import annotations

import argparse
import asyncio
import json
import math
import os
import statistics
import subprocess
import sys
import tempfile
import time
from dataclasses import asdict, dataclass, field
from datetime import UTC, datetime
from pathlib import Path
from typing import TYPE_CHECKING, Any

from agent_forge.eval.benchmark import materialize_task_repo
from agent_forge.eval.corpus import resolve_tasks
from agent_forge.eval.multipart_corpus import MULTIPART_TASKS
from agent_forge.eval.swarm_eval import sandboxed_hidden_check, wilson
from agent_forge.host_programs import program_path

if TYPE_CHECKING:
    from collections.abc import Awaitable, Callable

    from agent_forge.eval.corpus import BenchmarkTask

    HiddenCheck = Callable[[Path, BenchmarkTask, str], Awaitable[bool]]
    Exec = Callable[[list[str], dict[str, str], Path], Awaitable[tuple[int, str, str]]]

CONFIGS: tuple[str, ...] = ("single", "subagents", "super_agent")
_TIMEOUT_SECONDS = 900.0
_TOKEN_BUDGET = 1_000_000
"""Same total token budget for every configuration: one run, or the whole Super-Agent input."""


@dataclass
class OrchestrationResult:
    """One configuration on one task, one repeat."""

    task: str
    config: str
    repeat: int
    multipart: bool
    verified: bool = False
    cost_usd: float = 0.0
    tokens: int = 0
    seconds: float = 0.0
    tickets: int = 0
    conflicts: int = 0
    """Super-Agent tickets that hit a merge conflict."""
    interruptions: int = 0
    """Times the run stopped for a person: Super-Agent inbox items, or a paused run."""
    delegations: int = 0
    """``spawn_subagent`` calls (subagents configuration)."""
    detail: str = ""
    skipped: bool = False
    extra: dict[str, Any] = field(default_factory=dict)


def _git(repo: Path, *args: str) -> str:
    return subprocess.run(  # noqa: S603 — fixed git arguments
        [program_path("git"), *args],
        cwd=repo,
        check=True,
        capture_output=True,
        text=True,
        timeout=60,
    ).stdout.strip()


def _price(model: str, prompt: int, completion: int) -> float:
    from agent_forge.observability.cost import lookup_model_pricing

    pricing = lookup_model_pricing(model)
    if pricing is None:
        return 0.0
    return float(
        prompt * pricing["input_cost_per_token"] + completion * pricing["output_cost_per_token"]
    )


async def _exec(cmd: list[str], env: dict[str, str], cwd: Path) -> tuple[int, str, str]:
    proc = await asyncio.create_subprocess_exec(
        *cmd,
        cwd=str(cwd),
        env=env,
        stdout=asyncio.subprocess.PIPE,
        stderr=asyncio.subprocess.PIPE,
    )
    try:
        out, err = await asyncio.wait_for(proc.communicate(), timeout=_TIMEOUT_SECONDS)
    except TimeoutError:
        proc.kill()
        await proc.wait()
        return 124, "", f"Timed out after {_TIMEOUT_SECONDS:.0f}s"
    return proc.returncode or 0, out.decode(errors="replace"), err.decode(errors="replace")


def _delegations(run_id: str) -> int:
    """``spawn_subagent`` calls the run asked for, from its journal."""
    path = Path.home() / ".agent-forge" / "runs" / run_id / "journal.jsonl"
    count = 0
    try:
        lines = path.read_text(encoding="utf-8").splitlines()
    except OSError:
        return 0
    for line in lines:
        try:
            entry = json.loads(line)
        except ValueError:
            continue
        data = entry.get("data") or {}
        if entry.get("kind") == "action_requested" and data.get("tool_name") == "spawn_subagent":
            count += 1
    return count


@dataclass
class OrchestrationEval:
    """Runs the configurations on tasks under one total spend cap."""

    workdir: Path
    max_usd: float
    provider: str
    model: str
    sandbox_backend: str = "docker"
    max_iterations: int = 30
    check: HiddenCheck = sandboxed_hidden_check
    exec_fn: Exec = _exec
    spent: float = 0.0
    results: list[OrchestrationResult] = field(default_factory=list)

    def _env(self) -> dict[str, str]:
        env = dict(os.environ)
        env.update(
            {
                "AGENT_FORGE_SANDBOX_BACKEND": self.sandbox_backend,
                "AGENT_FORGE_AGENT_MAX_TOKENS_PER_RUN": str(_TOKEN_BUDGET),
                "AGENT_FORGE_SUPER_AGENT_MAX_TOTAL_TOKENS": str(_TOKEN_BUDGET),
            }
        )
        return env

    def _cli(self, *args: str) -> list[str]:
        return [sys.executable, "-m", "agent_forge.cli", *args]

    async def run(
        self, tasks: list[BenchmarkTask], configs: list[str], repeats: int
    ) -> list[OrchestrationResult]:
        """Run every configuration on every task, *repeats* times, interleaved."""
        multipart = {t.id for t in MULTIPART_TASKS}
        for repeat in range(1, repeats + 1):
            for task in tasks:
                for config in configs:
                    result = OrchestrationResult(
                        task=task.id, config=config, repeat=repeat, multipart=task.id in multipart
                    )
                    if self.spent >= self.max_usd:
                        result.skipped, result.detail = True, "Total spend cap reached."
                    else:
                        await self._one(task, result)
                        self.spent += result.cost_usd
                    self.results.append(result)
        return self.results

    async def _one(self, task: BenchmarkTask, result: OrchestrationResult) -> None:
        repo = materialize_task_repo(
            task, self.workdir / f"{task.id}__{result.config}__{result.repeat}"
        )
        started = time.monotonic()
        try:
            if result.config == "super_agent":
                await self._super_agent(task, repo, result)
            else:
                await self._single(task, repo, result, subagents=result.config == "subagents")
        except Exception as exc:  # noqa: BLE001 — one broken run must not stop the eval
            result.detail = f"Error: {exc}"
        finally:
            result.seconds = round(time.monotonic() - started, 1)

    async def _single(
        self, task: BenchmarkTask, repo: Path, result: OrchestrationResult, *, subagents: bool
    ) -> None:
        cmd = self._cli(
            "run",
            "--task",
            task.prompt,
            "--repo",
            str(repo),
            "--provider",
            self.provider,
            "--model",
            self.model,
            "--max-iterations",
            str(self.max_iterations),
            "--subagents" if subagents else "--no-subagents",
            "--output-format",
            "json",
        )
        code, out, err = await self.exec_fn(cmd, self._env(), repo)
        data = _last_json(out)
        if data is None:
            result.detail = f"exit {code}: {(err.strip().splitlines() or [''])[-1][:160]}"
            return
        usage = data.get("total_tokens") or {}
        result.tokens = int(usage.get("total_tokens") or 0)
        result.cost_usd = _price(
            self.model,
            int(usage.get("prompt_tokens") or 0),
            int(usage.get("completion_tokens") or 0),
        )
        state = str(data.get("state") or "")
        result.interruptions = 1 if state in {"paused", "awaiting_approval"} else 0
        result.delegations = _delegations(str(data.get("run_id") or ""))
        result.detail = state + (f": {data['error']}" if data.get("error") else "")
        _git(repo, "add", "-A")
        _git(repo, "-c", "user.name=eval", "-c", "user.email=eval@local",
             "commit", "-q", "--allow-empty", "-m", "run result")  # fmt: skip
        result.verified = await self.check(repo, task, "HEAD")

    async def _super_agent(
        self, task: BenchmarkTask, repo: Path, result: OrchestrationResult
    ) -> None:
        cmd = self._cli(
            "super",
            "run",
            task.prompt,
            "--repo",
            str(repo),
            "--ledger-dir",
            str(repo.parent / f"{repo.name}.ledger"),
            "--verify-command",
            task.verify_command,
            "--auto-integrate",
            "--provider",
            self.provider,
            "--model",
            self.model,
            "--output-format",
            "json",
        )
        code, out, err = await self.exec_fn(cmd, self._env(), repo)
        data = _last_json(out)
        if data is None:
            result.detail = f"exit {code}: {(err.strip().splitlines() or [''])[-1][:160]}"
            return
        tickets = data.get("tickets") or []
        prompt = completion = 0
        cost = 0.0
        for ticket in tickets:
            meta = ticket.get("metadata") or {}
            prompt += int(meta.get("usage_prompt_tokens") or 0)
            completion += int(meta.get("usage_completion_tokens") or 0)
            cost += float(meta.get("usage_cost_usd") or 0.0)
        planner = data.get("planner") or {}
        prompt += int(planner.get("prompt_tokens") or 0)
        completion += int(planner.get("completion_tokens") or 0)
        cost += float(planner.get("cost_usd") or 0.0)
        result.tokens = prompt + completion
        result.cost_usd = cost or _price(self.model, prompt, completion)
        result.tickets = len(tickets)
        result.conflicts = sum(
            1 for t in tickets if (t.get("metadata") or {}).get("conflict_files")
        )
        result.interruptions = len(data.get("inbox") or [])
        states = [str(t.get("state")) for t in tickets]
        result.detail = ", ".join(f"{s} x{states.count(s)}" for s in sorted(set(states)))
        whole = data.get("input_check") or {}
        result.extra = {
            "planner": planner.get("planner", ""),
            "states": states,
            "split_merged": planner.get("split_merged", 0),
            "input_check": whole.get("passed"),
        }
        result.verified = await self.check(repo, task, "HEAD")


def _last_json(out: str) -> dict[str, Any] | None:
    start = out.find("{")
    if start < 0:
        return None
    try:
        data = json.loads(out[start:])
    except ValueError:
        return None
    return data if isinstance(data, dict) else None


# -- the report ----------------------------------------------------------------


def _mean_ci(values: list[float]) -> tuple[float, float, float]:
    """Mean and a normal-approximation 95% interval."""
    if not values:
        return 0.0, 0.0, 0.0
    mean = statistics.fmean(values)
    if len(values) < 2:
        return mean, mean, mean
    half = 1.96 * statistics.stdev(values) / math.sqrt(len(values))
    return mean, max(0.0, mean - half), mean + half


def summarize(
    results: list[OrchestrationResult], *, multipart: bool | None = None
) -> list[dict[str, Any]]:
    """One row per configuration; *multipart* filters to multi-part or single-part tasks."""
    rows: list[dict[str, Any]] = []
    for config in CONFIGS:
        runs = [
            r
            for r in results
            if r.config == config
            and not r.skipped
            and (multipart is None or r.multipart == multipart)
        ]
        if not runs:
            continue
        ok = sum(r.verified for r in runs)
        low, high = wilson(ok, len(runs))
        cost, cost_lo, cost_hi = _mean_ci([r.cost_usd for r in runs])
        secs, secs_lo, secs_hi = _mean_ci([r.seconds for r in runs])
        tickets = sum(r.tickets for r in runs)
        conflicts = sum(r.conflicts for r in runs)
        c_low, c_high = wilson(conflicts, tickets)
        interrupted = sum(1 for r in runs if r.interruptions)
        i_low, i_high = wilson(interrupted, len(runs))
        rows.append(
            {
                "config": config,
                "runs": len(runs),
                "verified": ok,
                "rate": ok / len(runs),
                "ci95": [round(low, 3), round(high, 3)],
                "mean_cost_usd": round(cost, 5),
                "cost_ci95": [round(cost_lo, 5), round(cost_hi, 5)],
                "mean_seconds": round(secs, 1),
                "seconds_ci95": [round(secs_lo, 1), round(secs_hi, 1)],
                "tickets": tickets,
                "conflicts": conflicts,
                "conflict_rate_ci95": [round(c_low, 3), round(c_high, 3)] if tickets else [],
                "interruptions": sum(r.interruptions for r in runs),
                "runs_interrupted": interrupted,
                "interrupted_ci95": [round(i_low, 3), round(i_high, 3)],
                "delegations": sum(r.delegations for r in runs),
                "total_cost_usd": round(sum(r.cost_usd for r in runs), 5),
            }
        )
    return rows


def _table(rows: list[dict[str, Any]]) -> list[str]:
    lines = [
        "| Config | Runs | Verified (95% CI) | Mean cost (95% CI) | Mean time (95% CI) "
        "| Conflicts / tickets | Runs interrupted (95% CI) | Delegations |",
        "| --- | --- | --- | --- | --- | --- | --- | --- |",
    ]
    for row in rows:
        tickets = f"{row['conflicts']}/{row['tickets']}" if row["tickets"] else "-"
        lines.append(
            f"| `{row['config']}` | {row['runs']} | {row['verified']} ({row['rate']:.0%}; "
            f"{row['ci95'][0]:.0%} to {row['ci95'][1]:.0%}) | ${row['mean_cost_usd']:.4f} "
            f"(${row['cost_ci95'][0]:.4f} to ${row['cost_ci95'][1]:.4f}) | "
            f"{row['mean_seconds']:.0f} s ({row['seconds_ci95'][0]:.0f} to "
            f"{row['seconds_ci95'][1]:.0f}) | {tickets} | {row['runs_interrupted']} "
            f"({row['interrupted_ci95'][0]:.0%} to {row['interrupted_ci95'][1]:.0%}) | "
            f"{row['delegations']} |"
        )
    return lines


def render_markdown(results: list[OrchestrationResult], meta: dict[str, Any]) -> str:
    """The report as Markdown: settings, summary tables, then every run."""
    lines = [
        f"# Orchestration comparison, {meta['date']}",
        "",
        f"Model `{meta['model']}`, {meta['tasks']} tasks x {meta['repeats']} repeats, "
        f"cap ${meta['max_usd']:.2f}, spent ${meta['spent_usd']:.4f}. "
        "Verified means the hidden tests pass in the sandbox.",
        "",
        "## All tasks",
        "",
        *_table(summarize(results)),
        "",
        "## Multi-part tasks",
        "",
        *_table(summarize(results, multipart=True)),
        "",
        "## Single-part tasks",
        "",
        *_table(summarize(results, multipart=False)),
        "",
        "## Runs",
        "",
        "| Task | Config | Repeat | Verified | Cost | Time | Tickets | Detail |",
        "| --- | --- | --- | --- | --- | --- | --- | --- |",
    ]
    for r in results:
        mark = "skipped" if r.skipped else ("yes" if r.verified else "no")
        detail = r.detail.replace("|", "/").replace("\n", " ")[:120]
        lines.append(
            f"| {r.task} | `{r.config}` | {r.repeat} | {mark} | ${r.cost_usd:.4f} | "
            f"{r.seconds:.0f} s | {r.tickets or '-'} | {detail} |"
        )
    return "\n".join(lines) + "\n"


# -- dry run -------------------------------------------------------------------


def scripted_exec(tasks: list[BenchmarkTask]) -> Exec:
    """An ``exec_fn`` that writes each task's known-good files instead of running a model."""
    by_prompt = {t.prompt: t for t in tasks}

    async def _fake(cmd: list[str], env: dict[str, str], cwd: Path) -> tuple[int, str, str]:
        del env
        task = next((t for p, t in by_prompt.items() if p in cmd), None)
        if task is None:
            return 1, "", "unknown task"
        for rel, content in task.known_good_files.items():
            (cwd / rel).write_text(content, encoding="utf-8")
        if "super" in cmd:
            _git(cwd, "add", "-A")
            _git(cwd, "-c", "user.name=eval", "-c", "user.email=eval@local",
                 "commit", "-q", "-m", "scripted ticket")  # fmt: skip
            ticket = {"state": "integrated", "metadata": {"usage_cost_usd": 0.0}}
            return 0, json.dumps({"tickets": [ticket], "inbox": []}), ""
        usage = {"prompt_tokens": 0, "completion_tokens": 0, "total_tokens": 0}
        return 0, json.dumps({"run_id": "", "state": "completed", "total_tokens": usage}), ""

    return _fake


async def _host_check(repo: Path, task: BenchmarkTask, revision: str) -> bool:
    """Dry-run check on the host: hidden tests at *revision*, no sandbox."""
    with tempfile.TemporaryDirectory(prefix="af-orch-check-") as tmp:
        work = Path(tmp) / "check"
        _git(repo, "worktree", "add", "--detach", str(work), revision)
        try:
            for rel, content in task.hidden_tests.items():
                (work / rel).parent.mkdir(parents=True, exist_ok=True)
                (work / rel).write_text(content, encoding="utf-8")
            proc = subprocess.run(  # noqa: S603 — the task's fixed verify command
                task.verify_command.split(),
                cwd=work,
                capture_output=True,
                timeout=120,
                check=False,
            )
            return proc.returncode == 0
        finally:
            _git(repo, "worktree", "remove", "--force", str(work))


# -- command line --------------------------------------------------------------


def _parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        prog="python -m agent_forge.eval.orchestration_eval",
        description="Compare a single session, subagents and the Super-Agent on live models.",
    )
    parser.add_argument("--max-usd", type=float, required=True, help="Total spend cap.")
    parser.add_argument("--suite", choices=("smoke", "full"), default="smoke")
    parser.add_argument("--task", dest="tasks", action="append", default=[])
    parser.add_argument("--config", dest="configs", action="append", choices=CONFIGS, default=[])
    parser.add_argument("--repeats", type=int, default=2)
    parser.add_argument("--max-iterations", type=int, default=30)
    parser.add_argument("--sandbox-backend", default="docker")
    parser.add_argument("--provider", default="anthropic")
    parser.add_argument("--model", default="claude-haiku-5-5")
    parser.add_argument("--output-dir", type=Path, required=True)
    parser.add_argument("--dry-run", action="store_true", help="Known-good fixes; no model calls.")
    return parser


def _select_tasks(ids: list[str], suite: str) -> list[BenchmarkTask]:
    multipart = {t.id: t for t in MULTIPART_TASKS}
    corpus_ids = [t for t in ids if t not in multipart]
    tasks: list[BenchmarkTask] = []
    if not ids or corpus_ids:
        tasks += resolve_tasks(corpus_ids or None, suite=suite)  # type: ignore[arg-type]
    tasks += [t for t in MULTIPART_TASKS if not ids or t.id in ids]
    return tasks


def main(argv: list[str] | None = None) -> int:
    """Run the eval and write ``orchestration-eval.json`` and ``.md`` to the output folder."""
    args = _parser().parse_args(argv)
    tasks = _select_tasks(args.tasks, args.suite)
    configs = list(args.configs or CONFIGS)
    with tempfile.TemporaryDirectory(prefix="af-orch-eval-") as tmp:
        runner = OrchestrationEval(
            workdir=Path(tmp),
            max_usd=args.max_usd,
            provider=args.provider,
            model=args.model,
            sandbox_backend=args.sandbox_backend,
            max_iterations=args.max_iterations,
        )
        if args.dry_run:
            runner.exec_fn = scripted_exec(tasks)
            runner.check = _host_check
        results = asyncio.run(runner.run(tasks, configs, args.repeats))
    meta = {
        "date": datetime.now(UTC).date().isoformat(),
        "model": "scripted (dry run)" if args.dry_run else args.model,
        "tasks": len(tasks),
        "repeats": args.repeats,
        "max_usd": args.max_usd,
        "spent_usd": round(sum(r.cost_usd for r in results), 5),
    }
    args.output_dir.mkdir(parents=True, exist_ok=True)
    payload = {
        "meta": meta,
        "summary": {
            "all": summarize(results),
            "multipart": summarize(results, multipart=True),
            "single_part": summarize(results, multipart=False),
        },
        "runs": [asdict(r) for r in results],
    }
    out_json = args.output_dir / "orchestration-eval.json"
    out_json.write_text(json.dumps(payload, indent=2) + "\n", encoding="utf-8")
    report = render_markdown(results, meta)
    (args.output_dir / "orchestration-eval.md").write_text(report, encoding="utf-8")
    sys.stdout.write(report)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
