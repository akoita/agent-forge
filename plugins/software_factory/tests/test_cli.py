"""Run the documented offline command on every acceptance case."""

# ruff: noqa: S101, S603

import json
import re
import subprocess
import sys
from pathlib import Path
from typing import Any

import pytest

ROOT = Path(__file__).resolve().parents[3]
EXTENSION = ROOT / "plugins" / "software_factory"
FIXTURES = "plugins/software_factory/fixtures"


def _run(*args: str) -> subprocess.CompletedProcess[bytes]:
    return subprocess.run(
        [sys.executable, "-m", "plugins.software_factory", *args],
        cwd=ROOT,
        capture_output=True,
        check=False,
        timeout=60,
    )


def _case_args(inputs: str, report: str | None) -> list[str]:
    args = ["--inputs", f"{FIXTURES}/{inputs}.json"]
    if report is not None:
        args += ["--report", f"{FIXTURES}/{report}.run.json"]
    return args


CASES = [
    # (inputs, report, exit code, {decision: (status, reason)}, required roles,
    #  preserved approvals, {check: (status, reason, mismatches)})
    pytest.param(
        "price-only",
        "price-only",
        1,
        {"budget": ("open", "fact_changed"), "data-handling": ("closed", "approved")},
        ["budget-owner"],
        ["previous-data"],
        ("satisfied", "verified", []),
        id="price-only",
    ),
    pytest.param(
        "retention-only",
        "retention-only",
        1,
        {"budget": ("closed", "approved"), "data-handling": ("open", "fact_changed")},
        ["data-reviewer"],
        ["previous-budget"],
        ("satisfied", "verified", []),
        id="retention-only",
    ),
    pytest.param(
        "unrelated",
        "unrelated",
        0,
        {"budget": ("closed", "approved"), "data-handling": ("closed", "approved")},
        [],
        ["previous-budget", "previous-data"],
        ("satisfied", "verified", []),
        id="unrelated",
    ),
    pytest.param(
        "unrelated",
        "wrong-revision",
        1,
        {"budget": ("closed", "approved"), "data-handling": ("closed", "approved")},
        [],
        ["previous-budget", "previous-data"],
        ("blocked", "mismatch", ["base_revision"]),
        id="wrong-revision",
    ),
    pytest.param(
        "unrelated",
        "wrong-patch",
        1,
        {"budget": ("closed", "approved"), "data-handling": ("closed", "approved")},
        [],
        ["previous-budget", "previous-data"],
        ("blocked", "mismatch", ["patch"]),
        id="wrong-patch",
    ),
    pytest.param(
        "unrelated",
        "wrong-command",
        1,
        {"budget": ("closed", "approved"), "data-handling": ("closed", "approved")},
        [],
        ["previous-budget", "previous-data"],
        ("blocked", "mismatch", ["command"]),
        id="wrong-command",
    ),
    pytest.param(
        "unrelated",
        None,
        1,
        {"budget": ("closed", "approved"), "data-handling": ("closed", "approved")},
        [],
        ["previous-budget", "previous-data"],
        ("blocked", "missing", []),
        id="no-report",
    ),
]


@pytest.mark.parametrize(
    ("inputs", "report", "code", "decisions", "roles", "preserved", "check"), CASES
)
def test_acceptance_case(
    inputs: str,
    report: str | None,
    code: int,
    decisions: dict[str, tuple[str, str]],
    roles: list[str],
    preserved: list[str],
    check: tuple[str, str, list[str]],
) -> None:
    args = _case_args(inputs, report)
    first, second = _run(*args), _run(*args)

    assert first.returncode == code, first.stderr
    assert first.stdout == second.stdout
    assert first.stderr == b""
    output: dict[str, Any] = json.loads(first.stdout)
    assert output["schema_version"] == "software-factory-report-v0"
    assert output["evidence"] == "unsigned"
    assert {d["decision_id"]: (d["status"], d["reason"]) for d in output["decisions"]} == (
        decisions
    )
    assert [a["reviewer_role"] for a in output["approvals"]["required"]] == roles
    assert output["approvals"]["preserved"] == preserved
    [result] = output["checks"]
    assert (result["status"], result["reason"], result["mismatches"]) == check
    assert output["summary"] == {
        "clear": code == 0,
        "open_decisions": [d for d, (status, _) in decisions.items() if status == "open"],
        "blocking_checks": [] if check[0] == "satisfied" else ["provider-check"],
    }
    assert str(ROOT) not in first.stdout.decode()


@pytest.mark.parametrize(
    "args",
    [
        ["--inputs", f"{FIXTURES}/absent.json"],
        ["--inputs", f"{FIXTURES}/wrong-revision.run.json"],
        ["--inputs", f"{FIXTURES}/unrelated.json", "--report", f"{FIXTURES}/absent.run.json"],
        [
            "--inputs",
            f"{FIXTURES}/unrelated.json",
            "--report",
            "plugins/software_factory/README.md",
        ],
        [],
    ],
)
def test_invalid_files_exit_2(args: list[str]) -> None:
    result = _run(*args)

    assert result.returncode == 2
    assert result.stdout == b""
    assert result.stderr


def test_readme_shows_the_real_output() -> None:
    readme = (EXTENSION / "README.md").read_text(encoding="utf-8")
    match = re.search(
        r"```sh\n(python -m plugins\.software_factory [^\n]+)\n```\n\n"
        r"[^\n]*exit code `(\d)`[^\n]*\n\n```json\n(.*?)```",
        readme,
        re.DOTALL,
    )
    assert match, "README must show a command, its exit code and its JSON output"
    command, code, expected = match.groups()

    result = _run(*command.split()[3:])

    assert result.returncode == int(code)
    assert result.stdout.decode() == expected
