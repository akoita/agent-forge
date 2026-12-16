"""Replay this repository's history through the evaluator and score it.

Run from the repository root with full history::

    python -m plugins.software_factory.dogfood.replay --start b2619f7 --end <commit>

Each first-parent commit after ``--start`` becomes a candidate: its parent is
the base revision and its diff is the patch. The decisions and fact sources
come from ``records.json``. Every decision starts approved with the values at
``--start``. After each commit the maintainer is taken to have accepted the
merged values, so the approvals move forward.

The oracle says a decision needed review when the effective value of one of
its settings changed: the value in ``agent-forge.toml``, else the code default.
The output is deterministic JSON.
"""

from __future__ import annotations

import argparse
import json
import subprocess
import sys
from pathlib import Path
from typing import Any

from plugins.software_factory.dogfood import oracle
from plugins.software_factory.impact import evaluate_impact
from plugins.software_factory.inputs import PilotInputs
from plugins.software_factory.sources import resolve_sources

RECORDS = Path(__file__).with_name("records.json")


def _git(repo: Path, *args: str) -> str:
    return subprocess.run(  # noqa: S603 - fixed git argv
        ["git", "-C", str(repo), *args],  # noqa: S607
        capture_output=True,
        check=True,
        text=True,
        timeout=120,
    ).stdout


def _commits(repo: Path, start: str, end: str) -> list[tuple[str, str, str]]:
    lines = _git(
        repo, "log", "--first-parent", "--reverse", "--format=%H %P%x09%s", f"{start}..{end}"
    ).splitlines()
    result = []
    for line in lines:
        head, subject = line.split("\t", 1)
        sha, parent = head.split()[:2]
        result.append((sha, parent, subject))
    return result


def _setting(records: dict[str, Any], fact_id: str) -> str:
    source = next(s for s in records["fact_sources"] if s["id"] == fact_id)
    return str(source["pointer"]).removeprefix("/")


def _inputs(
    records: dict[str, Any], base: str, patch: str, approvals: dict[str, dict[str, Any]]
) -> PilotInputs:
    roles = {d["id"]: d["reviewer_role"] for d in records["decisions"]}
    return PilotInputs.model_validate(
        {
            "schema_version": "software-factory-input-v0",
            "baseline": {},
            "proposed": {},
            "requirements": records["requirements"],
            "decisions": records["decisions"],
            "checks": records["checks"],
            "fact_sources": records["fact_sources"],
            "prior_approvals": [
                {
                    "id": f"approved-{decision_id}",
                    "decision_id": decision_id,
                    "reviewer_role": roles[decision_id],
                    "reviewed_inputs": reviewed,
                }
                for decision_id, reviewed in sorted(approvals.items())
            ],
            "candidate": {"base_revision": base, "patch": patch, "check_id": "unit-tests"},
        }
    )


def _approve(
    records: dict[str, Any], values: dict[str, Any], approvals: dict[str, dict[str, Any]]
) -> None:
    for decision in records["decisions"]:
        if all(fact_id in values for fact_id in decision["fact_ids"]):
            approvals[decision["id"]] = {f: values[f] for f in decision["fact_ids"]}


def classify(reopened: bool, needed: bool | None) -> str:
    """Score one decision on one commit against the oracle."""
    if needed is None:
        return "unknown"
    if reopened:
        return "correct" if needed else "false"
    return "missed" if needed else "quiet"


def _needed(
    repo: Path, records: dict[str, Any], decision: dict[str, Any], parent: str, sha: str, mode: str
) -> tuple[bool | None, list[dict[str, Any]]]:
    changed = []
    for fact_id in decision["fact_ids"]:
        setting = _setting(records, fact_id)
        old = oracle.value(repo, parent, setting, mode=mode)
        new = oracle.value(repo, sha, setting, mode=mode)
        if oracle.UNKNOWN in (old, new):
            return None, []
        if type(old) is not type(new) or old != new:
            changed.append({"setting": setting, "old": old, "new": new})
    return bool(changed), changed


ORACLES = ("effective", "code")


def replay(repo: Path, start: str, end: str, records_path: Path = RECORDS) -> dict[str, Any]:
    """Replay the commits in ``start..end`` and return per-commit scores and totals."""
    records = json.loads(records_path.read_text(encoding="utf-8"))
    approvals: dict[str, dict[str, Any]] = {}
    rows = []
    totals: dict[str, dict[str, int]] = {mode: {} for mode in ORACLES}
    for sha, parent, subject in _commits(repo, start, end):
        patch = subprocess.run(  # noqa: S603 - fixed git argv
            ["git", "-C", str(repo), "diff", "--binary", "--full-index", parent, sha],  # noqa: S607
            capture_output=True,
            check=True,
            timeout=120,
        ).stdout.decode("utf-8", errors="surrogateescape")
        if not patch.strip():
            continue
        sourced = resolve_sources(_inputs(records, parent, patch, approvals), repo)
        if not approvals:
            _approve(records, sourced.inputs.baseline, approvals)
            sourced = resolve_sources(_inputs(records, parent, patch, approvals), repo)
        impact = evaluate_impact(
            sourced.inputs, unavailable=sourced.unavailable, notes=sourced.notes
        )
        decisions = []
        ordered = sorted(records["decisions"], key=lambda d: d["id"])
        for result, decision in zip(impact.decisions, ordered, strict=True):
            verdicts, changes = {}, {}
            for mode in ORACLES:
                needed, changed = _needed(repo, records, decision, parent, sha, mode)
                verdicts[mode] = classify(result.open, needed)
                changes[mode] = changed
                totals[mode][verdicts[mode]] = totals[mode].get(verdicts[mode], 0) + 1
            if set(verdicts.values()) != {"quiet"}:
                decisions.append(
                    {
                        "decision_id": result.decision_id,
                        "verdict": verdicts,
                        "reason": str(result.reason),
                        "facts": [f.to_dict() for f in result.facts if f.change != "unchanged"],
                        "value_changes": changes,
                    }
                )
        if decisions:
            rows.append({"commit": sha[:12], "subject": subject, "decisions": decisions})
        _approve(records, sourced.inputs.proposed, approvals)
    commit_count = len(_commits(repo, start, end))
    first, last = (_git(repo, "rev-parse", ref).strip()[:12] for ref in (start, end))
    return {
        "range": f"{first}..{last}",
        "commits": commit_count,
        "decisions": len(records["decisions"]),
        "records": records_path.name,
        "totals": {mode: dict(sorted(counts.items())) for mode, counts in totals.items()},
        "flagged_commits": rows,
    }


def main(argv: list[str] | None = None) -> int:
    """Print the replay result as JSON."""
    parser = argparse.ArgumentParser(prog="python -m plugins.software_factory.dogfood.replay")
    parser.add_argument("--repo", type=Path, default=Path())
    parser.add_argument("--start", required=True, help="commit whose settings start approved")
    parser.add_argument("--end", default="HEAD")
    parser.add_argument("--records", type=Path, default=RECORDS, help="decision records JSON")
    args = parser.parse_args(argv)
    result = replay(args.repo.resolve(), args.start, args.end, args.records)
    sys.stdout.write(json.dumps(result, indent=2, ensure_ascii=False) + "\n")
    return 0


if __name__ == "__main__":
    sys.exit(main())
