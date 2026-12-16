"""Exercise saved Verified Run evidence matching with synthetic reports."""

# ruff: noqa: S101

import copy
import json
from pathlib import Path
from typing import Any

import pytest

from plugins.software_factory.evidence import (
    CheckReason,
    CheckStatus,
    EvidenceError,
    evaluate_checks,
    load_report,
    match_report,
)
from plugins.software_factory.impact import evaluate_impact
from plugins.software_factory.inputs import load_inputs

FIXTURES = Path(__file__).resolve().parents[1] / "fixtures"


def _report(name: str) -> Any:
    return load_report(FIXTURES / f"{name}.run.json")


@pytest.mark.parametrize("case", ["price-only", "retention-only", "unrelated"])
def test_matching_report_satisfies_check(case: str) -> None:
    result = match_report(load_inputs(FIXTURES / f"{case}.json"), _report(case))

    assert result.to_dict() == {
        "check_id": "provider-check",
        "status": "satisfied",
        "reason": "verified",
        "detail": "report matches the candidate revision, patch and approved command",
        "mismatches": [],
        "evidence": "unsigned",
    }


@pytest.mark.parametrize(
    ("report", "mismatch"),
    [
        ("wrong-revision", "base_revision"),
        ("wrong-patch", "patch"),
        ("wrong-command", "command"),
    ],
)
def test_each_mismatch_blocks_a_successful_report(report: str, mismatch: str) -> None:
    result = match_report(load_inputs(FIXTURES / "unrelated.json"), _report(report))

    assert result.status is CheckStatus.BLOCKED
    assert result.reason is CheckReason.MISMATCH
    assert result.mismatches == (mismatch,)
    assert mismatch in result.detail


def test_mismatch_lists_every_differing_input() -> None:
    result = match_report(load_inputs(FIXTURES / "price-only.json"), _report("wrong-revision"))

    assert result.mismatches == ("base_revision", "patch")


def test_patch_bytes_compare_exactly() -> None:
    inputs = load_inputs(FIXTURES / "unrelated.json")
    report = _report("unrelated")
    report["verification"]["patch"] = report["verification"]["patch"].replace("\n", "\r\n")

    assert match_report(inputs, report).mismatches == ("patch",)


def _mutate(report: dict[str, Any], path: tuple[str, ...], value: object) -> dict[str, Any]:
    changed = copy.deepcopy(report)
    record = changed
    for key in path[:-1]:
        record = record[key]
    if value is _DELETE:
        del record[path[-1]]
    else:
        record[path[-1]] = value
    return changed


_DELETE = object()


@pytest.mark.parametrize(
    ("path", "value", "reason"),
    [
        (("schema_version",), "agent-forge-run-result-v2", CheckReason.UNSUPPORTED),
        (("schema_version",), _DELETE, CheckReason.MALFORMED),
        (("state",), "failed", CheckReason.FAILED),
        (("verification",), _DELETE, CheckReason.MALFORMED),
        (("verification",), [], CheckReason.MALFORMED),
        (("verification", "kind"), "artifact", CheckReason.UNSUPPORTED),
        (("verification", "patch"), "", CheckReason.FAILED),
        (("verification", "patch"), None, CheckReason.MALFORMED),
        (("verification", "base_revision"), _DELETE, CheckReason.MALFORMED),
        (("verification", "reason"), "check_failed", CheckReason.FAILED),
        (("verification", "exit_code"), 1, CheckReason.FAILED),
        (("verification", "exit_code"), False, CheckReason.FAILED),
        (("verification", "exit_code"), "0", CheckReason.FAILED),
        (("completion_contract",), {"passed": False}, CheckReason.FAILED),
        (("completion_contract",), {}, CheckReason.MALFORMED),
    ],
)
def test_unusable_report_stays_blocked(
    path: tuple[str, ...], value: object, reason: CheckReason
) -> None:
    inputs = load_inputs(FIXTURES / "unrelated.json")
    report = _mutate(_report("unrelated"), path, value)

    result = match_report(inputs, report)

    assert (result.status, result.reason) == (CheckStatus.BLOCKED, reason)


def test_passed_completion_contract_is_accepted() -> None:
    inputs = load_inputs(FIXTURES / "unrelated.json")
    report = _report("unrelated")
    report["completion_contract"] = {"passed": True, "clauses": []}

    assert match_report(inputs, report).satisfied


@pytest.mark.parametrize("report", [None, [], "report", 0])
def test_missing_or_non_object_report_is_blocked(report: object) -> None:
    result = match_report(load_inputs(FIXTURES / "unrelated.json"), report)

    assert result.status is CheckStatus.BLOCKED
    assert result.reason in {CheckReason.MISSING, CheckReason.MALFORMED}


def test_unreadable_report_file_raises(tmp_path: Path) -> None:
    source = tmp_path / "bad.run.json"
    source.write_text("{", encoding="utf-8")

    with pytest.raises(EvidenceError, match=r"bad\.run\.json"):
        load_report(source)
    with pytest.raises(EvidenceError, match=r"absent\.run\.json"):
        load_report(tmp_path / "absent.run.json")


def test_other_required_checks_are_not_evaluated(tmp_path: Path) -> None:
    data = json.loads((FIXTURES / "unrelated.json").read_text(encoding="utf-8"))
    data["checks"].append({"id": "lint-check", "command": "ruff check"})
    data["decisions"][1]["check_ids"].append("lint-check")
    source = tmp_path / "case.json"
    source.write_text(json.dumps(data), encoding="utf-8")

    results = evaluate_checks(load_inputs(source), _report("unrelated"))

    assert [(r.check_id, str(r.status)) for r in results] == [
        ("lint-check", "not_evaluated"),
        ("provider-check", "satisfied"),
    ]
    assert not results[0].satisfied


def test_blocked_evidence_leaves_approvals_unchanged() -> None:
    inputs = load_inputs(FIXTURES / "unrelated.json")
    before = evaluate_impact(inputs).to_dict()

    results = evaluate_checks(inputs, _report("wrong-revision"))

    assert [str(r.status) for r in results] == ["blocked"]
    assert evaluate_impact(inputs).to_dict() == before
    assert before["approvals"]["preserved"] == ["previous-budget", "previous-data"]
