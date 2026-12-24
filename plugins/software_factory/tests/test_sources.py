"""Read facts from a real temporary Git repository at the base and with the patch."""

# ruff: noqa: S101, S603, S607

import json
import subprocess
import sys
from pathlib import Path
from typing import Any

import pytest

from plugins.software_factory.impact import evaluate_impact
from plugins.software_factory.inputs import InputError, load_inputs
from plugins.software_factory.sources import SourceError, resolve_sources

ROOT = Path(__file__).resolve().parents[3]
FIXTURES = Path(__file__).resolve().parents[1] / "fixtures"
PROVIDER = '{\n  "price_microusd": 1000,\n  "retention_days": 7\n}\n'
SOURCES = [
    {"id": "price_microusd", "path": "provider.json", "pointer": "/price_microusd"},
    {"id": "retention_days", "path": "provider.json", "pointer": "/retention_days"},
]


def _git(repo: Path, *args: str) -> str:
    result = subprocess.run(
        ["git", "-C", str(repo), *args], capture_output=True, check=True, text=True
    )
    return result.stdout.strip()


@pytest.fixture
def repo(tmp_path: Path) -> Path:
    root = tmp_path / "repo"
    root.mkdir()
    _git(root, "init", "-q")
    _git(root, "config", "user.email", "test@example.invalid")
    _git(root, "config", "user.name", "Test")
    _git(root, "config", "commit.gpgsign", "false")
    (root / "provider.json").write_text(PROVIDER, encoding="utf-8")
    (root / "notes.md").write_text("Example notes\n", encoding="utf-8")
    _git(root, "add", ".")
    _git(root, "commit", "-q", "-m", "base")
    return root


def _sourced_case(repo: Path, name: str, **changes: Any) -> dict[str, Any]:
    data = json.loads((FIXTURES / f"{name}.json").read_text(encoding="utf-8"))
    data["candidate"]["base_revision"] = _git(repo, "rev-parse", "HEAD")
    data["baseline"], data["proposed"] = {}, {}
    data["fact_sources"] = json.loads(json.dumps(SOURCES))
    data.update(changes)
    return data


def _resolve(tmp_path: Path, repo: Path, data: dict[str, Any]) -> Any:
    source = tmp_path / "case.json"
    source.write_text(json.dumps(data), encoding="utf-8")
    sourced = resolve_sources(load_inputs(source), repo)
    impact = evaluate_impact(sourced.inputs, unavailable=sourced.unavailable, notes=sourced.notes)
    return sourced, impact.to_dict()


def _decisions(report: dict[str, Any]) -> dict[str, tuple[str, str]]:
    return {d["decision_id"]: (d["status"], d["reason"]) for d in report["decisions"]}


@pytest.mark.parametrize("name", ["price-only", "retention-only", "unrelated"])
def test_v0_cases_give_the_same_result_with_sourced_facts(
    tmp_path: Path, repo: Path, name: str
) -> None:
    declared = evaluate_impact(load_inputs(FIXTURES / f"{name}.json")).to_dict()

    sourced, report = _resolve(tmp_path, repo, _sourced_case(repo, name))

    assert report == declared
    assert sourced.unavailable == {}
    assert _git(repo, "status", "--porcelain") == ""


def test_patch_reopens_decision_even_when_declared_facts_are_empty(
    tmp_path: Path, repo: Path
) -> None:
    _, report = _resolve(tmp_path, repo, _sourced_case(repo, "price-only"))

    assert _decisions(report)["budget"] == ("open", "fact_changed")
    assert report["decisions"][0]["facts"][0] == {
        "fact_id": "price_microusd",
        "change": "changed",
        "old": 1000,
        "new": 1250,
    }


@pytest.mark.parametrize(
    ("side", "value", "message"),
    [
        ("proposed", 1000, "declared proposed value 1000 but the repository has 1250"),
        ("baseline", 900, "declared baseline value 900 but the repository has 1000"),
        ("baseline", "1000", "declared baseline value '1000' but the repository has 1000"),
    ],
)
def test_declared_value_that_disagrees_is_rejected(
    tmp_path: Path, repo: Path, side: str, value: object, message: str
) -> None:
    data = _sourced_case(repo, "price-only")
    data[side] = {"price_microusd": value}

    with pytest.raises(SourceError, match=rf"fact price_microusd: {message}"):
        _resolve(tmp_path, repo, data)


def test_declared_value_that_agrees_is_accepted(tmp_path: Path, repo: Path) -> None:
    data = _sourced_case(repo, "price-only")
    data["baseline"] = {"price_microusd": 1000}
    data["proposed"] = {"price_microusd": 1250}

    _, report = _resolve(tmp_path, repo, data)

    assert _decisions(report)["budget"] == ("open", "fact_changed")


def test_missing_file_leaves_decision_open(tmp_path: Path, repo: Path) -> None:
    data = _sourced_case(repo, "unrelated")
    data["fact_sources"][1]["path"] = "terms/provider.json"

    _, report = _resolve(tmp_path, repo, data)

    assert _decisions(report)["data-handling"] == ("open", "source_unavailable")
    assert report["decisions"][1]["facts"][0] == {
        "fact_id": "retention_days",
        "change": "unavailable",
        "note": "terms/provider.json does not exist at the base revision; "
        "terms/provider.json does not exist at the proposed revision",
    }
    assert _decisions(report)["budget"] == ("closed", "approved")
    assert "previous-budget" in report["approvals"]["preserved"]


def test_value_added_by_the_patch_is_reported_with_a_note(tmp_path: Path, repo: Path) -> None:
    patch = _patch(
        repo, PROVIDER.replace('"retention_days": 7\n', '"retention_days": 7,\n  "region": "eu"\n')
    )
    data = _sourced_case(repo, "unrelated")
    data["candidate"]["patch"] = patch
    data["fact_sources"].append({"id": "region", "path": "provider.json", "pointer": "/region"})
    data["decisions"][1]["fact_ids"].append("region")
    data["prior_approvals"][1]["reviewed_inputs"]["region"] = "eu"

    _, report = _resolve(tmp_path, repo, data)

    assert _decisions(report)["data-handling"] == ("open", "fact_added_or_removed")
    assert report["decisions"][1]["facts"][0] == {
        "fact_id": "region",
        "change": "added",
        "new": "eu",
        "note": "'/region' does not exist in provider.json at the base revision",
    }


def test_patch_that_does_not_apply_leaves_sourced_decisions_open(
    tmp_path: Path, repo: Path
) -> None:
    data = _sourced_case(repo, "price-only")
    data["candidate"]["patch"] = data["candidate"]["patch"].replace("1000", "1111")

    sourced, report = _resolve(tmp_path, repo, data)

    assert _decisions(report) == {
        "budget": ("open", "source_unavailable"),
        "data-handling": ("open", "source_unavailable"),
    }
    assert sourced.unavailable["price_microusd"].startswith(
        "the candidate patch does not apply to "
    )
    assert report["approvals"]["preserved"] == []


def test_unsupported_value_type_is_unavailable(tmp_path: Path, repo: Path) -> None:
    data = _sourced_case(repo, "unrelated")
    data["fact_sources"][0]["pointer"] = ""

    sourced, report = _resolve(tmp_path, repo, data)

    assert _decisions(report)["budget"] == ("open", "source_unavailable")
    assert "is a dict" in sourced.unavailable["price_microusd"]


def test_toml_source_and_pointer_escapes(tmp_path: Path, repo: Path) -> None:
    (repo / "limits.toml").write_text('["a/b"]\n"c~d" = 30\n', encoding="utf-8")
    _git(repo, "add", ".")
    _git(repo, "commit", "-q", "-m", "limits")
    data = _sourced_case(repo, "unrelated")
    data["fact_sources"][1] = {
        "id": "retention_days",
        "path": "limits.toml",
        "pointer": "/a~1b/c~0d",
    }
    data["prior_approvals"][1]["reviewed_inputs"]["retention_days"] = 30

    sourced, report = _resolve(tmp_path, repo, data)

    assert sourced.inputs.baseline["retention_days"] == 30
    assert _decisions(report)["data-handling"] == ("closed", "approved")


def test_repository_without_the_revision_is_an_error(tmp_path: Path, repo: Path) -> None:
    data = _sourced_case(repo, "unrelated")
    data["candidate"]["base_revision"] = "0" * 40

    with pytest.raises(SourceError, match="is not a commit in this repository"):
        _resolve(tmp_path, repo, data)


def test_inputs_without_sources_do_not_need_a_repository(tmp_path: Path) -> None:
    inputs = load_inputs(FIXTURES / "unrelated.json")

    assert resolve_sources(inputs, tmp_path / "absent").inputs is inputs


@pytest.mark.parametrize(
    ("field", "value", "message"),
    [
        ("path", "../provider.json", "relative POSIX path"),
        ("path", "/etc/provider.json", "relative POSIX path"),
        ("path", "a//b.json", "relative POSIX path"),
        ("pointer", "price_microusd", "must be empty or start with '/'"),
        ("pointer", "/a~2", "invalid '~' escape"),
    ],
)
def test_loader_rejects_unsafe_sources(
    tmp_path: Path, repo: Path, field: str, value: str, message: str
) -> None:
    data = _sourced_case(repo, "unrelated")
    data["fact_sources"][0][field] = value
    source = tmp_path / "case.json"
    source.write_text(json.dumps(data), encoding="utf-8")

    with pytest.raises(InputError, match=message):
        load_inputs(source)


def _patch(repo: Path, provider: str) -> str:
    (repo / "provider.json").write_text(provider, encoding="utf-8")
    patch = _git(repo, "diff") + "\n"
    _git(repo, "checkout", "--", "provider.json")
    return patch


def test_cli_reads_sourced_facts_from_repo(tmp_path: Path, repo: Path) -> None:
    source = tmp_path / "case.json"
    source.write_text(json.dumps(_sourced_case(repo, "retention-only")), encoding="utf-8")
    command = [sys.executable, "-m", "plugins.software_factory", "--inputs", str(source)]

    ok = subprocess.run([*command, "--repo", str(repo)], cwd=ROOT, capture_output=True, check=False)
    bad = subprocess.run(
        [*command, "--repo", str(tmp_path)], cwd=ROOT, capture_output=True, check=False
    )

    assert ok.returncode == 1, ok.stderr
    assert _decisions(json.loads(ok.stdout))["data-handling"] == ("open", "fact_changed")
    assert str(repo) not in ok.stdout.decode()
    assert bad.returncode == 2
    assert b"is not a commit" in bad.stderr
