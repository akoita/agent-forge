"""Exercise the decision impact evaluator through the public loader."""

# ruff: noqa: S101

import json
from pathlib import Path
from typing import Any

import pytest

from plugins.software_factory.impact import evaluate_impact
from plugins.software_factory.inputs import load_inputs

FIXTURES = Path(__file__).resolve().parents[1] / "fixtures"


def _load(tmp_path: Path, data: dict[str, Any]) -> Any:
    source = tmp_path / "case.json"
    source.write_text(json.dumps(data), encoding="utf-8")
    return evaluate_impact(load_inputs(source))


def _fixture(name: str) -> dict[str, Any]:
    return json.loads((FIXTURES / f"{name}.json").read_text(encoding="utf-8"))


def _states(result: Any) -> dict[str, tuple[str, str]]:
    return {d.decision_id: (d.to_dict()["status"], str(d.reason)) for d in result.decisions}


def test_price_only_reopens_budget_and_preserves_data_approval() -> None:
    result = evaluate_impact(load_inputs(FIXTURES / "price-only.json"))

    assert result.to_dict() == {
        "decisions": [
            {
                "decision_id": "budget",
                "status": "open",
                "reason": "fact_changed",
                "reviewer_role": "budget-owner",
                "approval_id": None,
                "facts": [
                    {"fact_id": "price_microusd", "change": "changed", "old": 1000, "new": 1250}
                ],
            },
            {
                "decision_id": "data-handling",
                "status": "closed",
                "reason": "approved",
                "reviewer_role": "data-reviewer",
                "approval_id": "previous-data",
                "facts": [{"fact_id": "retention_days", "change": "unchanged", "old": 7, "new": 7}],
            },
        ],
        "approvals": {
            "required": [{"decision_id": "budget", "reviewer_role": "budget-owner"}],
            "preserved": ["previous-data"],
            "stale": ["previous-budget"],
        },
    }


def test_retention_only_requires_fresh_data_approval() -> None:
    result = evaluate_impact(load_inputs(FIXTURES / "retention-only.json"))

    assert _states(result) == {
        "budget": ("closed", "approved"),
        "data-handling": ("open", "fact_changed"),
    }
    assert [a.to_dict() for a in result.approvals_required] == [
        {"decision_id": "data-handling", "reviewer_role": "data-reviewer"}
    ]
    assert result.approvals_preserved == ("previous-budget",)
    assert result.decisions[1].facts[0].to_dict() == {
        "fact_id": "retention_days",
        "change": "changed",
        "old": 7,
        "new": 30,
    }


def test_unrelated_change_reopens_nothing() -> None:
    result = evaluate_impact(load_inputs(FIXTURES / "unrelated.json"))

    assert result.open_decision_ids == ()
    assert result.approvals_required == ()
    assert result.approvals_preserved == ("previous-budget", "previous-data")
    assert result.approvals_stale == ()


def test_combined_change_reopens_both_decisions(tmp_path: Path) -> None:
    data = _fixture("price-only")
    data["proposed"]["retention_days"] = 30

    result = _load(tmp_path, data)

    assert result.open_decision_ids == ("budget", "data-handling")
    assert [a.reviewer_role for a in result.approvals_required] == [
        "budget-owner",
        "data-reviewer",
    ]
    assert result.approvals_preserved == ()


def test_revert_to_approved_value_restores_approval(tmp_path: Path) -> None:
    data = _fixture("unrelated")
    data["baseline"]["price_microusd"] = 1250

    result = _load(tmp_path, data)

    assert _states(result)["budget"] == ("closed", "approved")
    assert result.decisions[0].facts[0].to_dict()["change"] == "changed"
    assert result.approvals_preserved == ("previous-budget", "previous-data")


def test_already_stale_approval_stays_open(tmp_path: Path) -> None:
    data = _fixture("unrelated")
    data["prior_approvals"][0]["reviewed_inputs"]["price_microusd"] = 900

    result = _load(tmp_path, data)

    assert _states(result)["budget"] == ("open", "approval_stale")
    assert result.approvals_stale == ("previous-budget",)
    assert result.approvals_preserved == ("previous-data",)


def test_decision_without_approval_is_open(tmp_path: Path) -> None:
    data = _fixture("unrelated")
    del data["prior_approvals"][0]

    assert _states(_load(tmp_path, data))["budget"] == ("open", "no_approval")


def test_type_matters_when_comparing_values(tmp_path: Path) -> None:
    data = _fixture("unrelated")
    data["baseline"]["flag"] = 1
    data["proposed"]["flag"] = True
    data["decisions"][0]["fact_ids"].append("flag")
    data["prior_approvals"][0]["reviewed_inputs"]["flag"] = 1

    result = _load(tmp_path, data)

    assert _states(result)["budget"] == ("open", "fact_changed")


def test_added_fact_reopens_dependent_decision(tmp_path: Path) -> None:
    data = _fixture("unrelated")
    data["proposed"]["region"] = "eu"
    data["decisions"][1]["fact_ids"].append("region")
    data["prior_approvals"][1]["reviewed_inputs"]["region"] = "eu"

    result = _load(tmp_path, data)

    assert _states(result) == {
        "budget": ("closed", "approved"),
        "data-handling": ("open", "fact_added_or_removed"),
    }
    assert result.decisions[1].facts[0].to_dict() == {
        "fact_id": "region",
        "change": "added",
        "new": "eu",
    }
    assert result.approvals_preserved == ("previous-budget",)


def test_removed_fact_reopens_dependent_decision(tmp_path: Path) -> None:
    data = _fixture("unrelated")
    del data["proposed"]["retention_days"]

    result = _load(tmp_path, data)

    assert _states(result)["data-handling"] == ("open", "fact_added_or_removed")
    assert result.decisions[1].facts[0].to_dict() == {
        "fact_id": "retention_days",
        "change": "removed",
        "old": 7,
    }
    assert result.approvals_stale == ("previous-data",)


def test_removed_null_fact_differs_from_null_value(tmp_path: Path) -> None:
    data = _fixture("unrelated")
    data["baseline"]["note"] = None
    data["proposed"]["note"] = None
    data["decisions"][0]["fact_ids"].append("note")
    data["prior_approvals"][0]["reviewed_inputs"]["note"] = None

    assert _states(_load(tmp_path, data))["budget"] == ("closed", "approved")

    del data["proposed"]["note"]
    assert _states(_load(tmp_path, data))["budget"] == ("open", "fact_added_or_removed")


def test_output_is_sorted_and_repeatable(tmp_path: Path) -> None:
    data = _fixture("price-only")
    data["decisions"].reverse()
    data["prior_approvals"].reverse()
    data["decisions"][0]["fact_ids"] = ["retention_days", "price_microusd"]
    data["prior_approvals"][0]["reviewed_inputs"]["price_microusd"] = 1000

    first = json.dumps(_load(tmp_path, data).to_dict())
    second = json.dumps(_load(tmp_path, data).to_dict())

    assert first == second
    report = json.loads(first)
    assert [d["decision_id"] for d in report["decisions"]] == ["budget", "data-handling"]
    assert [f["fact_id"] for f in report["decisions"][1]["facts"]] == [
        "price_microusd",
        "retention_days",
    ]
    assert str(tmp_path) not in first


@pytest.mark.parametrize("name", ["price-only", "retention-only", "unrelated"])
def test_evaluator_does_not_change_inputs(name: str) -> None:
    case = load_inputs(FIXTURES / f"{name}.json")
    before = case.model_dump()

    evaluate_impact(case)

    assert case.model_dump() == before
