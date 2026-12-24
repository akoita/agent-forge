"""Tests for the swarm eval harness (#400), with scripted workers and no model."""

from __future__ import annotations

import asyncio
import subprocess
import sys
import tempfile
from pathlib import Path
from typing import Any

import pytest

from agent_forge.eval.corpus import BenchmarkTask, resolve_tasks
from agent_forge.eval.swarm_eval import (
    SPLIT_TASKS,
    RunResult,
    ScriptedWorkers,
    SwarmEval,
    _git,
    render_markdown,
    summarize,
    wilson,
)
from agent_forge.super_agent.super_swarms import SwarmService
from agent_forge.super_agent.super_threads import ThreadService
from tests.unit.test_super_swarms import _config


async def _local_check(repo: Path, task: BenchmarkTask, revision: str) -> bool:
    """Test-only stand-in for the sandboxed check: run the tests in a temporary worktree."""
    with tempfile.TemporaryDirectory() as tmp:
        work = Path(tmp) / "w"
        _git(repo, "worktree", "add", "--detach", str(work), revision)
        try:
            for rel, content in task.hidden_tests.items():
                (work / rel).write_text(content, encoding="utf-8")
            proc = subprocess.run(
                [sys.executable, "-m", "unittest", "discover", "-s", "tests"],
                cwd=work,
                capture_output=True,
                check=False,
            )
            return proc.returncode == 0
        finally:
            _git(repo, "worktree", "remove", "--force", str(work))


async def _passing_goal_check(_root: Path, _base: str, _patch: str) -> dict[str, Any]:
    """No sandbox in unit tests: the split swarm's own check passes; hidden tests still run."""
    return {"status": "passed", "summary": "ok", "command": "-"}


@pytest.fixture(autouse=True)
def _ledger_home(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(
        "agent_forge.orchestration.super_agent_store.USER_CONFIG_DIR", tmp_path / "user-cfg"
    )


def _runner(tmp_path: Path, tasks: list[BenchmarkTask], max_usd: float = 1.0) -> SwarmEval:
    workers = ScriptedWorkers(tasks)
    config = _config()

    def services() -> tuple[ThreadService, SwarmService]:
        threads = ThreadService(dispatch_fn=workers, config_loader=lambda: config)
        swarms = SwarmService(
            threads,
            config_loader=lambda: config,
            poll_seconds=0.01,
            judge_policy=lambda _c: None,
            goal_check=_passing_goal_check,
        )
        return threads, swarms

    work = tmp_path / "repos"
    work.mkdir(parents=True)
    return SwarmEval(services=services, check=_local_check, workdir=work, max_usd=max_usd)


def test_every_config_runs_and_is_checked_with_hidden_tests(tmp_path: Path) -> None:
    tasks = [*resolve_tasks(["fix-health-status"]), SPLIT_TASKS[0].task]
    results = asyncio.run(_runner(tmp_path, tasks).run(tasks, []))
    assert results == []  # no configs, no runs

    results = asyncio.run(
        _runner(tmp_path / "b", tasks).run(
            tasks, ["single", "single_matched", "best_of_n_2", "split", "critic"]
        )
    )
    by_key = {(r.task, r.config): r for r in results}
    assert ("fix-health-status", "split") not in by_key
    assert by_key[("split-text-and-money", "split")].verified
    assert all(r.verified for r in results), [(r.task, r.config, r.detail) for r in results]
    bon = by_key[("fix-health-status", "best_of_n_2")]
    assert bon.judge == {"judged": False, "pick_passes": True, "passing": 1, "ready": 2}
    assert bon.decisions == 2
    assert results[-1].config == "single_matched"


def test_a_weak_pick_is_not_verified(tmp_path: Path) -> None:
    task = resolve_tasks(["fix-health-status"])[0]
    original = ScriptedWorkers.__call__

    async def everyone_weak(self: ScriptedWorkers, request: Any) -> Any:
        self._good = {}
        return await original(self, request)

    ScriptedWorkers.__call__ = everyone_weak  # type: ignore[method-assign]
    try:
        results = asyncio.run(_runner(tmp_path, [task]).run([task], ["single"]))
    finally:
        ScriptedWorkers.__call__ = original  # type: ignore[method-assign]
    assert results[0].verified is False


def test_the_total_cap_skips_runs(tmp_path: Path) -> None:
    task = resolve_tasks(["fix-health-status"])[0]
    results = asyncio.run(_runner(tmp_path, [task], max_usd=0.0).run([task], ["single"]))
    assert results[0].skipped
    assert results[0].detail == "Total spend cap reached."


def test_wilson_interval() -> None:
    assert wilson(0, 0) == (0.0, 0.0)
    low, high = wilson(5, 5)
    assert 0.5 < low < 0.6 and high == 1.0
    low, high = wilson(1, 2)
    assert low < 0.5 < high


def test_summary_and_markdown() -> None:
    results = [
        RunResult("t1", "single", verified=True, cost_usd=0.002, seconds=10, decisions=1),
        RunResult("t2", "single", verified=False, cost_usd=0.004, seconds=20, decisions=1),
        RunResult(
            "t1",
            "best_of_n_2",
            verified=True,
            cost_usd=0.01,
            decisions=2,
            judge={"judged": True, "pick_passes": True, "passing": 1, "ready": 2},
        ),
        RunResult("t3", "critic", skipped=True, detail="Total spend cap reached."),
    ]
    rows = {r["config"]: r for r in summarize(results)}
    assert rows["single"]["verified"] == 1
    assert rows["single"]["mean_cost_usd"] == 0.003
    assert rows["best_of_n_2"]["judge_right_when_members_differ"] == "1/1"
    assert "critic" not in rows
    text = render_markdown(
        results, {"date": "2026-12-07", "model": "m", "tasks": 3, "max_usd": 2, "spent_usd": 0.016}
    )
    assert "| `single` | 2 | 1 (50%) |" in text
    assert "| t3 | `critic` | skipped |" in text
