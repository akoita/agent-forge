"""Exercise the same JSON file loader that downstream pilot code will use."""

# ruff: noqa: S101

import json
from pathlib import Path
from typing import Any

import pytest

from plugins.software_factory.inputs import InputError, load_inputs

FIXTURES = Path(__file__).resolve().parents[1] / "fixtures"


@pytest.fixture
def sample() -> dict[str, Any]:
    return json.loads((FIXTURES / "price-only.json").read_text(encoding="utf-8"))


@pytest.mark.parametrize(
    ("scenario", "changed_facts"),
    [
        ("price-only", {"price_microusd"}),
        ("retention-only", {"retention_days"}),
        ("unrelated", set()),
    ],
)
def test_load_provider_fixture(scenario: str, changed_facts: set[str]) -> None:
    case = load_inputs(FIXTURES / f"{scenario}.json")

    assert {
        key for key, value in case.baseline.items() if case.proposed[key] != value
    } == changed_facts
    assert [(d.id, d.fact_ids, d.reviewer_role) for d in case.decisions] == [
        ("budget", ["price_microusd"], "budget-owner"),
        ("data-handling", ["retention_days"], "data-reviewer"),
    ]
    assert [a.reviewed_inputs for a in case.prior_approvals] == [
        {"price_microusd": 1000},
        {"retention_days": 7},
    ]
    assert case.candidate.check_id == case.checks[0].id
    assert case.checks[0].command == "python -m pytest -q"


def test_expected_candidate_is_independent_of_saved_evidence() -> None:
    case = load_inputs(FIXTURES / "unrelated.json")
    report = json.loads((FIXTURES / "wrong-revision.run.json").read_text(encoding="utf-8"))
    evidence = report["verification"]

    assert evidence["base_revision"] != case.candidate.base_revision
    assert evidence["patch"].encode("utf-8") == case.candidate.patch_bytes
    assert evidence["command"] == case.checks[0].command
    assert evidence["reason"] == "verified"


def test_loader_preserves_exact_patch_bytes_and_stale_approval(
    tmp_path: Path, sample: dict[str, Any]
) -> None:
    source = tmp_path / "candidate.json"
    sample["candidate"]["patch"] = "diff --git a/file b/file\r\n+caf\u00e9\udcff\r\n"
    sample["prior_approvals"][0]["reviewed_inputs"]["price_microusd"] = 900
    source.write_text(json.dumps(sample), encoding="utf-8")

    case = load_inputs(source)

    assert case.candidate.patch_bytes == b"diff --git a/file b/file\r\n+caf\xc3\xa9\xff\r\n"
    assert case.prior_approvals[0].reviewed_inputs == {"price_microusd": 900}


def test_loader_allows_added_and_removed_facts(tmp_path: Path, sample: dict[str, Any]) -> None:
    source = tmp_path / "facts.json"
    sample["proposed"] = {"retention_days": 7, "region": "eu"}
    sample["decisions"][1]["fact_ids"].append("region")
    sample["prior_approvals"][1]["reviewed_inputs"]["region"] = "eu"
    source.write_text(json.dumps(sample), encoding="utf-8")

    case = load_inputs(source)

    assert case.baseline.keys() - case.proposed.keys() == {"price_microusd"}
    assert case.proposed.keys() - case.baseline.keys() == {"region"}


@pytest.mark.parametrize("collection", ["requirements", "decisions", "checks", "prior_approvals"])
def test_rejects_duplicate_record_ids(
    tmp_path: Path, sample: dict[str, Any], collection: str
) -> None:
    source = tmp_path / "duplicate.json"
    sample[collection].append(sample[collection][0])
    source.write_text(json.dumps(sample), encoding="utf-8")

    with pytest.raises(InputError, match=rf"{collection}: duplicate ID"):
        load_inputs(source)


@pytest.mark.parametrize(
    ("location", "value", "message"),
    [
        (("schema_version",), "software-factory-input-v1", "schema_version"),
        (("candidate", "base_revision"), "HEAD", r"candidate\.base_revision"),
        (("candidate", "patch"), " ", r"candidate\.patch"),
        (("candidate", "patch"), "\ud800", "encodable as UTF-8"),
        (("candidate", "check_id"), "unknown", "candidate.check_id: unknown IDs unknown"),
        (("checks", 0, "command"), "", r"checks\.0\.command"),
        (("baseline", "price_microusd"), 1.5, r"baseline\.price_microusd"),
        (("decisions", 0, "requirement_ids"), ["unknown"], "requirement_ids: unknown IDs"),
        (("decisions", 0, "check_ids"), ["unknown"], "check_ids: unknown IDs"),
        (("decisions", 0, "fact_ids"), ["unknown"], "fact_ids: unknown IDs"),
        (("decisions", 0, "fact_ids"), ["price_microusd", "price_microusd"], "duplicate reference"),
        (("prior_approvals", 0, "decision_id"), "unknown", "decision_id: unknown IDs"),
        (
            ("prior_approvals", 0, "reviewer_role"),
            "data-reviewer",
            "reviewer_role must match decision",
        ),
        (
            ("prior_approvals", 0, "reviewed_inputs"),
            {"retention_days": 7},
            "reviewed_inputs must cover",
        ),
        (("candidate", "command"), "unapproved-command", "Extra inputs are not permitted"),
    ],
)
def test_rejects_invalid_records(
    tmp_path: Path,
    sample: dict[str, Any],
    location: tuple[str | int, ...],
    value: object,
    message: str,
) -> None:
    record: Any = sample
    for key in location[:-1]:
        record = record[key]
    record[location[-1]] = value
    source = tmp_path / "invalid.json"
    source.write_text(json.dumps(sample), encoding="utf-8")

    with pytest.raises(InputError, match=message) as error:
        load_inputs(source)
    assert source.name in str(error.value)


@pytest.mark.parametrize(
    ("contents", "message"),
    [
        ("{", "line 1 column 2"),
        ('{"baseline":{"price":10,"price":20}}', "duplicate JSON key 'price'"),
        ('{"baseline":{"price":NaN}}', "NaN is not a valid JSON value"),
    ],
)
def test_rejects_malformed_json(tmp_path: Path, contents: str, message: str) -> None:
    source = tmp_path / "bad.json"
    source.write_text(contents, encoding="utf-8")

    with pytest.raises(InputError, match=message):
        load_inputs(source)
