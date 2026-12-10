"""Orchestration comparison harness (#301): dry run, cost parsing and the summary."""

from __future__ import annotations

import asyncio
import json
from typing import TYPE_CHECKING

from agent_forge.eval import orchestration_eval as oe
from agent_forge.eval.multipart_corpus import MULTIPART_TASKS

if TYPE_CHECKING:
    from pathlib import Path

    from agent_forge.eval.corpus import BenchmarkTask


def test_dry_run_verifies_every_config(tmp_path: Path) -> None:
    out = tmp_path / "out"
    code = oe.main(
        [
            "--max-usd",
            "1",
            "--repeats",
            "1",
            "--dry-run",
            "--task",
            MULTIPART_TASKS[1].id,
            "--output-dir",
            str(out),
        ]
    )
    assert code == 0
    payload = json.loads((out / "orchestration-eval.json").read_text(encoding="utf-8"))
    rows = {row["config"]: row for row in payload["summary"]["all"]}
    assert set(rows) == set(oe.CONFIGS)
    assert all(row["verified"] == 1 for row in rows.values())
    assert payload["summary"]["multipart"] and not payload["summary"]["single_part"]
    assert "## Multi-part tasks" in (out / "orchestration-eval.md").read_text(encoding="utf-8")


def _super_payload() -> dict[str, object]:
    tickets = [
        {
            "state": "integrated",
            "metadata": {
                "usage_prompt_tokens": 1000,
                "usage_completion_tokens": 100,
                "usage_cost_usd": 0.01,
            },
        },
        {
            "state": "blocked_on_human",
            "metadata": {"usage_cost_usd": 0.02, "conflict_files": ["a.py"]},
        },
    ]
    return {
        "tickets": tickets,
        "inbox": [{"kind": "conflict"}],
        "planner": {
            "planner": "llm",
            "prompt_tokens": 500,
            "completion_tokens": 50,
            "cost_usd": 0.001,
        },
    }


def test_super_agent_usage_conflicts_and_interruptions(tmp_path: Path) -> None:
    task = MULTIPART_TASKS[0]

    async def fake_exec(cmd: list[str], env: dict[str, str], cwd: Path) -> tuple[int, str, str]:
        assert "--auto-integrate" in cmd and task.verify_command in cmd
        assert env["AGENT_FORGE_SUPER_AGENT_MAX_TOTAL_TOKENS"] == str(oe._TOKEN_BUDGET)
        return 0, json.dumps(_super_payload()), ""

    async def never(_repo: Path, _task: BenchmarkTask, _rev: str) -> bool:
        return False

    runner = oe.OrchestrationEval(
        workdir=tmp_path, max_usd=1, provider="anthropic", model="claude-haiku-5-5",
        check=never, exec_fn=fake_exec,
    )  # fmt: skip
    [result] = asyncio.run(runner.run([task], ["super_agent"], 1))
    assert result.tickets == 2
    assert result.conflicts == 1
    assert result.interruptions == 1
    assert result.tokens == 1000 + 100 + 500 + 50
    assert abs(result.cost_usd - 0.031) < 1e-9
    assert not result.verified
    assert runner.spent == result.cost_usd


def test_single_run_prices_tokens_and_counts_delegations(tmp_path: Path, monkeypatch) -> None:
    task = MULTIPART_TASKS[2]
    monkeypatch.setattr(oe, "_delegations", lambda run_id: 2 if run_id == "r1" else 0)

    async def fake_exec(cmd: list[str], env: dict[str, str], cwd: Path) -> tuple[int, str, str]:
        del env
        assert "--subagents" in cmd
        for rel, content in task.known_good_files.items():
            (cwd / rel).write_text(content, encoding="utf-8")
        usage = {"prompt_tokens": 10_000, "completion_tokens": 1_000, "total_tokens": 11_000}
        return (
            0,
            "log line\n"
            + json.dumps({"run_id": "r1", "state": "completed", "total_tokens": usage}),
            "",
        )

    seen: list[str] = []

    async def check(repo: Path, _task: BenchmarkTask, rev: str) -> bool:
        seen.append(rev)
        return (repo / "stats.py").read_text(encoding="utf-8").count("def median") == 1

    runner = oe.OrchestrationEval(
        workdir=tmp_path, max_usd=1, provider="anthropic", model="claude-haiku-5-5",
        check=check, exec_fn=fake_exec,
    )  # fmt: skip
    [result] = asyncio.run(runner.run([task], ["subagents"], 1))
    assert result.verified and seen == ["HEAD"]
    assert result.delegations == 2
    assert result.tokens == 11_000
    assert result.cost_usd > 0


def test_spend_cap_skips_remaining_runs(tmp_path: Path) -> None:
    runner = oe.OrchestrationEval(
        workdir=tmp_path, max_usd=0.0, provider="anthropic", model="claude-haiku-5-5"
    )
    results = asyncio.run(runner.run([MULTIPART_TASKS[0]], ["single"], 2))
    assert [r.skipped for r in results] == [True, True]


def test_summary_intervals() -> None:
    runs = [
        oe.OrchestrationResult(
            task="t",
            config="super_agent",
            repeat=i,
            multipart=True,
            verified=i % 2 == 0,
            cost_usd=0.01 * i,
            tickets=2,
            conflicts=1 if i == 1 else 0,
            interruptions=i % 2,
        )
        for i in range(1, 5)
    ]
    [row] = oe.summarize(runs)
    assert row["verified"] == 2 and row["runs"] == 4
    assert row["conflicts"] == 1 and row["tickets"] == 8
    assert row["runs_interrupted"] == 2
    assert row["ci95"][0] < 0.5 < row["ci95"][1]
    assert row["cost_ci95"][0] <= row["mean_cost_usd"] <= row["cost_ci95"][1]
    assert oe.summarize(runs, multipart=False) == []


def test_delegations_counts_spawn_calls_in_the_journal(tmp_path: Path, monkeypatch) -> None:
    monkeypatch.setattr(oe.Path, "home", lambda: tmp_path)
    run_dir = tmp_path / ".agent-forge" / "runs" / "r1"
    run_dir.mkdir(parents=True)
    entries = [
        {"kind": "action_requested", "data": {"tool_name": "spawn_subagent"}},
        {"kind": "action_requested", "data": {"tool_name": "read_file"}},
        {"kind": "action_result", "data": {"tool_name": "spawn_subagent"}},
        {"kind": "action_requested", "data": {"tool_name": "spawn_subagent"}},
    ]
    lines = [json.dumps(e) for e in entries] + ["not json"]
    (run_dir / "journal.jsonl").write_text("\n".join(lines), encoding="utf-8")
    assert oe._delegations("r1") == 2
    assert oe._delegations("missing") == 0
