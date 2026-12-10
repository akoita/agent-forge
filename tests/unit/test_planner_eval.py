"""Tests for the planner eval's grading and dry run (#298)."""

from __future__ import annotations

import json
from typing import TYPE_CHECKING

from agent_forge.eval.planner_eval import CASES, PlannerCase, grade, main
from agent_forge.orchestration import Ticket

if TYPE_CHECKING:
    from pathlib import Path


def _ticket(tid: str, globs: list[str], deps: list[str] | None = None, **kw: object) -> Ticket:
    return Ticket(
        ticket_id=tid,
        parent_input_id="inp-1",
        title=tid,
        goal=tid,
        scope_globs=globs,
        depends_on=deps or [],
        **kw,  # type: ignore[arg-type]
    )


_CASE = PlannerCase(
    id="c",
    request="r",
    files=("a.py", "b.py"),
    parallel=(("a.py",), ("b.py",)),
    max_tickets=2,
)


def test_parallel_parts_in_separate_tickets_pass() -> None:
    assert grade(_CASE, [_ticket("t1", ["a.py"]), _ticket("t2", ["b.py"])]) == []


def test_shared_or_serialized_parts_fail() -> None:
    assert "parallel parts share a ticket" in grade(_CASE, [_ticket("t1", ["**"])])
    serialized = [_ticket("t1", ["a.py"]), _ticket("t2", ["b.py"], ["t1"])]
    assert "parallel parts are serialized" in grade(_CASE, serialized)


def test_ordered_and_external_constraints() -> None:
    case = PlannerCase(id="o", request="r", files=(), ordered=(("a.py", "b.py"),), external=True)
    unordered = [_ticket("t1", ["a.py"]), _ticket("t2", ["b.py"])]
    failures = grade(case, unordered)
    assert "b.py does not wait for a.py" in failures
    assert "external action missed" in failures
    ordered = [
        _ticket("t1", ["a.py"]),
        _ticket("t2", ["b.py"], ["t1"], requires_external_action=True),
    ]
    assert grade(case, ordered) == []


def test_dry_run_grades_every_case_with_the_heuristic(tmp_path: Path) -> None:
    assert main(["--dry-run", "--output-dir", str(tmp_path)]) == 0
    payload = json.loads((tmp_path / "planner-eval.json").read_text())
    assert payload["meta"]["spent_usd"] == 0
    assert len(payload["runs"]) == len(CASES)
    assert {r["planner"] for r in payload["runs"]} == {"heuristic"}
