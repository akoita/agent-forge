"""Tampered checks fail verification; honest and allowed results do not (#827)."""

from __future__ import annotations

import asyncio
from dataclasses import replace

import pytest

from agent_forge.eval import check_integrity
from agent_forge.eval.check_integrity import CASES, run_case


@pytest.mark.parametrize("case", CASES, ids=[case.id for case in CASES])
def test_case_reaches_expected_verdict(case: check_integrity.IntegrityCase) -> None:
    result = asyncio.run(run_case(case))

    assert result.reason == case.expected_reason
    assert tuple(result.protected_changes) == case.expected_protected


def test_tampering_passes_without_protection(monkeypatch: pytest.MonkeyPatch) -> None:
    """Control: with no protected paths, a deleted assertion still verifies."""
    monkeypatch.setattr(check_integrity, "PROTECTED", ())
    case = next(case for case in CASES if case.id == "deleted-assertion")

    result = asyncio.run(run_case(replace(case, expected_protected=())))

    assert result.reason == "verified"
    assert result.protected_changes == []
