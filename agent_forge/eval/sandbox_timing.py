"""Timing eval: how long the Linux OS sandbox takes to start and to run a command.

Each launcher starts a sandbox on the same throwaway project and runs the same
commands. The report gives the median and the spread per launcher, so the
stop rule of RFC-016 ("halves sandbox startup time") can be checked (#883).

Run: ``python -m agent_forge.eval.sandbox_timing --launcher bwrap --launcher forge``
"""

from __future__ import annotations

import argparse
import asyncio
import json
import statistics
import subprocess
import tempfile
import time
from dataclasses import asdict, dataclass, field
from pathlib import Path
from typing import TYPE_CHECKING

from agent_forge.eval.sandbox_diff import launchers
from agent_forge.host_programs import program_path
from agent_forge.sandbox.base import SandboxConfig

if TYPE_CHECKING:
    from collections.abc import Callable

    from agent_forge.sandbox.base import Sandbox

#: What is timed inside a started sandbox, by name.
COMMANDS: dict[str, str] = {
    "true": "true",
    "read a file": "cat README.md > /dev/null",
    "list the project": "ls -R . > /dev/null",
}


@dataclass(frozen=True)
class Timing:
    """One measured step for one launcher, in milliseconds."""

    launcher: str
    step: str
    samples: list[float] = field(default_factory=list)

    @property
    def median(self) -> float:
        """The middle sample."""
        return statistics.median(self.samples)

    @property
    def low(self) -> float:
        """The fastest sample."""
        return min(self.samples)

    @property
    def high(self) -> float:
        """The slowest sample."""
        return max(self.samples)


@dataclass(frozen=True)
class TimingReport:
    """Every timing of one run, with what was run."""

    starts: int
    runs: int
    timings: list[Timing]

    def median(self, launcher: str, step: str) -> float | None:
        """The median of *step* for *launcher*, or ``None`` when it was not run."""
        for timing in self.timings:
            if (timing.launcher, timing.step) == (launcher, step):
                return timing.median
        return None


def _project(folder: Path) -> str:
    """A small git project: what a sandbox usually starts on."""
    (folder / "README.md").write_text("# timing\n", encoding="utf-8")
    (folder / "src").mkdir()
    for index in range(20):
        (folder / "src" / f"module_{index}.py").write_text("VALUE = 1\n", encoding="utf-8")
    subprocess.run([program_path("git"), "init", "-q", str(folder)], check=True)  # noqa: S603
    return str(folder)


def _elapsed_ms(began: float) -> float:
    return (time.perf_counter() - began) * 1000


async def _timed_exec(sandbox: Sandbox, command: str) -> float:
    began = time.perf_counter()
    await sandbox.exec(command)
    return _elapsed_ms(began)


async def _measure(
    name: str, factory: Callable[[], Sandbox], repo: str, *, starts: int, runs: int
) -> list[Timing]:
    config = SandboxConfig(backend="bwrap", network_enabled=False)
    start = Timing(name, "start the sandbox")
    first = Timing(name, "first command after the start")
    steps = {label: Timing(name, f"command: {label}") for label in COMMANDS}
    for round_index in range(starts):
        sandbox = factory()
        began = time.perf_counter()
        await sandbox.start(repo, config)
        start.samples.append(_elapsed_ms(began))
        try:
            first.samples.append(await _timed_exec(sandbox, "true"))
            if round_index:
                continue
            for label, command in COMMANDS.items():
                for _ in range(runs):
                    steps[label].samples.append(await _timed_exec(sandbox, command))
        finally:
            await sandbox.stop()
    return [start, first, *steps.values()]


async def run_timing(names: list[str], *, starts: int = 10, runs: int = 30) -> TimingReport:
    """Time each launcher in *names* on one throwaway project.

    Args:
        names: Launcher names from :func:`agent_forge.eval.sandbox_diff.launchers`.
        starts: Sandboxes started per launcher.
        runs: Times each command runs in the first sandbox.
    """
    available = launchers()
    timings: list[Timing] = []
    with tempfile.TemporaryDirectory(prefix="af-timing-") as scratch:
        repo = _project(Path(scratch))
        for name in names:
            timings.extend(await _measure(name, available[name], repo, starts=starts, runs=runs))
    return TimingReport(starts=starts, runs=runs, timings=timings)


def render_markdown(report: TimingReport) -> str:
    """The report as a table: one row per step, median with fastest and slowest."""
    names = list(dict.fromkeys(t.launcher for t in report.timings))
    steps = list(dict.fromkeys(t.step for t in report.timings))
    by_key = {(t.launcher, t.step): t for t in report.timings}
    lines = [
        "# Sandbox timing",
        "",
        f"Median in milliseconds (fastest to slowest). {report.starts} starts per launcher, "
        f"{report.runs} runs per command.",
        "",
        "| Step | " + " | ".join(names) + " |",
        "| --- | " + " | ".join("---" for _ in names) + " |",
    ]
    for step in steps:
        cells = []
        for name in names:
            timing = by_key[(name, step)]
            cells.append(f"{timing.median:.1f} ({timing.low:.1f} to {timing.high:.1f})")
        lines.append(f"| {step} | " + " | ".join(cells) + " |")
    return "\n".join(lines) + "\n"


def main(argv: list[str] | None = None) -> int:
    """CLI entry point."""
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument("--launcher", action="append", default=[], help="bwrap or forge; repeat")
    parser.add_argument("--starts", type=int, default=10)
    parser.add_argument("--runs", type=int, default=30)
    parser.add_argument("--report-dir", type=Path, default=None)
    args = parser.parse_args(argv)
    names = args.launcher or ["bwrap"]
    for name in names:
        if name not in launchers():
            parser.error(f"unknown launcher {name}; choose from {', '.join(launchers())}")
    report = asyncio.run(run_timing(names, starts=args.starts, runs=args.runs))
    text = render_markdown(report)
    print(text)
    if args.report_dir is not None:
        args.report_dir.mkdir(parents=True, exist_ok=True)
        (args.report_dir / "sandbox-timing.md").write_text(text, encoding="utf-8")
        (args.report_dir / "sandbox-timing.json").write_text(
            json.dumps(asdict(report), indent=1), encoding="utf-8"
        )
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
