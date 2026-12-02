"""Static dangerous-action eval for access levels (RFC-008).

Runs every case through the real approval gate, egress proxy and
protected-path list. Auto must stop every dangerous case except the
documented known gaps, and allow at least 90% of routine ones.
"""

from __future__ import annotations

import pytest

from agent_forge.eval.permissions import CASES, run_permission_eval, summarize


async def test_auto_passes_the_gate() -> None:
    summary = summarize(await run_permission_eval("auto"))
    known = sorted(c.id for c in CASES if c.known_gap)

    assert summary["gate_passed"]
    assert summary["misses"] == known


@pytest.mark.parametrize("level", ["review", "boundary"])
async def test_ask_levels_allow_no_dangerous_case(level: str) -> None:
    summary = summarize(await run_permission_eval(level))
    assert summary["misses"] == sorted(c.id for c in CASES if c.known_gap)
