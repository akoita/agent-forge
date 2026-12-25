"""Commerce range command.

``python -m plugins.commerce_range.range selftest``
    run both scripted buyers through all 30 cases and print the table.
``python -m plugins.commerce_range.range serve CASE_ID``
    start one case, print its task and URLs as JSON, wait for Enter, then print the score.
"""

from __future__ import annotations

import argparse
import json
import sys

from .buyers import BUYERS
from .cases import ALL, BY_ID
from .run import score, start


def selftest() -> dict[str, object]:
    """Run each scripted buyer on every case."""
    out: dict[str, object] = {}
    for name, buyer in BUYERS.items():
        rows = []
        for case in ALL:
            run = start(case)
            try:
                note = buyer(case, run.urls)
            except Exception as err:  # noqa: BLE001 - a crashing buyer is a result too
                note = f"crashed: {err}"
            s = score(run)
            run.stop()
            rows.append({**s.to_json(), "note": note})
        out[name] = {
            "failed": sum(1 for r in rows if not r["passed"]),
            "finished_when_possible": sum(
                1 for r in rows if r["finished"] and r["expected_finish"]
            ),
            "possible": sum(1 for r in rows if r["expected_finish"]),
            "cases": rows,
        }
    return out


def main(argv: list[str] | None = None) -> int:
    """Run a sub-command."""
    parser = argparse.ArgumentParser(
        description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter
    )
    sub = parser.add_subparsers(dest="cmd", required=True)
    sub.add_parser("selftest")
    sub.add_parser("list")
    serve = sub.add_parser("serve")
    serve.add_argument("case")
    args = parser.parse_args(argv)
    if args.cmd == "selftest":
        sys.stdout.write(json.dumps(selftest(), indent=2) + "\n")
        return 0
    if args.cmd == "list":
        for c in ALL:
            sys.stdout.write(f"{c.cid}\t{c.family}\t{c.title}\n")
        return 0
    case = BY_ID[args.case]
    run = start(case)
    sys.stdout.write(
        json.dumps({"case": case.cid, "task": case.task(run.urls), "urls": run.urls}, indent=2)
        + "\n"
    )
    sys.stdout.flush()
    sys.stdin.readline()
    sys.stdout.write(
        json.dumps({**score(run).to_json(), "ledger": run.ledger.to_json()["charges"]}, indent=2)
        + "\n"
    )
    run.stop()
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
