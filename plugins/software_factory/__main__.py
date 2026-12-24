"""Offline Software Factory pilot command.

Run from a repository checkout::

    python -m plugins.software_factory --inputs CASE.json [--report RUN.json] [--repo PATH]
        [--run-probes]

Exit codes: ``0`` clear, ``1`` a decision is open or a check is blocked or
not evaluated, ``2`` an input or evidence file is invalid.
"""

from __future__ import annotations

import argparse
import sys
from pathlib import Path

from plugins.software_factory.evidence import EvidenceError, load_report
from plugins.software_factory.inputs import InputError, load_inputs
from plugins.software_factory.probes import (
    DEFAULT_TIMEOUT_SECONDS,
    resolve_probes,
    sandbox_runner,
)
from plugins.software_factory.report import build_report, render_report
from plugins.software_factory.sources import SourceError, resolve_sources

EXIT_CLEAR = 0
EXIT_ATTENTION = 1
EXIT_INVALID = 2


def _parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        prog="python -m plugins.software_factory",
        description=(
            "Report which decisions a change reopens, which approvals hold, and whether "
            "saved Verified Run evidence clears the required checks. Runs offline."
        ),
    )
    parser.add_argument(
        "--inputs", required=True, type=Path, help="software-factory-input-v0 JSON file"
    )
    parser.add_argument(
        "--report",
        type=Path,
        help="saved agent-forge run report (agent-forge-run-result-v1); omit if none",
    )
    parser.add_argument(
        "--repo",
        type=Path,
        default=Path(),
        help="Git repository to read sourced facts from (default: current directory)",
    )
    parser.add_argument(
        "--run-probes",
        action="store_true",
        help=(
            "run each fact probe command in the sandbox, network off, at the base revision "
            "and with the patch; without it probed facts are unavailable"
        ),
    )
    parser.add_argument(
        "--probe-timeout",
        type=int,
        default=DEFAULT_TIMEOUT_SECONDS,
        help=f"seconds each probe run may take (default: {DEFAULT_TIMEOUT_SECONDS})",
    )
    return parser


def main(argv: list[str] | None = None) -> int:
    """Run the command and return its exit code."""
    args = _parser().parse_args(argv)
    try:
        inputs = load_inputs(args.inputs)
        run_report = load_report(args.report) if args.report is not None else None
        sourced = resolve_sources(inputs, args.repo)
        runner = sandbox_runner(args.probe_timeout) if args.run_probes else None
        sourced, probes = resolve_probes(sourced, args.repo, runner)
    except (InputError, EvidenceError, SourceError) as exc:
        print(f"error: {exc}", file=sys.stderr)
        return EXIT_INVALID
    report = build_report(inputs, run_report, sourced, probes)
    sys.stdout.write(render_report(report))
    return EXIT_CLEAR if report["summary"]["clear"] else EXIT_ATTENTION


if __name__ == "__main__":
    sys.exit(main())
