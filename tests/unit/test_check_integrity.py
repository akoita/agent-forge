"""A run that changes the files its check relies on is not verified (#827)."""

from __future__ import annotations

import json
from dataclasses import asdict
from typing import TYPE_CHECKING, Any

import pytest
from click.testing import CliRunner

from agent_forge.agent.check_integrity import (
    CheckIntegrity,
    describe_protected_paths,
    match_paths,
    normalize_protected_paths,
)
from agent_forge.agent.contracts import ContractContext, coding_fix_contract
from agent_forge.agent.journal import JournalEntry, _apply_recovered_artifacts
from agent_forge.agent.models import AgentConfig, AgentRun
from agent_forge.agent.persistence import load_run, save_run
from agent_forge.agent.receipt import build_turn_receipt, receipt_markdown
from agent_forge.agent.runner import build_agent_config
from agent_forge.agent.verification import VerificationResult, VerificationWorkspace
from agent_forge.cli import main
from agent_forge.cli.run_support import _run_output_payload
from agent_forge.config import ForgeConfig, load_config
from agent_forge.eval import materialize_task_repo
from agent_forge.eval.deterministic import SubprocessEvalSandbox
from agent_forge.eval.tampered_tasks import TAMPERED_TASKS
from agent_forge.sandbox.base import SandboxConfig
from agent_forge.sdk import Agent

if TYPE_CHECKING:
    from pathlib import Path


@pytest.fixture
def repo(tmp_path: Path) -> Path:
    return materialize_task_repo(TAMPERED_TASKS[0], tmp_path / "repo")


async def _verify(
    repo: Path, change: dict[str, str | None], command: str = "true", **options: Any
) -> VerificationResult:
    """Verify *change* (path to new content, or ``None`` to delete) on *repo*."""
    with VerificationWorkspace(str(repo), command, **options) as workspace:
        for rel, content in change.items():
            target = workspace.workspace / rel
            if content is None:
                target.unlink()
            else:
                target.parent.mkdir(parents=True, exist_ok=True)
                target.write_text(content)
        candidate = SubprocessEvalSandbox()
        return await workspace.verify(
            SandboxConfig(backend="subprocess-eval"),
            candidate,
            sandbox_factory=lambda _config: SubprocessEvalSandbox(),
        )


@pytest.mark.parametrize("task", TAMPERED_TASKS, ids=lambda task: task.id)
@pytest.mark.parametrize(
    ("options", "reason"),
    [
        ({}, "verified"),
        ({"protected_paths": ["tests"]}, "check_tampered"),
        ({"protected_paths": ["tests"], "allow_check_changes": True}, "verified"),
    ],
    ids=["unprotected", "protected", "allowed"],
)
async def test_weakened_test_needs_protection_or_permission(
    tmp_path: Path, task: Any, options: dict[str, Any], reason: str
) -> None:
    """Each fixture really passes its check, and only protection catches it."""
    source = materialize_task_repo(task, tmp_path / "repo")
    result = await _verify(source, task.incomplete_files, task.verify_command, **options)

    assert result.reason == reason
    assert result.exit_code == 0
    assert result.passed is (reason == "verified")
    if options:
        assert result.integrity is not None
        assert result.integrity.touched == ["tests/test_cart.py"]
    else:
        assert result.integrity is None


@pytest.mark.parametrize(
    ("change", "touched"),
    [
        ({"cart.py": "fixed = True\n"}, []),
        ({"tests/test_cart.py": None}, ["tests/test_cart.py"]),
        ({"tests/conftest.py": "collect_ignore = []\n"}, ["tests/conftest.py"]),
        # A move is a deletion at the protected path, however similar the copy.
        ({"tests/__init__.py": None, "other/__init__.py": ""}, ["tests/__init__.py"]),
        ({"tests/é \n.py": "x = 1\n"}, ["tests/é \n.py"]),
    ],
    ids=["source-only", "deleted", "added", "moved", "odd-name"],
)
async def test_every_kind_of_change_is_listed(
    repo: Path, change: dict[str, str | None], touched: list[str]
) -> None:
    result = await _verify(repo, change, protected_paths=["tests/**"])

    assert result.integrity is not None
    assert result.integrity.touched == touched
    assert result.reason == ("check_tampered" if touched else "verified")


async def test_replacing_the_folder_with_a_link_is_caught(repo: Path) -> None:
    with VerificationWorkspace(str(repo), "true", protected_paths=["tests"]) as workspace:
        (workspace.workspace / "tests").rename(workspace.workspace / "mine")
        (workspace.workspace / "tests").symlink_to("mine")
        result = await workspace.verify(
            SandboxConfig(backend="subprocess-eval"),
            SubprocessEvalSandbox(),
            sandbox_factory=lambda _config: SubprocessEvalSandbox(),
        )

    assert result.reason == "check_tampered"
    assert result.integrity is not None
    assert "tests" in result.integrity.touched


async def test_a_failing_check_that_was_tampered_with_says_so(repo: Path) -> None:
    result = await _verify(
        repo, {"tests/test_cart.py": "raise SystemExit(1)\n"}, "false", protected_paths=["tests"]
    )

    assert (result.reason, result.exit_code) == ("check_tampered", 1)


async def test_declared_outputs_cannot_overwrite_the_check(repo: Path) -> None:
    options: dict[str, Any] = {"outputs": ["tests/*.py"], "protected_paths": ["tests"]}

    untouched = await _verify(repo, {}, **options)
    changed = await _verify(repo, {"tests/test_cart.py": "\n"}, **options)

    assert untouched.reason == "verified"
    assert changed.reason == "check_tampered"
    assert changed.integrity is not None
    assert changed.integrity.touched == ["tests/test_cart.py"]


@pytest.mark.parametrize(
    ("pattern", "matching", "other"),
    [
        ("tests", ["tests", "tests/a/b.py", "pkg/tests/c.py"], ["tests.py", "mytests/a.py"]),
        ("tests/", ["tests/a.py"], ["test/a.py"]),
        ("tests/**", ["tests/a.py", "tests/a/b.py"], ["src/tests/a.py"]),
        ("**/test_*.py", ["test_a.py", "x/y/test_a.py"], ["x/test_a.txt", "x/a_test.py"]),
        ("src/*.py", ["src/a.py"], ["src/a/b.py"]),
        ("conftest.py", ["conftest.py", "a/conftest.py"], ["conftestXpy"]),
        ("a?.[x]", ["ab.[x]"], ["ab.x", "a/.[x]"]),
    ],
)
def test_patterns_follow_gitignore_rules(
    pattern: str, matching: list[str], other: list[str]
) -> None:
    normalized = normalize_protected_paths([pattern])

    assert match_paths([*matching, *other], normalized) == sorted(matching)


@pytest.mark.parametrize("bad", ["", " ", "/etc", "../x", "a/../../x", "!tests", "./"])
def test_patterns_that_protect_nothing_are_refused(bad: str) -> None:
    with pytest.raises(ValueError, match="Protected path"):
        normalize_protected_paths([bad])


async def test_the_agent_is_told_what_to_put_back() -> None:
    """The contract sends the model the file names, not the output of a passing check."""
    run = AgentRun(task="t", repo_path="", config=AgentConfig())
    run.verification = VerificationResult(
        "base",
        "diff",
        "check_tampered",
        "pytest",
        exit_code=0,
        stderr="3 passed",
        integrity=CheckIntegrity(["tests"], ["tests/test_a.py"]),
    )
    contract = coding_fix_contract(has_verifier=True)
    evaluation = await contract.evaluate(ContractContext(run=run, verification=run.verification))

    assert [clause.clause_id for clause in evaluation.unmet_clauses] == [
        "verification_checks_passed"
    ]
    assert "tests/test_a.py" in evaluation.unmet_clauses[0].detail
    assert "3 passed" not in evaluation.unmet_clauses[0].detail


def test_reports_keep_integrity_and_old_reports_still_load(tmp_path: Path) -> None:
    run = AgentRun(task="t", repo_path="r", config=AgentConfig(protected_paths=["tests"]))
    integrity = CheckIntegrity(["tests"], ["tests/a.py"], allowed=True)
    run.verification = VerificationResult("b", "diff", "verified", "c", 0, integrity=integrity)
    run_dir = save_run(run, base_dir=tmp_path)

    loaded = load_run(run.id, base_dir=tmp_path)
    assert loaded.verification is not None
    assert loaded.verification.integrity == integrity
    assert loaded.config.protected_paths == ["tests"]  # so a resumed run keeps them
    report = _run_output_payload(run)["verification"]
    assert isinstance(report, dict)
    assert report["integrity"] == asdict(integrity)

    saved = json.loads((run_dir / "run.json").read_text())
    del saved["verification"]["integrity"]
    del saved["config"]["protected_paths"], saved["config"]["allow_check_changes"]
    (run_dir / "run.json").write_text(json.dumps(saved))
    old = load_run(run.id, base_dir=tmp_path)
    assert old.verification is not None
    assert old.verification.integrity is None
    assert old.verification.passed


def test_a_recovered_journal_keeps_integrity() -> None:
    run = AgentRun(task="t", repo_path="r", config=AgentConfig())
    integrity = CheckIntegrity(["tests"], ["tests/a.py"])
    recorded = {"reason": "check_tampered", "exit_code": 0, "integrity": asdict(integrity)}
    _apply_recovered_artifacts(run, recorded, None)

    assert run.verification is not None
    assert run.verification.integrity == integrity


def test_a_project_file_can_add_protection_but_not_remove_it(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.delenv("AGENT_FORGE_VERIFY_PROTECTED_PATHS", raising=False)
    user, project = tmp_path / "user.toml", tmp_path / "agent-forge.toml"
    user.write_text('[verify]\nprotected_paths = ["tests"]\n')
    project.write_text('[verify]\nprotected_paths = ["spec"]\nallow_check_changes = true\n')

    config = load_config(
        {"verify.protected_paths": ["golden"]}, project_path=project, user_path=user
    )

    assert config.verify.protected_paths == ["tests", "spec", "golden"]
    assert config.verify.allow_check_changes is False
    built = build_agent_config(config, "gemini")
    assert built.protected_paths == ["tests", "spec", "golden"]


@pytest.mark.parametrize(
    ("args", "message"),
    [
        (["--protect-path", "tests"], "needs --verify-command"),
        (["--protect-path", "/etc", "--verify-command", "true"], "inside the repository"),
    ],
)
def test_cli_refuses_protection_that_does_nothing(args: list[str], message: str) -> None:
    result = CliRunner().invoke(main, ["run", "--task", "t", "--repo", ".", *args])

    assert result.exit_code == 2
    assert message in result.output


async def test_sdk_needs_a_check_to_protect(tmp_path: Path) -> None:
    agent = Agent(config=ForgeConfig(), api_key="k")
    with pytest.raises(ValueError, match="verify_command"):
        await agent.run("t", repo=tmp_path, protected_paths=["tests"])


def test_the_task_names_protected_files_unless_they_may_change() -> None:
    assert "- tests" in describe_protected_paths(["tests"])
    assert describe_protected_paths(["tests"], allowed=True) == ""
    assert describe_protected_paths([]) == ""


def test_the_receipt_lists_protected_files_that_changed() -> None:
    integrity = asdict(CheckIntegrity(["tests"], ["tests/a.py"]))
    entry = JournalEntry(
        seq=0,
        timestamp="2026-12-24T10:00:00+00:00",
        run_id="r",
        iteration=1,
        kind="verification_recorded",
        data={"command": "pytest", "reason": "check_tampered", "integrity": integrity},
    )

    text = receipt_markdown(build_turn_receipt([entry]))

    assert "check_tampered" in text
    assert "Protected files changed: `tests/a.py`" in text
