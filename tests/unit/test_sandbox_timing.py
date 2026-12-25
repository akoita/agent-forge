"""The sandbox timing eval: its report, and one short real run (#883)."""

from __future__ import annotations

import pytest

from agent_forge.eval import sandbox_timing
from agent_forge.eval.sandbox_timing import Timing, TimingReport, render_markdown


def test_the_report_gives_median_fastest_and_slowest_per_launcher() -> None:
    report = TimingReport(
        starts=3,
        runs=3,
        timings=[
            Timing("bwrap", "start the sandbox", [30.0, 20.0, 40.0]),
            Timing("forge", "start the sandbox", [5.0, 4.0, 9.0]),
        ],
    )
    assert report.median("forge", "start the sandbox") == 5.0
    assert report.median("forge", "missing") is None
    assert render_markdown(report).splitlines()[-3:] == [
        "| Step | bwrap | forge |",
        "| --- | --- | --- |",
        "| start the sandbox | 30.0 (20.0 to 40.0) | 5.0 (4.0 to 9.0) |",
    ]


def test_an_unknown_launcher_is_refused() -> None:
    with pytest.raises(SystemExit):
        sandbox_timing.main(["--launcher", "other"])
