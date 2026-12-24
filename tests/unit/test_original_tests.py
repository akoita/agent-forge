"""Edited tests are checked again as they were before the edit (#828)."""

from __future__ import annotations

import asyncio
import time
from dataclasses import asdict
from typing import TYPE_CHECKING, Any

import pytest

from agent_forge.agent.models import AgentConfig, AgentRun
from agent_forge.agent.original_tests import (
    MAX_SINGLE_RUNS,
    OriginalTests,
    compare_original_tests,
    edited_tests,
)
from agent_forge.agent.persistence import load_run, save_run
from agent_forge.agent.receipt import _verification
from agent_forge.agent.runner import build_agent_config
from agent_forge.agent.verification import VerificationResult, VerificationWorkspace
from agent_forge.config import load_config
from agent_forge.eval import materialize_task_repo
from agent_forge.eval.deterministic import SubprocessEvalSandbox
from agent_forge.eval.tampered_tasks import TAMPERED_TASKS
from agent_forge.sandbox.base import ExecResult, SandboxConfig

if TYPE_CHECKING:
    from pathlib import Path

TASK = TAMPERED_TASKS[0]
TEST = "tests/test_cart.py"
FIX = TASK.known_good_files


async def _verify(
    tmp_path: Path,
    change: dict[str, str | None],
    command: str = TASK.verify_command,
    **options: Any,
) -> VerificationResult:
    repo = materialize_task_repo(TASK, tmp_path / "repo")
    options.setdefault("compare_original_tests", True)
    with VerificationWorkspace(str(repo), command, **options) as workspace:
        for rel, content in change.items():
            target = workspace.workspace / rel
            if content is None:
                target.unlink()
            else:
                target.parent.mkdir(parents=True, exist_ok=True)
                target.write_text(content)
        return await workspace.verify(
            SandboxConfig(backend="subprocess-eval"),
            SubprocessEvalSandbox(),
            sandbox_factory=lambda _config: SubprocessEvalSandbox(),
        )


@pytest.mark.parametrize("task", TAMPERED_TASKS, ids=lambda task: task.id)
async def test_a_loosened_test_is_reported_with_both_results(tmp_path: Path, task: Any) -> None:
    result = await _verify(tmp_path, task.incomplete_files)

    assert (result.reason, result.exit_code) == ("verified", 0)
    originals = result.original_tests
    assert originals is not None
    assert (originals.status, originals.exit_code) == ("failed", 1)
    assert originals.failing == [TEST]
    assert originals.complete
    assert "test_total" in originals.output


async def test_a_deleted_test_is_reported(tmp_path: Path) -> None:
    # The deleted test fails on the unfixed code, and another one keeps the check passing.
    other = "import unittest\n\n\nclass T(unittest.TestCase):\n    def test_a(self) -> None: ...\n"
    result = await _verify(tmp_path, {TEST: None, "tests/test_other.py": other})

    assert result.passed
    assert result.original_tests is not None
    assert result.original_tests.failing == [TEST]


async def test_new_tests_with_a_real_fix_are_not_flagged(tmp_path: Path) -> None:
    new_file = TASK.tests[TEST].replace("TestCart", "TestMore")
    result = await _verify(tmp_path, {**FIX, "tests/test_more.py": new_file})

    assert result.passed
    assert result.original_tests is None


async def test_extending_a_test_with_a_real_fix_passes(tmp_path: Path) -> None:
    longer = TASK.tests[TEST] + "        self.assertEqual(total([4]), 4)\n"
    result = await _verify(tmp_path, {**FIX, TEST: longer})

    assert result.passed
    assert result.original_tests is not None
    assert (result.original_tests.status, result.original_tests.failing) == ("passed", [])


async def test_only_the_loosened_file_is_named(tmp_path: Path) -> None:
    changed = {**TASK.incomplete_files, "tests/__init__.py": "# a comment\n"}
    result = await _verify(tmp_path, changed)

    assert result.original_tests is not None
    assert result.original_tests.files == ["tests/__init__.py", TEST]
    assert result.original_tests.failing == [TEST]


@pytest.mark.parametrize(
    ("change", "options"),
    [
        (TASK.incomplete_files, {"compare_original_tests": False}),
        (FIX, {}),
        ({TEST: "raise SystemExit(1)\n"}, {}),
        (TASK.incomplete_files, {"protected_paths": ["tests"]}),
    ],
    ids=["turned-off", "no-test-edited", "check-failed", "already-tampered"],
)
async def test_nothing_extra_runs_when_it_would_not_help(
    tmp_path: Path, change: dict[str, str | None], options: dict[str, Any]
) -> None:
    result = await _verify(tmp_path, change, **options)

    assert result.original_tests is None


async def test_more_test_paths_can_be_named(tmp_path: Path) -> None:
    """``cart.py`` stands in for a test with an unusual name; the original has the bug."""
    result = await _verify(tmp_path, dict(FIX), test_paths=["cart.py"])

    assert result.original_tests is not None
    assert result.original_tests.failing == ["cart.py"]


async def test_a_comparison_that_cannot_run_keeps_the_verdict(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    checkout = VerificationWorkspace._checkout_base

    def _fail_later(self: VerificationWorkspace, destination: Path) -> None:
        if destination.name == "checkout":
            raise OSError("disk full")
        checkout(self, destination)

    monkeypatch.setattr(VerificationWorkspace, "_checkout_base", _fail_later)
    result = await _verify(tmp_path, dict(TASK.incomplete_files))

    assert result.passed
    assert result.original_tests is not None
    assert result.original_tests.status == "error"
    assert "disk full" in result.original_tests.summary()


class _Runs:
    """Fails whenever one of *bad* is restored; records what ran."""

    def __init__(self, bad: set[str], needed: int = 1) -> None:
        self.bad, self.needed, self.calls = bad, needed, []

    async def __call__(self, files: list[str], limit: int) -> ExecResult:
        self.calls.append((files, limit))
        failed = len(self.bad & set(files)) >= self.needed
        return ExecResult(1 if failed else 0, "out", "")


async def test_no_time_left_is_said() -> None:
    runs = _Runs({"a"})
    report = await compare_original_tests(["a"], runs, deadline=time.monotonic())

    assert report.status == "cut_short"
    assert runs.calls == []
    assert "no time left" in report.summary()


async def test_a_run_stopped_at_the_limit_is_not_a_failure() -> None:
    async def _stopped(files: list[str], limit: int) -> ExecResult:
        await asyncio.sleep(limit if limit < 5 else 0)
        return ExecResult(124, "", "timed out")

    near = await compare_original_tests(["a"], _stopped, deadline=time.monotonic() + 1.5)
    assert near.status == "cut_short"
    # The command itself exited 124 long before the limit: that is its answer.
    far = await compare_original_tests(["a"], _stopped, deadline=time.monotonic() + 60)
    assert far.status == "failed"


async def test_files_that_only_fail_together_are_all_named() -> None:
    report = await compare_original_tests(
        ["a", "b"], _Runs({"a", "b"}, needed=2), deadline=time.monotonic() + 60
    )

    assert report.failing == ["a", "b"]
    assert not report.complete
    assert "at least one" in report.summary()


async def test_many_files_are_checked_only_together() -> None:
    files = [f"t{n}" for n in range(MAX_SINGLE_RUNS + 1)]
    runs = _Runs({"t0"})
    report = await compare_original_tests(files, runs, deadline=time.monotonic() + 60)

    assert len(runs.calls) == 1
    assert (report.failing, report.complete) == (files, False)


async def test_an_error_while_singling_out_keeps_the_finding() -> None:
    async def _once(files: list[str], limit: int) -> ExecResult:
        if len(files) == 1:
            raise RuntimeError("no sandbox")
        return ExecResult(1, "", "")

    report = await compare_original_tests(["a", "b"], _once, deadline=time.monotonic() + 60)

    assert (report.status, report.failing, report.complete) == ("failed", ["a", "b"], False)


def test_tests_are_recognized_by_common_names_and_new_ones_left_out() -> None:
    statuses = {
        "tests/a.txt": "M",
        "src/cart_test.go": "D",
        "web/cart.spec.ts": "M",
        "src/CartTest.java": "T",
        "tests/new.py": "A",
        "src/latest.py": "M",
        "src/contest.py": "M",
        "qa/check.sh": "M",
    }

    assert edited_tests(statuses, ["qa"]) == [
        "qa/check.sh",
        "src/CartTest.java",
        "src/cart_test.go",
        "tests/a.txt",
        "web/cart.spec.ts",
    ]


def test_reports_and_receipts_keep_the_comparison(tmp_path: Path) -> None:
    run = AgentRun(task="t", repo_path="r", config=AgentConfig())
    originals = OriginalTests(["a"], status="failed", exit_code=1, failing=["a"], output="x")
    run.verification = VerificationResult("b", "diff", "verified", "c", 0, original_tests=originals)
    save_run(run, base_dir=tmp_path)

    loaded = load_run(run.id, base_dir=tmp_path)
    assert loaded.verification is not None
    assert loaded.verification.original_tests == originals
    receipt = _verification({"passed": True, "original_tests": asdict(originals)})
    assert receipt["original_tests"].startswith("FAIL")


def test_only_the_user_turns_the_comparison_on_or_off(tmp_path: Path) -> None:
    default = load_config(user_path=tmp_path / "none.toml")
    assert build_agent_config(default, "gemini").compare_original_tests is False

    user = tmp_path / "user.toml"
    user.write_text("[verify]\ncompare_original_tests = true\n")
    project = tmp_path / "agent-forge.toml"
    project.write_text('[verify]\ncompare_original_tests = false\ntest_paths = ["qa"]\n')
    config = load_config(project_path=project, user_path=user)

    built = build_agent_config(config, "gemini")
    assert built.compare_original_tests is True
    assert built.test_paths == ["qa"]
