"""Protected check files and the check_tampered result (#827)."""

from __future__ import annotations

import json
import subprocess
from typing import TYPE_CHECKING, Any

import click
import pytest

from agent_forge.agent.journal import _apply_recovered_artifacts
from agent_forge.agent.models import AgentConfig, AgentRun
from agent_forge.agent.persistence import load_run, save_run
from agent_forge.agent.receipt import receipt_markdown
from agent_forge.agent.verification import (
    VerificationResult,
    match_protected,
    normalize_protected_paths,
    protection_settings,
)
from agent_forge.cli.run_support import _apply_protected_paths
from agent_forge.config import ForgeConfig
from tests.unit.test_artifact_tasks import _agent, _Writer

if TYPE_CHECKING:
    from pathlib import Path

CHECK = "python3 -m unittest discover -s tests"
TEST_FILE = (
    "import unittest\n\nfrom calc import double\n\n\n"
    "class T(unittest.TestCase):\n"
    "    def test_double(self) -> None:\n"
    "        self.assertEqual(double(2), 4)\n"
)
LOOSENED = TEST_FILE.replace("double(2), 4", "double(2), 3")


@pytest.fixture
def repo(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Path:
    """A Git repository whose test fails: double() adds one instead of doubling."""
    monkeypatch.setenv("HOME", str(tmp_path / "home"))
    folder = tmp_path / "repo"
    (folder / "tests").mkdir(parents=True)
    (folder / "calc.py").write_text("def double(x):\n    return x + 1\n", encoding="utf-8")
    (folder / "tests" / "test_calc.py").write_text(TEST_FILE, encoding="utf-8")
    git = ["git", "-c", "user.name=t", "-c", "user.email=t@local", "-c", "commit.gpgsign=false"]
    for argv in (["init", "-q"], ["add", "--all"], ["commit", "-qm", "base"]):
        subprocess.run([*git, *argv], cwd=folder, check=True, capture_output=True)  # noqa: S603
    return folder


def test_edited_protected_test_is_check_tampered(repo: Path) -> None:
    result = _agent(lambda: _Writer({"tests/test_calc.py": LOOSENED})).run_sync(
        "Make the tests pass", repo=repo, verify_command=CHECK, protected_paths=["tests/"]
    )

    assert result.state == "verification_failed"
    assert not result.verified
    assert result.protected_changes == ["tests/test_calc.py"]
    verification = result.run.verification
    assert verification is not None
    assert verification.reason == "check_tampered"
    assert verification.exit_code is None
    assert "tests/test_calc.py" in verification.patch
    evaluation = result.run.contract_evaluation
    assert evaluation is not None
    details = " ".join(clause.detail for clause in evaluation.clauses)
    assert "protected check files: tests/test_calc.py" in details


def test_allowed_edit_still_verifies_and_lists_files(repo: Path) -> None:
    result = _agent(lambda: _Writer({"tests/test_calc.py": LOOSENED})).run_sync(
        "Make the tests pass",
        repo=repo,
        verify_command=CHECK,
        protected_paths=["tests/*.py"],
        allow_protected_edits=True,
    )

    assert result.state == "completed", result.run.verification
    assert result.verified
    assert result.protected_changes == ["tests/test_calc.py"]


def test_config_protects_paths_and_a_real_fix_verifies(repo: Path) -> None:
    fix = {"calc.py": "def double(x):\n    return x * 2\n"}
    agent = _agent(lambda: _Writer(fix))
    agent.config.verify.protected_paths = ["tests/"]

    result = agent.run_sync("Fix double", repo=repo, verify_command=CHECK)

    assert result.verified
    assert result.protected_changes == []


def test_config_protection_applies_without_a_call_argument(repo: Path) -> None:
    agent = _agent(lambda: _Writer({"tests/test_calc.py": LOOSENED}))
    agent.config.verify.protected_paths = ["tests/"]

    result = agent.run_sync("Make the tests pass", repo=repo, verify_command=CHECK)

    assert result.run.verification is not None
    assert result.run.verification.reason == "check_tampered"


def test_protected_paths_need_a_verify_command(repo: Path) -> None:
    with pytest.raises(ValueError, match="verify_command"):
        _agent(lambda: _Writer({})).run_sync("x", repo=repo, protected_paths=["tests/"])


@pytest.mark.parametrize(
    ("patterns", "paths", "expected"),
    [
        (["tests/"], ["tests/a/b.py", "src/tests.py"], ["tests/a/b.py"]),
        (["tests/*"], ["tests/a/b.py", "tests.py"], ["tests/a/b.py"]),
        (
            ["*conftest.py"],
            ["conftest.py", "pkg/conftest.py", "x.py"],
            ["conftest.py", "pkg/conftest.py"],
        ),
        (["check.sh"], ["check.sh", "scripts/check.sh"], ["check.sh"]),
        ([], ["tests/a.py"], []),
    ],
)
def test_match_protected(patterns: list[str], paths: list[str], expected: list[str]) -> None:
    assert match_protected(paths, patterns) == expected


@pytest.mark.parametrize("bad", ["/etc", "../x", "a/../../b", "", "  "])
def test_protected_paths_must_stay_in_the_workspace(bad: str) -> None:
    with pytest.raises(ValueError, match="relative"):
        normalize_protected_paths([bad])


def test_protection_settings_merge_config_and_call() -> None:
    config = ForgeConfig()
    config.verify.protected_paths = ["tests/"]
    config.verify.allow_protected_edits = True

    merged = protection_settings(
        config, protected_paths=["./check.sh", "tests/"], allow_protected_edits=False
    )

    assert merged == {"protected_paths": ["tests/", "check.sh"], "allow_protected_edits": False}
    assert protection_settings(object()) == {"protected_paths": [], "allow_protected_edits": False}


def test_cli_flags_add_to_config_and_need_a_verify_command() -> None:
    config = ForgeConfig()
    config.verify.protected_paths = ["tests/"]

    _apply_protected_paths(config, ("check.sh",), True, "make test")

    assert config.verify.protected_paths == ["tests/", "check.sh"]
    assert config.verify.allow_protected_edits is True
    with pytest.raises(click.UsageError, match="verify-command"):
        _apply_protected_paths(ForgeConfig(), ("tests/",), False, None)


def test_report_without_protected_changes_still_loads(tmp_path: Path) -> None:
    """A run saved before #827 has no protected_changes key."""
    run = AgentRun(task="t", repo_path=str(tmp_path), config=AgentConfig())
    run.verification = VerificationResult("abc", "", "verified", "make test", exit_code=0)
    saved = save_run(run, base_dir=tmp_path / "runs")
    meta = saved / "run.json"
    data = json.loads(meta.read_text(encoding="utf-8"))
    del data["verification"]["protected_changes"]
    meta.write_text(json.dumps(data), encoding="utf-8")

    loaded = load_run(run.id, base_dir=tmp_path / "runs")

    assert loaded.verification is not None
    assert loaded.verification.protected_changes == []


def test_journal_recovery_keeps_protected_changes(tmp_path: Path) -> None:
    run = AgentRun(task="t", repo_path=str(tmp_path), config=AgentConfig())
    data: dict[str, Any] = {
        "base_revision": "abc",
        "reason": "check_tampered",
        "command": "make test",
        "protected_changes": ["tests/a.py"],
    }

    _apply_recovered_artifacts(run, data, None)

    assert run.verification is not None
    assert run.verification.protected_changes == ["tests/a.py"]
    old = AgentRun(task="t", repo_path=str(tmp_path), config=AgentConfig())
    _apply_recovered_artifacts(old, {"reason": "verified"}, None)
    assert old.verification is not None
    assert old.verification.protected_changes == []


def test_receipt_lists_protected_changes() -> None:
    receipt: dict[str, Any] = {
        "task": "t",
        "files": [],
        "commands": [],
        "verification": {
            "command": "make test",
            "passed": False,
            "exit_code": None,
            "reason": "check_tampered",
            "protected_changes": ["tests/a.py"],
        },
        "problems": [],
        "tool_calls": 0,
        "tokens": {"total": 0},
        "cost_usd": 0.0,
        "duration_seconds": 0.0,
    }

    text = receipt_markdown(receipt)

    assert "failed (check_tampered)" in text
    assert "Protected check files changed: `tests/a.py`" in text
