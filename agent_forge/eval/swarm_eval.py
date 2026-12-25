"""Swarm patterns against a single session at matched dollar cost (issue #400).

For each task, the eval runs every configuration on a fresh copy of the task
repository and checks the result with the task's hidden tests, in the sandbox:

- ``single``: one thread; its branch is checked.
- ``single_matched``: fresh threads one after another, until one passes the
  hidden tests or the spend reaches the costliest swarm's on that task.
- ``best_of_n_2`` / ``best_of_n_3``: a best-of-N swarm with the judge; the
  judge's pick (else the first ready member) is checked.
- ``split``: a split swarm, on multi-part tasks only; the swarm branch is checked.
- ``critic``: one thread, merged, then a one-lens review swarm and a fix thread
  for the claims that hold; the final checkout is checked.

It reports verified completion (with a Wilson 95% interval), cost, wall time,
human decisions needed to land the result, and how often the judge's pick
passes the hidden tests when the members disagree.

Run it with ``python -m agent_forge.eval.swarm_eval --max-usd 2``. Every run
stops at the total cap; ``--dry-run`` uses scripted workers and spends nothing.
"""

from __future__ import annotations

import argparse
import asyncio
import json
import math
import subprocess
import sys
import tempfile
import time
from dataclasses import asdict, dataclass, field
from datetime import UTC, datetime
from pathlib import Path
from typing import TYPE_CHECKING, Any

from agent_forge.eval.benchmark import materialize_task_repo
from agent_forge.eval.corpus import VERIFY_CMD, BenchmarkTask, resolve_tasks
from agent_forge.host_programs import program_path

if TYPE_CHECKING:
    from collections.abc import Awaitable, Callable

    from agent_forge.config import ForgeConfig
    from agent_forge.super_agent.super_swarms import SwarmService
    from agent_forge.super_agent.super_threads import ThreadService

    HiddenCheck = Callable[[Path, BenchmarkTask, str], Awaitable[bool]]

CONFIGS: tuple[str, ...] = (
    "single",
    "single_matched",
    "best_of_n_2",
    "best_of_n_3",
    "split",
    "critic",
)
_WAIT_SECONDS = 900.0
_MAX_MATCHED_ATTEMPTS = 4


@dataclass(frozen=True)
class SplitTask:
    """A multi-part task: a benchmark task plus the disjoint parts a split swarm gets."""

    task: BenchmarkTask
    parts: tuple[tuple[str, str, tuple[str, ...], str], ...]
    """``(title, instructions, scope_globs, check_command)`` per part."""


def _two_part_task() -> SplitTask:
    tests = {
        "tests/__init__.py": "",
        "tests/test_text.py": (
            "import unittest\nfrom text import slugify\n\n\n"
            "class TestText(unittest.TestCase):\n"
            "    def test_slug(self) -> None:\n"
            '        self.assertEqual(slugify("Hello World"), "hello-world")\n'
        ),
        "tests/test_money.py": (
            "import unittest\nfrom money import cents\n\n\n"
            "class TestMoney(unittest.TestCase):\n"
            "    def test_cents(self) -> None:\n"
            '        self.assertEqual(cents("1.10"), 110)\n'
        ),
    }
    hidden = {
        "tests/test_hidden_parts.py": (
            "import unittest\nfrom money import cents\nfrom text import slugify\n\n\n"
            "class TestHidden(unittest.TestCase):\n"
            "    def test_slug_trims_and_collapses(self) -> None:\n"
            '        self.assertEqual(slugify("  Many   Spaces  "), "many-spaces")\n\n'
            "    def test_cents_rounds_half_up(self) -> None:\n"
            '        self.assertEqual(cents("2.675"), 268)\n'
            '        self.assertEqual(cents("0.29"), 29)\n'
        ),
    }
    task = BenchmarkTask(
        id="split-text-and-money",
        title="Fix slugify() and cents() in two modules",
        prompt=(
            "Two bugs. In text.py, slugify() must lowercase, trim, and join words with single "
            'hyphens ("  Many   Spaces  " -> "many-spaces"). In money.py, cents() must turn a '
            'decimal string into integer cents, rounding half up ("2.675" -> 268, "0.29" -> 29). '
            "Fix both and keep the tests passing."
        ),
        verify_command=VERIFY_CMD,
        files={
            "text.py": 'def slugify(text: str) -> str:\n    return text.replace(" ", "-")\n',
            "money.py": "def cents(amount: str) -> int:\n    return int(float(amount) * 100)\n",
        },
        tests=tests,
        hidden_tests=hidden,
        known_good_files={
            "text.py": (
                'def slugify(text: str) -> str:\n    return "-".join(text.lower().split())\n'
            ),
            "money.py": (
                "from decimal import ROUND_HALF_UP, Decimal\n\n\n"
                "def cents(amount: str) -> int:\n"
                "    value = Decimal(amount) * 100\n"
                '    return int(value.quantize(Decimal("1"), rounding=ROUND_HALF_UP))\n'
            ),
        },
    )
    parts = (
        (
            "Fix slugify",
            "Fix slugify() in text.py: " + task.prompt,
            ("text.py",),
            "python3 -m unittest tests.test_text -v",
        ),
        (
            "Fix cents",
            "Fix cents() in money.py: " + task.prompt,
            ("money.py",),
            "python3 -m unittest tests.test_money -v",
        ),
    )
    return SplitTask(task=task, parts=parts)


SPLIT_TASKS: tuple[SplitTask, ...] = (_two_part_task(),)


@dataclass
class RunResult:
    """One configuration on one task."""

    task: str
    config: str
    verified: bool = False
    cost_usd: float = 0.0
    seconds: float = 0.0
    decisions: int = 0
    """Human decisions needed to land the result (choose, merge, start a fix)."""
    detail: str = ""
    skipped: bool = False
    judge: dict[str, Any] = field(default_factory=dict)
    """best_of_n: ``pick_passes``, ``passing`` and ``ready`` member counts."""


# -- checking a result ---------------------------------------------------------


def _git(repo: Path, *args: str) -> str:
    return subprocess.run(  # noqa: S603 — fixed git arguments
        [program_path("git"), *args],
        cwd=repo,
        check=True,
        capture_output=True,
        text=True,
        timeout=60,
    ).stdout.strip()


async def sandboxed_hidden_check(repo: Path, task: BenchmarkTask, revision: str) -> bool:
    """Whether *revision* passes the task's visible and hidden tests, in a sandbox.

    The hidden tests are committed on a temporary detached commit, and the
    patch from the base commit runs through the same independent verifier the
    Super-Agent uses, in a ``--network none`` sandbox.
    """
    from agent_forge.agent.runner import build_sandbox_config
    from agent_forge.config import load_config
    from agent_forge.orchestration.super_agent import Ticket
    from agent_forge.orchestration.super_agent_dispatcher import verify_patch_independently

    base = _git(repo, "rev-list", "--max-parents=0", "HEAD")
    with tempfile.TemporaryDirectory(prefix="af-swarm-eval-") as tmp:
        work = Path(tmp) / "check"
        _git(repo, "worktree", "add", "--detach", str(work), revision)
        try:
            for rel, content in task.hidden_tests.items():
                target = work / rel
                target.parent.mkdir(parents=True, exist_ok=True)
                target.write_text(content, encoding="utf-8")
            _git(work, "add", "-A")
            _git(work, "-c", "user.name=eval", "-c", "user.email=eval@local",
                 "commit", "-q", "--allow-empty", "-m", "hidden tests")  # fmt: skip
            patch = _git(work, "diff", "--binary", base, "HEAD") + "\n"
        finally:
            _git(repo, "worktree", "remove", "--force", str(work))
    result = await verify_patch_independently(
        repo_root=repo,
        base_revision=base,
        patch=patch,
        ticket=Ticket(parent_input_id="eval", title=task.id, goal=task.prompt),
        verify_command=task.verify_command,
        sandbox_config=build_sandbox_config(load_config(), repo_path=str(repo)),
    )
    return bool(result.passed)


# -- the runner ----------------------------------------------------------------


@dataclass
class SwarmEval:
    """Runs configurations on tasks under one total spend cap."""

    services: Callable[[], tuple[ThreadService, SwarmService]]
    check: HiddenCheck
    workdir: Path
    max_usd: float
    member_model: str | None = None
    member_provider: str | None = None
    spent: float = 0.0
    results: list[RunResult] = field(default_factory=list)

    def _remaining(self) -> float:
        return max(0.0, self.max_usd - self.spent)

    def _repo(self, task: BenchmarkTask, config: str) -> Path:
        path = self.workdir / f"{task.id}__{config}"
        return materialize_task_repo(task, path)

    def _member(self, title: str, instructions: str, **extra: Any) -> dict[str, Any]:
        return {
            "title": title,
            "instructions": instructions,
            "provider": self.member_provider,
            "model": self.member_model,
            **extra,
        }

    async def run(self, tasks: list[BenchmarkTask], configs: list[str]) -> list[RunResult]:
        """Run *configs* on *tasks*; ``single_matched`` runs last on each task."""
        split_by_id = {s.task.id: s for s in SPLIT_TASKS}
        for task in tasks:
            order = [c for c in configs if c != "single_matched"]
            done: list[RunResult] = []
            for config in order:
                if config == "split" and task.id not in split_by_id:
                    continue
                done.append(await self._one(task, config, split_by_id.get(task.id)))
            if "single_matched" in configs:
                target = max((r.cost_usd for r in done if r.config != "single"), default=0.0)
                done.append(await self._one(task, "single_matched", None, target=target))
            self.results.extend(done)
        return self.results

    async def _one(
        self, task: BenchmarkTask, config: str, split: SplitTask | None, *, target: float = 0.0
    ) -> RunResult:
        result = RunResult(task=task.id, config=config)
        if self._remaining() <= 0.0:
            result.skipped, result.detail = True, "Total spend cap reached."
            return result
        threads, swarms = self.services()
        repo = self._repo(task, config)
        threads.update_settings(repo, verify_command=task.verify_command)
        started = time.monotonic()
        try:
            if config == "single":
                await self._single(threads, repo, task, result)
            elif config == "single_matched":
                await self._single_matched(threads, repo, task, result, target)
            elif config.startswith("best_of_n_"):
                await self._best_of_n(swarms, repo, task, result, int(config.rsplit("_", 1)[1]))
            elif config == "split" and split is not None:
                await self._split(swarms, repo, split, result)
            elif config == "critic":
                await self._critic(threads, swarms, repo, task, result)
        except Exception as exc:  # noqa: BLE001 — one broken run must not stop the eval
            result.detail = f"Error: {exc}"
        finally:
            result.seconds = round(time.monotonic() - started, 1)
            self.spent += result.cost_usd
            await swarms.aclose()
            await threads.aclose()
        return result

    async def _thread(
        self, threads: ThreadService, repo: Path, title: str, instructions: str
    ) -> dict[str, Any]:
        item = await threads.start_thread(
            repo,
            title=title,
            instructions=instructions,
            provider=self.member_provider,
            model=self.member_model,
            source="eval",
        )
        done = await threads.wait(repo, ticket_ids=[item["id"]], timeout_seconds=_WAIT_SECONDS)
        return done[0] if done else item

    async def _single(
        self, threads: ThreadService, repo: Path, task: BenchmarkTask, result: RunResult
    ) -> None:
        item = await self._thread(threads, repo, "Attempt", task.prompt)
        result.cost_usd = float(item.get("cost_usd") or 0.0)
        result.decisions = 1
        result.verified = bool(item.get("branch")) and await self.check(repo, task, item["branch"])
        result.detail = str(item.get("status") or "")

    async def _single_matched(
        self,
        threads: ThreadService,
        repo: Path,
        task: BenchmarkTask,
        result: RunResult,
        target: float,
    ) -> None:
        attempts = 0
        while attempts < _MAX_MATCHED_ATTEMPTS and self._remaining() > result.cost_usd:
            attempts += 1
            item = await self._thread(threads, repo, f"Attempt {attempts}", task.prompt)
            result.cost_usd += float(item.get("cost_usd") or 0.0)
            branch = str(item.get("branch") or "")
            if branch and await self.check(repo, task, branch):
                result.verified = True
                break
            if result.cost_usd >= target:
                break
        result.decisions = 1
        result.detail = f"{attempts} attempts, target ${target:.4f}"

    async def _swarm(
        self, swarms: SwarmService, repo: Path, task: BenchmarkTask, **plan: Any
    ) -> dict[str, Any]:
        caps = {"max_cost_usd": max(0.01, min(1.0, self._remaining())), "max_minutes": 15}
        sid = swarms.create(repo, title=task.title[:60], goal=task.prompt, caps=caps, **plan)["id"]
        await swarms.approve(repo, sid)
        return await swarms.wait(repo, sid, timeout_seconds=_WAIT_SECONDS)

    async def _best_of_n(
        self, swarms: SwarmService, repo: Path, task: BenchmarkTask, result: RunResult, n: int
    ) -> None:
        members = [self._member(f"Attempt {i}", task.prompt) for i in range(1, n + 1)]
        item = await self._swarm(swarms, repo, task, pattern="best_of_n", members=members)
        judgment = item.get("judgment") or {}
        result.cost_usd = float(item["usage"]["cost_usd"]) + float(judgment.get("cost_usd") or 0)
        result.decisions = 2
        result.detail = str(item["detail"]).splitlines()[0] if item["detail"] else item["state"]
        if item["state"] not in ("selecting", "ready"):
            return
        found = await swarms.candidates(repo, item["id"])
        passing = {c["thread_id"] for c in found if await self.check(repo, task, c["branch"])}
        # Without a judge's pick, a user takes the first member whose own check passed.
        fallback = next((c for c in found if c["checked"]), found[0] if found else None)
        pick = str(judgment.get("recommended") or (fallback["thread_id"] if fallback else ""))
        result.verified = pick in passing
        result.judge = {
            "judged": bool(judgment.get("recommended")),
            "pick_passes": pick in passing,
            "passing": len(passing),
            "ready": len(found),
        }

    async def _split(
        self, swarms: SwarmService, repo: Path, split: SplitTask, result: RunResult
    ) -> None:
        members = [
            self._member(title, text, scope_globs=list(scope), check_command=check)
            for title, text, scope, check in split.parts
        ]
        item = await self._swarm(swarms, repo, split.task, pattern="split", members=members)
        result.cost_usd = float(item["usage"]["cost_usd"])
        result.decisions = 1
        result.detail = str(item["detail"]).splitlines()[0] if item["detail"] else item["state"]
        if item["state"] == "ready" and item.get("branch"):
            result.verified = await self.check(repo, split.task, item["branch"])

    async def _critic(
        self,
        threads: ThreadService,
        swarms: SwarmService,
        repo: Path,
        task: BenchmarkTask,
        result: RunResult,
    ) -> None:
        item = await self._thread(threads, repo, "Attempt", task.prompt)
        result.cost_usd = float(item.get("cost_usd") or 0.0)
        result.decisions = 1
        if not item.get("branch"):
            result.detail = f"Attempt {item.get('status')}"
            return
        await threads.integrate_thread(repo, item["id"])
        changed = _git(repo, "diff", "--name-only", "HEAD~1", "HEAD").split()
        review = self._member(
            "Correctness review",
            f"Review the change just made for this task. Changed files: {', '.join(changed)}. "
            "Read them and the tests; git_diff shows nothing because the change is committed.",
            lens="correctness",
        )
        report = await self._swarm(swarms, repo, task, pattern="review", members=[review])
        result.cost_usd += float(report["usage"]["cost_usd"])
        kept = int((report.get("report") or {}).get("kept") or 0)
        result.detail = f"review: {report['detail'].splitlines()[0] if report['detail'] else ''}"
        if report["state"] == "ready" and kept and self._remaining() > result.cost_usd:
            fixed = await swarms.start_fix_thread(repo, report["id"])
            fix_id = fixed["selection"]["thread_id"]
            done = await threads.wait(repo, ticket_ids=[fix_id], timeout_seconds=_WAIT_SECONDS)
            result.cost_usd += float(done[0].get("cost_usd") or 0.0) if done else 0.0
            result.decisions += 2
            if done and done[0].get("branch"):
                await threads.integrate_thread(repo, fix_id)
        result.verified = await self.check(repo, task, "HEAD")


# -- the report ----------------------------------------------------------------


def wilson(successes: int, n: int, z: float = 1.96) -> tuple[float, float]:
    """95% Wilson score interval for a rate of *successes* out of *n*."""
    if n == 0:
        return 0.0, 0.0
    p = successes / n
    denom = 1 + z * z / n
    centre = (p + z * z / (2 * n)) / denom
    half = z * math.sqrt(p * (1 - p) / n + z * z / (4 * n * n)) / denom
    return max(0.0, centre - half), min(1.0, centre + half)


def summarize(results: list[RunResult]) -> list[dict[str, Any]]:
    """One row per configuration: completion with its interval, cost, time, decisions."""
    rows: list[dict[str, Any]] = []
    for config in CONFIGS:
        runs = [r for r in results if r.config == config and not r.skipped]
        if not runs:
            continue
        ok = sum(r.verified for r in runs)
        low, high = wilson(ok, len(runs))
        disagree = [
            r for r in runs if r.judge.get("judged") and 0 < r.judge["passing"] < r.judge["ready"]
        ]
        rows.append(
            {
                "config": config,
                "runs": len(runs),
                "verified": ok,
                "rate": ok / len(runs),
                "ci95": [round(low, 3), round(high, 3)],
                "mean_cost_usd": round(sum(r.cost_usd for r in runs) / len(runs), 5),
                "mean_seconds": round(sum(r.seconds for r in runs) / len(runs), 1),
                "mean_decisions": round(sum(r.decisions for r in runs) / len(runs), 2),
                "judge_right_when_members_differ": (
                    f"{sum(r.judge['pick_passes'] for r in disagree)}/{len(disagree)}"
                    if disagree
                    else ""
                ),
            }
        )
    return rows


def render_markdown(results: list[RunResult], meta: dict[str, Any]) -> str:
    """The report as Markdown: settings, the summary table, then every run."""
    lines = [
        f"# Swarm eval, {meta['date']}",
        "",
        f"Model `{meta['model']}`, {meta['tasks']} tasks, total cap ${meta['max_usd']:.2f}, "
        f"spent ${meta['spent_usd']:.4f}. Verified means the hidden tests pass in the sandbox.",
        "",
        "| Config | Runs | Verified | 95% CI | Mean cost | Mean time | Decisions "
        "| Judge right when members differ |",
        "| --- | --- | --- | --- | --- | --- | --- | --- |",
    ]
    for row in summarize(results):
        lines.append(
            f"| `{row['config']}` | {row['runs']} | {row['verified']} ({row['rate']:.0%}) | "
            f"{row['ci95'][0]:.0%} to {row['ci95'][1]:.0%} | ${row['mean_cost_usd']:.4f} | "
            f"{row['mean_seconds']:.0f} s | {row['mean_decisions']:g} | "
            f"{row['judge_right_when_members_differ'] or '-'} |"
        )
    lines += [
        "",
        "## Runs",
        "",
        "| Task | Config | Verified | Cost | Time | Detail |",
        "| --- | --- | --- | --- | --- | --- |",
    ]
    for r in results:
        mark = "skipped" if r.skipped else ("yes" if r.verified else "no")
        detail = r.detail.replace("|", "/")[:120]
        cost = f"${r.cost_usd:.4f}"
        lines.append(
            f"| {r.task} | `{r.config}` | {mark} | {cost} | {r.seconds:.0f} s | {detail} |"
        )
    return "\n".join(lines) + "\n"


# -- scripted workers for --dry-run --------------------------------------------


class ScriptedWorkers:
    """A dispatch function that writes the task's known-good files, with no model.

    ``Attempt 1`` of a swarm writes nothing and is left unchecked, so the dry
    run shows members that differ. Read-only members answer with an empty report.
    """

    def __init__(self, tasks: list[BenchmarkTask]) -> None:
        self._good = {t.prompt: t.known_good_files for t in tasks}
        for split in SPLIT_TASKS:
            self._good[split.task.prompt] = split.task.known_good_files

    def _files_for(self, goal: str) -> dict[str, str]:
        for prompt, files in self._good.items():
            if prompt in goal:
                return files
        return {}

    async def __call__(self, request: Any) -> dict[str, list[str]]:
        from agent_forge.orchestration.super_agent import TicketKind, TicketState
        from agent_forge.orchestration.super_agent_store import load_super_ledger

        ledger, _ = load_super_ledger(request.root)
        ticket = next(
            t
            for t in ledger.list_tickets(parent_input_id=request.parent_input_id)
            if t.state == TicketState.ADMITTED
        )
        tid = ticket.ticket_id
        ledger.transition_ticket(tid, TicketState.DISPATCHED, attempts=ticket.attempts + 1)
        ledger.transition_ticket(tid, TicketState.VERIFYING)
        if ticket.kind in (TicketKind.REVIEW, TicketKind.RESEARCH):
            ledger.transition_ticket(
                tid,
                TicketState.READY_FOR_REVIEW,
                metadata_update={"worker_answer": '{"claims": []}'},
            )
            return {"ready_for_review": [tid], "integrated": [], "blocked": [], "failed": []}
        root = Path(request.root)
        start = str(ticket.metadata.get("resume_from") or "") or "HEAD"
        branch = f"agent-forge/super/{tid}-a1"
        _git(root, "branch", branch, start)
        weak = ticket.title == "Attempt 1" and bool(ticket.metadata.get("swarm_id"))
        files = {} if weak else self._files_for(ticket.goal)
        if ticket.scope_globs:
            files = {k: v for k, v in files.items() if k in ticket.scope_globs}
        if files:
            with tempfile.TemporaryDirectory() as tmp:
                work = Path(tmp) / "w"
                _git(root, "worktree", "add", str(work), branch)
                for rel, content in files.items():
                    (work / rel).write_text(content, encoding="utf-8")
                _git(work, "-c", "user.name=w", "-c", "user.email=w@l", "commit", "-qam", "work")
                _git(root, "worktree", "remove", "--force", str(work))
        ledger.transition_ticket(
            tid,
            TicketState.READY_FOR_REVIEW,
            branch=branch,
            verification_summary="not checked" if weak else "checks passed",
            metadata_update={"verification_reason": "unverified" if weak else "passed"},
        )
        return {"ready_for_review": [tid], "integrated": [], "blocked": [], "failed": []}


# -- command line --------------------------------------------------------------


def _eval_config(model: str | None, provider: str | None) -> ForgeConfig:
    from agent_forge.config import load_config

    overrides: dict[str, Any] = {
        "super_agent.swarms_enabled": True,
        "super_agent.admission_mode": "auto",
    }
    if provider:
        overrides["agent.default_provider"] = provider
    if model:
        overrides["agent.default_model"] = model
    return load_config(cli_overrides=overrides)


def _parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        prog="python -m agent_forge.eval.swarm_eval",
        description="Compare swarm patterns with a single session at matched cost.",
    )
    parser.add_argument("--max-usd", type=float, required=True, help="Total spend cap.")
    parser.add_argument("--suite", choices=("smoke", "full"), default="smoke")
    parser.add_argument("--task", dest="tasks", action="append", default=[])
    parser.add_argument("--config", dest="configs", action="append", choices=CONFIGS, default=[])
    parser.add_argument("--no-split-tasks", action="store_true", help="Leave out multi-part tasks.")
    parser.add_argument("--provider", default="anthropic")
    parser.add_argument("--model", default="claude-haiku-5-5")
    parser.add_argument("--output-dir", type=Path, required=True)
    parser.add_argument("--dry-run", action="store_true", help="Scripted workers; no model calls.")
    return parser


async def _main_async(args: argparse.Namespace) -> list[RunResult]:
    from agent_forge.super_agent.super_swarms import SwarmService
    from agent_forge.super_agent.super_threads import ThreadService

    split_ids = {s.task.id for s in SPLIT_TASKS}
    corpus_ids = [t for t in args.tasks if t not in split_ids]
    tasks = (
        [] if args.tasks and not corpus_ids else resolve_tasks(corpus_ids or None, suite=args.suite)
    )
    if not args.no_split_tasks:
        tasks += [s.task for s in SPLIT_TASKS if not args.tasks or s.task.id in args.tasks]
    cfg = _eval_config(args.model, args.provider)
    workers = ScriptedWorkers(tasks) if args.dry_run else None

    def services() -> tuple[ThreadService, SwarmService]:
        kwargs: dict[str, Any] = {"config_loader": lambda: cfg}
        if workers is not None:
            kwargs["dispatch_fn"] = workers
        threads = ThreadService(**kwargs)
        if args.dry_run:
            return threads, SwarmService(
                threads, config_loader=lambda: cfg, judge_policy=lambda _c: None
            )
        return threads, SwarmService(threads, config_loader=lambda: cfg)

    with tempfile.TemporaryDirectory(prefix="af-swarm-eval-repos-") as tmp:
        runner = SwarmEval(
            services=services,
            check=sandboxed_hidden_check,
            workdir=Path(tmp),
            max_usd=args.max_usd,
            member_model=args.model,
            member_provider=args.provider,
        )
        return await runner.run(tasks, list(args.configs or CONFIGS))


def main(argv: list[str] | None = None) -> int:
    """Run the eval and write ``swarm-eval.json`` and ``swarm-eval.md`` to the output folder."""
    args = _parser().parse_args(argv)
    started = time.monotonic()
    results = asyncio.run(_main_async(args))
    meta = {
        "date": datetime.now(UTC).date().isoformat(),
        "model": "scripted (dry run)" if args.dry_run else args.model,
        "tasks": len({r.task for r in results}),
        "max_usd": args.max_usd,
        "spent_usd": round(sum(r.cost_usd for r in results), 5),
        "wall_seconds": round(time.monotonic() - started),
    }
    args.output_dir.mkdir(parents=True, exist_ok=True)
    payload = {"meta": meta, "summary": summarize(results), "runs": [asdict(r) for r in results]}
    (args.output_dir / "swarm-eval.json").write_text(json.dumps(payload, indent=2) + "\n")
    report = render_markdown(results, meta)
    (args.output_dir / "swarm-eval.md").write_text(report, encoding="utf-8")
    sys.stdout.write(report)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
