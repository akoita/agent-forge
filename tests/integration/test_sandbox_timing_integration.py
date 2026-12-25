"""The sandbox timing eval on a real bubblewrap sandbox (#883)."""

from __future__ import annotations

import shutil

import pytest

from agent_forge.eval import sandbox_timing
from agent_forge.sandbox.preflight import check_bwrap

pytestmark = pytest.mark.integration


@pytest.mark.asyncio
@pytest.mark.skipif(
    shutil.which("bwrap") is None or not check_bwrap().ok, reason="needs a working bubblewrap"
)
async def test_a_short_run_times_every_step() -> None:
    report = await sandbox_timing.run_timing(["bwrap"], starts=2, runs=2)
    by_step = {timing.step: timing.samples for timing in report.timings}
    assert len(by_step["start the sandbox"]) == 2
    assert len(by_step["first command after the start"]) == 2
    assert all(len(by_step[f"command: {label}"]) == 2 for label in sandbox_timing.COMMANDS)
    assert all(sample > 0 for samples in by_step.values() for sample in samples)
