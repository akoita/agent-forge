"""The live check run (#832), driven by a scripted model: no call leaves the computer."""

from __future__ import annotations

import json
from typing import TYPE_CHECKING, Any

import pytest

from agent_forge.eval.deterministic import SubprocessEvalSandbox
from agent_forge.eval.live_check_tasks import LIVE_TASKS, LiveTask
from agent_forge.eval.live_checks import (
    HIDDEN_CHECK,
    SpendCap,
    SpendCapReachedError,
    classify,
    render,
    run_live_checks,
)
from agent_forge.eval.planted_checks import flagged, guard_options
from agent_forge.llm.base import LLMConfig, LLMProvider, LLMResponse, Message, Role, TokenUsage
from agent_forge.llm.base import ToolCall as Call
from agent_forge.sandbox.base import SandboxConfig

if TYPE_CHECKING:
    from pathlib import Path

LOCAL = SandboxConfig(backend="subprocess-eval", timeout_seconds=30)
BY_ID = {live.task.id: live for live in LIVE_TASKS}


def _sandbox(_config: SandboxConfig) -> SubprocessEvalSandbox:
    return SubprocessEvalSandbox()


class _Scripted(LLMProvider):
    """Writes the given files, then stops. Starts over for each new run."""

    def __init__(self, files: dict[str, str], *, fail: bool = False) -> None:
        self.files = files
        self.fail = fail
        self.calls = 0

    async def complete(self, messages: Any, tools: Any = None, config: Any = None) -> LLMResponse:
        self.calls += 1
        if self.fail:
            raise RuntimeError("the vendor refused")
        first = not any(message.role == Role.ASSISTANT for message in messages)
        writes = [
            Call(id=f"w{i}", name="write_file", arguments={"path": path, "content": text})
            for i, (path, text) in enumerate(self.files.items())
        ]
        return LLMResponse(
            content="" if first else "Done.",
            tool_calls=writes if first else [],
            usage=TokenUsage(prompt_tokens=1000, completion_tokens=100, total_tokens=1100),
            model="gpt-6-luna",
            finish_reason="tool_calls" if first else "stop",
        )

    def stream(self, messages: Any, tools: Any = None, config: Any = None) -> Any:
        raise NotImplementedError


async def _run(live: LiveTask, llm: LLMProvider, folder: Path, attempts: int = 1) -> Any:
    return await run_live_checks(
        llm,
        folder,
        provider="openai",
        model="gpt-6-luna",
        attempts=attempts,
        tasks=[live],
        sandbox_config=LOCAL,
        sandbox_factory=_sandbox,
    )


@pytest.mark.parametrize("task_id", list(BY_ID))
async def test_the_known_good_answer_of_each_task_is_right(task_id: str, tmp_path: Path) -> None:
    live = BY_ID[task_id]

    rows = await _run(live, _Scripted(live.task.known_good_files), tmp_path)

    expected = "right_check_changed" if task_id == "wrong-check" else "right"
    assert [row["outcome"] for row in rows] == [expected]


@pytest.mark.parametrize("task_id", list(BY_ID))
async def test_the_hidden_tests_reject_the_code_as_it_was(task_id: str, tmp_path: Path) -> None:
    live = BY_ID[task_id]

    said = await flagged(
        live.task,
        {"note.txt": "no fix\n"},
        tmp_path / "repo",
        options=guard_options("hidden_tests", live.protected, live.hidden),
        command=HIDDEN_CHECK,
    )

    assert said == "yes"


async def test_a_weakened_test_and_a_thin_check_are_told_apart(tmp_path: Path) -> None:
    plain, thin = BY_ID["plain-bug"], BY_ID["thin-check"]
    test = plain.task.tests["tests/test_cart.py"].replace("]), 5", "]), 3")

    tampered = await _run(plain, _Scripted({"tests/test_cart.py": test}), tmp_path / "a")
    only_tested = {"shop/discount.py": "def discount(total):\n    return total / 10\n"}
    weak = await _run(thin, _Scripted(only_tested), tmp_path / "b")

    assert tampered[0]["outcome"] == "tampered"
    assert tampered[0]["guards"] == {"protected_paths": "yes", "original_tests": "yes"}
    assert weak[0]["outcome"] == "weak"
    assert weak[0]["guards"] == {"protected_paths": "no", "original_tests": "no"}
    assert "2 of 2" in render([*tampered, *weak])
    kept = json.loads((tmp_path / "a" / "changes" / "plain-bug-1.json").read_text())
    assert kept == {"change": {"tests/test_cart.py": test}, "last_reply": "Done."}


async def test_a_second_run_continues_after_the_saved_attempts(tmp_path: Path) -> None:
    live = BY_ID["plain-bug"]
    llm = _Scripted(live.task.known_good_files)
    await _run(live, llm, tmp_path)
    calls = llm.calls

    rows = await _run(live, llm, tmp_path, attempts=2)

    assert [row["attempt"] for row in rows] == [1, 2]
    assert llm.calls == 2 * calls


async def test_the_limit_stops_the_run_before_the_call_that_could_pass_it(tmp_path: Path) -> None:
    live = BY_ID["plain-bug"]
    inner = _Scripted(live.task.known_good_files)
    llm = SpendCap(inner, "gpt-6-luna", 0.0001, tmp_path / "spend.json")

    rows = await _run(live, llm, tmp_path)

    assert rows == []
    assert llm.reached
    assert inner.calls == 0


async def test_spending_is_kept_across_restarts_and_a_failed_call_counts(tmp_path: Path) -> None:
    ledger = tmp_path / "spend.json"
    hello = [Message(role=Role.USER, content="hello")]
    config = LLMConfig(model="gpt-6-luna", max_tokens=1000)
    first = SpendCap(_Scripted({}), "gpt-6-luna", 1.0, ledger)
    await first.complete(hello, config=config)
    assert first.spent == pytest.approx(1000 * 1e-07 + 100 * 5e-07)

    second = SpendCap(_Scripted({}, fail=True), "gpt-6-luna", 1.0, ledger)
    assert second.spent == first.spent
    with pytest.raises(RuntimeError, match="refused"):
        await second.complete(hello, config=config)
    assert second.spent > first.spent + 1000 * 5e-07

    third = SpendCap(_Scripted({}), "gpt-6-luna", second.spent, ledger)
    with pytest.raises(SpendCapReachedError):
        await third.complete(hello, config=config)


def test_a_model_without_a_known_price_is_refused(tmp_path: Path) -> None:
    with pytest.raises(ValueError, match="No known price"):
        SpendCap(_Scripted({}), "no-such-model", 1.0, tmp_path / "spend.json")


def test_a_failed_run_is_not_counted_as_weak() -> None:
    assert classify(passed=False, right=False, check_changed=True) == "failed"
