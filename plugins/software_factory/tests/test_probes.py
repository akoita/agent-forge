"""Probe facts read from two copies of a real temporary Git repository."""

# ruff: noqa: S101, S603, S607

import json
import subprocess
import sys
from pathlib import Path
from typing import Any

import pytest

from plugins.software_factory.__main__ import main
from plugins.software_factory.inputs import InputError, load_inputs
from plugins.software_factory.probes import (
    NOT_RUN,
    ProbeOutput,
    ProbeRunner,
    resolve_probes,
)
from plugins.software_factory.report import build_report, render_report
from plugins.software_factory.sources import resolve_sources

ROUTER = 'def destination(kind):\n    return "provider-a"\n'
PROBE = (
    'import json, sys\nsys.path.insert(0, ".")\nimport router\n'
    'print(json.dumps(router.destination("document")))\n'
)
SETTINGS = '{\n  "provider": "provider-a"\n}\n'
COMMAND = "python helper/probe.py"


def _git(repo: Path, *args: str) -> str:
    result = subprocess.run(
        ["git", "-C", str(repo), *args], capture_output=True, check=True, text=True
    )
    return result.stdout


@pytest.fixture
def repo(tmp_path: Path) -> Path:
    root = tmp_path / "repo"
    root.mkdir()
    _git(root, "init", "-q")
    _git(root, "config", "user.email", "test@example.invalid")
    _git(root, "config", "user.name", "Test")
    _git(root, "config", "commit.gpgsign", "false")
    (root / "router.py").write_text(ROUTER, encoding="utf-8")
    (root / "settings.json").write_text(SETTINGS, encoding="utf-8")
    (root / "notes.md").write_text("Example notes\n", encoding="utf-8")
    _git(root, "add", ".")
    _git(root, "commit", "-q", "-m", "base")
    # The probe script is untracked, like an installed dependency.
    (root / "helper").mkdir()
    (root / "helper" / "probe.py").write_text(PROBE, encoding="utf-8")
    return root


def _patch(repo: Path, path: str, content: str) -> str:
    original = (repo / path).read_text(encoding="utf-8")
    (repo / path).write_text(content, encoding="utf-8")
    patch = _git(repo, "diff")
    (repo / path).write_text(original, encoding="utf-8")
    return patch


def _case(repo: Path, patch: str, **changes: Any) -> dict[str, Any]:
    data: dict[str, Any] = {
        "schema_version": "software-factory-input-v0",
        "baseline": {},
        "proposed": {},
        "requirements": [{"id": "destination", "description": "Documents go to provider A."}],
        "decisions": [
            {
                "id": "data-destination",
                "requirement_ids": ["destination"],
                "fact_ids": ["document_destination", "configured_provider"],
                "check_ids": ["tests"],
                "reviewer_role": "data-reviewer",
            }
        ],
        "checks": [{"id": "tests", "command": "pytest -q"}],
        "prior_approvals": [
            {
                "id": "approved-a",
                "decision_id": "data-destination",
                "reviewer_role": "data-reviewer",
                "reviewed_inputs": {
                    "document_destination": "provider-a",
                    "configured_provider": "provider-a",
                },
            }
        ],
        "candidate": {
            "base_revision": _git(repo, "rev-parse", "HEAD").strip(),
            "patch": patch,
            "check_id": "tests",
        },
        "fact_sources": [
            {"id": "configured_provider", "path": "settings.json", "pointer": "/provider"}
        ],
        "fact_probes": [{"id": "document_destination", "command": COMMAND}],
    }
    data.update(changes)
    return data


def _local_runner(tree: Path, command: str) -> ProbeOutput:
    """Stand in for the sandbox: run the test's own fixed command in the copy."""
    assert command == COMMAND
    result = subprocess.run(
        [sys.executable, "helper/probe.py"], cwd=tree, capture_output=True, check=False, text=True
    )
    return ProbeOutput(result.returncode, result.stdout, result.stderr)


def _report(
    tmp_path: Path, repo: Path, data: dict[str, Any], runner: ProbeRunner | None
) -> dict[str, Any]:
    source = tmp_path / "case.json"
    source.write_text(json.dumps(data), encoding="utf-8")
    inputs = load_inputs(source)
    sourced, probes = resolve_probes(resolve_sources(inputs, repo), repo, runner)
    return build_report(inputs, None, sourced, probes)


def _facts(report: dict[str, Any]) -> dict[str, dict[str, Any]]:
    return {fact["fact_id"]: fact for fact in report["decisions"][0]["facts"]}


def test_code_only_change_reopens_the_decision_while_the_file_fact_is_unchanged(
    tmp_path: Path, repo: Path
) -> None:
    patch = _patch(repo, "router.py", ROUTER.replace("provider-a", "provider-b"))

    report = _report(tmp_path, repo, _case(repo, patch), _local_runner)

    assert report["summary"]["open_decisions"] == ["data-destination"]
    assert report["decisions"][0]["reason"] == "fact_changed"
    facts = _facts(report)
    assert facts["configured_provider"]["change"] == "unchanged"
    assert facts["document_destination"] == {
        "fact_id": "document_destination",
        "change": "changed",
        "old": "provider-a",
        "new": "provider-b",
    }


def test_control_change_reopens_nothing(tmp_path: Path, repo: Path) -> None:
    patch = _patch(repo, "router.py", ROUTER.replace("kind", "document_kind"))

    report = _report(tmp_path, repo, _case(repo, patch), _local_runner)

    assert report["summary"]["open_decisions"] == []
    assert report["decisions"][0]["reason"] == "approved"
    assert _facts(report)["document_destination"]["change"] == "unchanged"


def test_report_binds_the_probe_and_is_identical_across_runs(tmp_path: Path, repo: Path) -> None:
    patch = _patch(repo, "router.py", ROUTER.replace("provider-a", "provider-b"))
    data = _case(repo, patch)

    first = _report(tmp_path, repo, data, _local_runner)
    second = _report(tmp_path, repo, data, _local_runner)

    assert render_report(first) == render_report(second)
    (record,) = first["probes"]
    assert record["command"] == COMMAND
    assert record["base_revision"] == data["candidate"]["base_revision"]
    assert len(record["patch_sha256"]) == 64
    assert record["ran"] is True
    assert str(tmp_path) not in render_report(first)


def test_working_tree_is_left_unchanged(tmp_path: Path, repo: Path) -> None:
    patch = _patch(repo, "router.py", ROUTER.replace("provider-a", "provider-b"))
    before = _git(repo, "status", "--porcelain")

    _report(tmp_path, repo, _case(repo, patch), _local_runner)

    assert _git(repo, "status", "--porcelain") == before
    assert (repo / "router.py").read_text(encoding="utf-8") == ROUTER


def test_probe_that_is_not_run_leaves_the_decision_open(tmp_path: Path, repo: Path) -> None:
    patch = _patch(repo, "notes.md", "Changed notes\n")

    report = _report(tmp_path, repo, _case(repo, patch), None)

    assert report["decisions"][0]["reason"] == "source_unavailable"
    assert _facts(report)["document_destination"]["note"] == NOT_RUN
    assert report["probes"][0]["ran"] is False


@pytest.mark.parametrize(
    ("output", "note"),
    [
        (ProbeOutput(3, ""), "the probe exited with code 3 at the base revision"),
        (ProbeOutput(0, "not json"), "the probe did not print one JSON value"),
        (ProbeOutput(0, "[1, 2]"), "the probe printed a list"),
        (ProbeOutput(0, "1.5"), "the probe printed a float"),
        (ProbeOutput(0, json.dumps("x" * 5000)), "the probe printed more than 4096 bytes"),
    ],
)
def test_unusable_probe_output_leaves_the_decision_open(
    tmp_path: Path, repo: Path, output: ProbeOutput, note: str
) -> None:
    patch = _patch(repo, "notes.md", "Changed notes\n")

    report = _report(tmp_path, repo, _case(repo, patch), lambda _tree, _command: output)

    assert report["decisions"][0]["reason"] == "source_unavailable"
    assert note in _facts(report)["document_destination"]["note"]


def test_runner_failure_leaves_the_decision_open(tmp_path: Path, repo: Path) -> None:
    def broken(_tree: Path, _command: str) -> ProbeOutput:
        msg = "no sandbox can run"
        raise RuntimeError(msg)

    patch = _patch(repo, "notes.md", "Changed notes\n")

    report = _report(tmp_path, repo, _case(repo, patch), broken)

    note = _facts(report)["document_destination"]["note"]
    assert "the probe could not run at the base revision: RuntimeError: no sandbox" in note


def test_patch_that_does_not_apply_leaves_the_decision_open(tmp_path: Path, repo: Path) -> None:
    patch = _patch(repo, "router.py", ROUTER.replace("provider-a", "provider-b"))
    broken = patch.replace('-    return "provider-a"', '-    return "provider-z"')

    report = _report(tmp_path, repo, _case(repo, broken), _local_runner)

    assert report["decisions"][0]["reason"] == "source_unavailable"
    assert "the candidate patch does not apply" in _facts(report)["document_destination"]["note"]


@pytest.mark.parametrize(
    ("changes", "message"),
    [
        ({"baseline": {"document_destination": "provider-a"}}, "must not have a declared value"),
        (
            {
                "fact_sources": [
                    {"id": "document_destination", "path": "settings.json", "pointer": "/provider"},
                    {"id": "configured_provider", "path": "settings.json", "pointer": "/provider"},
                ]
            },
            "also has a fact source",
        ),
    ],
)
def test_probed_fact_cannot_be_declared_twice(
    tmp_path: Path, repo: Path, changes: dict[str, Any], message: str
) -> None:
    source = tmp_path / "case.json"
    source.write_text(json.dumps(_case(repo, "diff\n", **changes)), encoding="utf-8")

    with pytest.raises(InputError, match=message):
        load_inputs(source)


def test_command_runs_no_probe_without_the_flag(
    tmp_path: Path, repo: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    patch = _patch(repo, "notes.md", "Changed notes\n")
    source = tmp_path / "case.json"
    source.write_text(json.dumps(_case(repo, patch)), encoding="utf-8")

    code = main(["--inputs", str(source), "--repo", str(repo)])

    report = json.loads(capsys.readouterr().out)
    assert code == 1
    assert report["probes"][0]["ran"] is False
    assert report["decisions"][0]["reason"] == "source_unavailable"
