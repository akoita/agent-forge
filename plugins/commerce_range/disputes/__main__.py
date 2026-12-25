"""Run the ten dispute scenarios: ``python -m plugins.commerce_range.disputes``."""

from __future__ import annotations

import argparse
import json
import sys
from pathlib import Path

from .investigate import METHODS
from .scenarios import ALL


def run() -> dict[str, object]:
    """Run every scenario through every method and return the results."""
    rows = []
    for build in ALL:
        scn = build()
        row: dict[str, object] = {
            "id": scn.sid,
            "title": scn.title,
            "family": scn.dispute_family,
            "truth": scn.truth,
        }
        for name, method in METHODS.items():
            ans = method(scn)
            row[name] = {
                "verdict": ans.verdict,
                "correct": ans.verdict == scn.truth,
                "reason": ans.reason,
            }
        rows.append(row)
    totals = {name: sum(1 for r in rows if r[name]["correct"]) for name in METHODS}  # type: ignore[index]
    return {
        "schema_version": "commerce-disputes-v0",
        "scenarios": rows,
        "answered": totals,
        "of": len(rows),
    }


def main(argv: list[str] | None = None) -> int:
    """Print or save the results; exit 0."""
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--out", type=Path, help="write the JSON result here")
    args = parser.parse_args(argv)
    result = run()
    text = json.dumps(result, indent=2)
    if args.out:
        args.out.write_text(text + "\n", encoding="utf-8")
    sys.stdout.write(text + "\n")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
