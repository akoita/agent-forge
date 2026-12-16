"""Tests for the Harbor adapter's cross-trial spend ledger."""

from __future__ import annotations

import json
import multiprocessing
from types import SimpleNamespace
from typing import TYPE_CHECKING, Any

import pytest

import plugins.harbor_adapter.run as harbor_run
from agent_forge.config import load_config
from agent_forge.llm.base import TokenUsage
from plugins.harbor_adapter.budget import SpendCapReachedError, SpendLedger
from plugins.harbor_adapter.run import HarborRunSettings, run_in_environment

if TYPE_CHECKING:
    from pathlib import Path


def test_reserve_grants_request_then_the_remainder(tmp_path: Path) -> None:
    ledger = SpendLedger(tmp_path / "ledger.json", cap_usd=1.0)
    first = ledger.reserve(0.6)
    second = ledger.reserve(0.6)
    assert first.granted_usd == pytest.approx(0.6)
    assert second.granted_usd == pytest.approx(0.4)
    with pytest.raises(SpendCapReachedError, match="Spend cap reached"):
        ledger.reserve(0.6)


def test_settle_returns_unspent_budget(tmp_path: Path) -> None:
    ledger = SpendLedger(tmp_path / "ledger.json", cap_usd=1.0)
    res = ledger.reserve(1.0)
    ledger.settle(res, 0.25)
    assert ledger.committed_usd() == pytest.approx(0.25)
    assert ledger.reserve(1.0).granted_usd == pytest.approx(0.75)


def test_cap_cannot_be_raised_after_creation(tmp_path: Path) -> None:
    path = tmp_path / "ledger.json"
    SpendLedger(path, cap_usd=1.0).reserve(0.1)
    with pytest.raises(ValueError, match="refusing to raise"):
        SpendLedger(path, cap_usd=5.0).reserve(0.1)
    # A lower cap applies and sticks.
    SpendLedger(path, cap_usd=0.5).reserve(0.1)
    assert json.loads(path.read_text())["cap_usd"] == pytest.approx(0.5)


def _reserve_in_child(path: str, out: Any) -> None:
    try:
        out.put(SpendLedger(path, cap_usd=1.0).reserve(0.1).granted_usd)
    except SpendCapReachedError:
        out.put(0.0)


def test_parallel_processes_never_exceed_the_cap(tmp_path: Path) -> None:
    path = str(tmp_path / "ledger.json")
    ctx = multiprocessing.get_context("spawn")
    out = ctx.Queue()
    procs = [ctx.Process(target=_reserve_in_child, args=(path, out)) for _ in range(16)]
    for proc in procs:
        proc.start()
    for proc in procs:
        proc.join(timeout=60)
    granted = [out.get(timeout=5) for _ in procs]
    assert sum(granted) == pytest.approx(1.0)
    assert sum(1 for g in granted if g > 0) == 10


@pytest.mark.asyncio
async def test_live_trial_reserves_caps_and_settles(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setenv("GEMINI_API_KEY", "test-key")
    seen: dict[str, Any] = {}

    async def fake_run_agent_task(*args: Any, **kwargs: Any) -> Any:
        seen["max_cost_usd"] = args[3].max_cost_usd
        return SimpleNamespace(
            total_tokens=TokenUsage(prompt_tokens=1_000, completion_tokens=100, total_tokens=0),
            state=SimpleNamespace(value="completed"),
            iterations=1,
            error=None,
            tool_invocations=[],
        )

    monkeypatch.setattr(harbor_run, "run_agent_task", fake_run_agent_task)
    ledger_path = tmp_path / "ledger.json"
    SpendLedger(ledger_path, cap_usd=0.30).reserve(0.25)  # leaves $0.05

    result = await run_in_environment(
        "anything",
        SimpleNamespace(),
        HarborRunSettings(
            model_name="gemini-4-hydrogen",
            max_cost_usd=0.20,
            spend_ledger=str(ledger_path),
            spend_cap_usd=0.30,
        ),
        cfg=load_config(),
    )
    assert seen["max_cost_usd"] == pytest.approx(0.05)
    assert result.metadata["budget"]["spend_cap_usd"] == pytest.approx(0.30)
    entries = json.loads(ledger_path.read_text())["entries"]
    assert entries[-1]["status"] == "settled"
    assert entries[-1]["actual_usd"] == pytest.approx(result.cost_usd)


@pytest.mark.asyncio
async def test_exhausted_ledger_stops_before_any_model_call(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setenv("GEMINI_API_KEY", "test-key")

    async def must_not_run(*args: Any, **kwargs: Any) -> Any:
        raise AssertionError("the model must not be called")

    monkeypatch.setattr(harbor_run, "run_agent_task", must_not_run)
    ledger_path = tmp_path / "ledger.json"
    SpendLedger(ledger_path, cap_usd=0.10).reserve(0.10)
    with pytest.raises(SpendCapReachedError):
        await run_in_environment(
            "anything",
            SimpleNamespace(),
            HarborRunSettings(
                model_name="gemini-4-hydrogen",
                max_cost_usd=0.05,
                spend_ledger=str(ledger_path),
                spend_cap_usd=0.10,
            ),
            cfg=load_config(),
        )


@pytest.mark.asyncio
async def test_ledger_without_trial_cap_is_rejected(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setenv("GEMINI_API_KEY", "test-key")
    with pytest.raises(ValueError, match="spend_cap_usd and max_cost_usd"):
        await run_in_environment(
            "anything",
            SimpleNamespace(),
            HarborRunSettings(
                model_name="gemini-4-hydrogen",
                spend_ledger=str(tmp_path / "ledger.json"),
                spend_cap_usd=1.0,
            ),
            cfg=load_config(),
        )
