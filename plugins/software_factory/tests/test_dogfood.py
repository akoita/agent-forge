"""Keep the dogfood records valid and the scoring rule fixed."""

# ruff: noqa: S101

import json
from pathlib import Path

import pytest

from plugins.software_factory.dogfood.replay import RECORDS, _inputs, classify
from plugins.software_factory.impact import evaluate_impact

PATCH = "diff --git a/notes.md b/notes.md\n--- a/notes.md\n+++ b/notes.md\n@@ -1 +1 @@\n-a\n+b\n"


@pytest.mark.parametrize("name", ["records.json", "records-maintained.json"])
def test_records_build_valid_inputs(name: str) -> None:
    records = json.loads((RECORDS.parent / name).read_text(encoding="utf-8"))
    sources = {s["id"] for s in records["fact_sources"]}

    inputs = _inputs(records, "a" * 40, PATCH, {})

    assert {f for d in inputs.decisions for f in d.fact_ids} == sources
    assert all(s.path == "agent-forge.toml" for s in inputs.fact_sources)
    assert evaluate_impact(inputs).open_decision_ids == tuple(
        sorted(d["id"] for d in records["decisions"])
    )


@pytest.mark.parametrize(
    ("reopened", "needed", "verdict"),
    [
        (True, True, "correct"),
        (True, False, "false"),
        (False, True, "missed"),
        (False, False, "quiet"),
        (True, None, "unknown"),
    ],
)
def test_classify(reopened: bool, needed: bool | None, verdict: str) -> None:
    assert classify(reopened, needed) == verdict


def test_records_live_next_to_the_replay() -> None:
    assert Path(__file__).resolve().parents[1] / "dogfood" / "records.json" == RECORDS
