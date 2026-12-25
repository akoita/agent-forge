"""Exercise verified CLI completion against a real local Git repository."""

from __future__ import annotations

import asyncio
import hashlib
import inspect
import json
import subprocess
from pathlib import Path
from unittest.mock import AsyncMock, MagicMock, patch

import pytest
from click.testing import CliRunner

from agent_forge.agent import persistence
from agent_forge.cli import _run_agent, main
from agent_forge.config import ForgeConfig
from agent_forge.evidence.statement import build_statement
from agent_forge.llm.base import LLMResponse
from agent_forge.sandbox.base import ExecResult


def _git(repository: Path, *args: str) -> str:
    return subprocess.check_output(  # noqa: S603
        ["git", *args],  # noqa: S607
        cwd=repository,
        text=True,
        timeout=10,
    ).strip()


@pytest.fixture
def dirty_repository(tmp_path: Path) -> Path:
    """Return a committed repository with unrelated local edits."""
    repo = tmp_path / "source"
    repo.mkdir()
    _git(repo, "init", "-q")
    (repo / "app.txt").write_text("committed\n")
    _git(repo, "add", "app.txt")
    _git(
        repo,
        "-c",
        "user.name=Tester",
        "-c",
        "user.email=test@example.com",
        "-c",
        "commit.gpgsign=false",
        "commit",
        "-qm",
        "base",
    )
    (repo / "app.txt").write_text("user change\n")
    (repo / "untracked.txt").write_text("keep me\n")
    return repo


@pytest.mark.parametrize(
    ("edit", "check_code", "expected"),
    [(False, 0, "empty_patch"), (True, 1, "check_failed"), (True, 0, "verified")],
)
def test_cli_reports_verified_outcome(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    dirty_repository: Path,
    *,
    edit: bool,
    check_code: int,
    expected: str,
) -> None:
    """The model stopping is insufficient for a successful verified fix."""
    repo = dirty_repository
    revision = _git(repo, "rev-parse", "HEAD")

    async def edit_candidate(*, repo_path: str, config: object) -> None:
        candidate = Path(repo_path)
        assert candidate != repo
        assert (candidate / "app.txt").read_text() == "committed\n"
        if edit:
            (candidate / "app.txt").write_text("agent change\n")
            (candidate / "added.txt").write_text("new file\n")

    async def start_verifier(repo_path: str, config: object) -> None:
        agent_sandbox.stop.assert_awaited()
        verifier = Path(repo_path)
        assert verifier != repo
        assert verifier != Path(agent_sandbox.start.call_args.kwargs["repo_path"])
        assert (verifier / "app.txt").read_text() == "agent change\n"
        assert (verifier / "added.txt").read_text() == "new file\n"
        assert not (verifier / "untracked.txt").exists()

    agent_sandbox = AsyncMock()
    agent_sandbox.start.side_effect = edit_candidate
    verifier_sandbox = AsyncMock()
    verifier_sandbox.start.side_effect = start_verifier
    verifier_sandbox.exec.return_value = ExecResult(check_code, "check output", "")
    verifier_sandbox.describe = MagicMock(
        return_value={"backend": "bwrap", "label": "OS sandbox (bubblewrap)"}
    )
    model = AsyncMock()
    model.complete.return_value = LLMResponse(content="Done", finish_reason="stop")

    report_file = tmp_path / "report.json"
    runs_dir = tmp_path / "runs"
    monkeypatch.setattr(persistence, "_default_runs_dir", lambda: runs_dir)
    monkeypatch.setattr("agent_forge.cli.run_support.USER_CONFIG_DIR", tmp_path)
    monkeypatch.setenv("GEMINI_API_KEY", "test-key")
    runner_options = (
        {"mix_stderr": False} if "mix_stderr" in inspect.signature(CliRunner).parameters else {}
    )
    with (
        patch("agent_forge.sandbox.factory.create_sandbox", return_value=agent_sandbox),
        patch("agent_forge.agent.verification.create_sandbox", return_value=verifier_sandbox),
        patch("agent_forge.cli.run_support.create_provider", return_value=model),
        patch("agent_forge.agent.core.save_summary"),
    ):
        response = CliRunner(**runner_options).invoke(
            main,
            [
                "run",
                "--task",
                "Fix a fixture",
                "--repo",
                str(repo),
                "--verify-command",
                "check fixture",
                "--report-file",
                str(report_file),
                "--output-format",
                "json",
            ],
        )

    assert response.exit_code == (0 if expected == "verified" else 1), response.output
    payload = json.loads(response.stdout)
    assert payload == json.loads(report_file.read_text())
    # Diagnostics never pollute the JSON on stdout; the detailed box is shown only with -v.
    assert "Run Summary" not in response.stdout
    assert payload["verification"]["base_revision"] == revision
    assert payload["verification"]["reason"] == expected
    ran = {"backend": "bwrap", "label": "OS sandbox (bubblewrap)"} if edit else None
    assert payload["verification"]["sandbox"] == ran
    signed = build_statement(payload)["predicate"]["run_report"]
    assert signed["verification"]["sandbox"] == ran
    assert payload["state"] == ("completed" if expected == "verified" else "verification_failed")
    assert payload["completion_contract"]["passed"] is (expected == "verified")
    if expected != "verified":
        assert len(payload["completion_contract"]["unmet_clauses"]) >= 1
    assert (repo / "app.txt").read_text() == "user change\n"
    assert (repo / "untracked.txt").read_text() == "keep me\n"
    saved = persistence.load_run(payload["run_id"])
    assert saved.verification is not None
    assert saved.verification.reason == expected
    if edit:
        patch_file = Path(payload["artifacts"]["patch"])
        assert patch_file.read_text() == payload["verification"]["patch"]
        digest = hashlib.sha256(patch_file.read_bytes()).hexdigest()
        assert payload["verification"]["patch_sha256"] == digest
        assert "+agent change" in patch_file.read_text()
        assert "+new file" in patch_file.read_text()
        verifier_sandbox.exec.assert_awaited_once_with("check fixture", timeout_seconds=1800)
    else:
        verifier_sandbox.start.assert_not_awaited()


@pytest.mark.asyncio
async def test_cancellation_removes_candidate_checkout(dirty_repository: Path) -> None:
    """A cancelled verified run preserves the original and removes its temporary checkout."""
    model = AsyncMock()
    entered_model = asyncio.Event()

    async def wait_for_cancellation(*args: object, **kwargs: object) -> None:
        entered_model.set()
        await asyncio.Future()

    model.complete.side_effect = wait_for_cancellation
    sandbox = AsyncMock()
    with (
        patch("agent_forge.sandbox.factory.create_sandbox", return_value=sandbox),
        patch("agent_forge.cli.run_support.create_provider", return_value=model),
    ):
        task = asyncio.create_task(
            _run_agent(
                "Fix a fixture",
                str(dirty_repository),
                ForgeConfig(),
                "gemini",
                "test-key",
                verify_command="check fixture",
            )
        )
        await asyncio.wait_for(entered_model.wait(), timeout=5)
        candidate = Path(sandbox.start.call_args.kwargs["repo_path"])
        (candidate / "app.txt").write_text("agent change\n")
        task.cancel()
        with pytest.raises(asyncio.CancelledError):
            await task

    assert not candidate.exists()
    sandbox.stop.assert_awaited()
    model.close.assert_awaited_once()
    assert (dirty_repository / "app.txt").read_text() == "user change\n"
    assert (dirty_repository / "untracked.txt").read_text() == "keep me\n"


def test_captured_patch_skips_untracked_test_caches(dirty_repository: Path) -> None:
    """Caches left by running tests stay out of the patch; real edits stay in."""
    from agent_forge.agent.verification import VerificationWorkspace

    with VerificationWorkspace(str(dirty_repository), "true") as checkout:
        (checkout.workspace / "app.txt").write_text("fixed\n")
        (checkout.workspace / "new_module.py").write_text("x = 1\n")
        cache = checkout.workspace / "__pycache__"
        cache.mkdir()
        (cache / "app.cpython-313.pyc").write_bytes(b"\x00compiled")
        (checkout.workspace / ".pytest_cache").mkdir()
        (checkout.workspace / ".pytest_cache" / "README.md").write_text("cache\n")

        patch_text = checkout.capture_patch()

    assert "app.txt" in patch_text
    assert "new_module.py" in patch_text
    assert "__pycache__" not in patch_text
    assert ".pytest_cache" not in patch_text


def test_patch_digest_covers_exact_bytes() -> None:
    from agent_forge.agent.verification import VerificationResult

    patch_text = "diff --git a/f b/f\r\n+café\udcff\r\n"
    result = VerificationResult(
        base_revision="a" * 40, patch=patch_text, reason="verified", command="check"
    )
    expected = b"diff --git a/f b/f\r\n+caf\xc3\xa9\xff\r\n"

    assert result.patch_bytes == expected
    assert result.patch_sha256 == hashlib.sha256(expected).hexdigest()
    lf_only = VerificationResult(
        base_revision="a" * 40,
        patch=patch_text.replace("\r\n", "\n"),
        reason="verified",
        command="check",
    )
    assert lf_only.patch_sha256 != result.patch_sha256


@pytest.mark.parametrize(("kind", "patch_text"), [("patch", "diff\n"), ("artifacts", "")])
def test_run_report_lists_patch_digest_only_for_patch_runs(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, kind: str, patch_text: str
) -> None:
    from agent_forge.agent.models import AgentConfig, AgentRun
    from agent_forge.agent.verification import VerificationResult
    from agent_forge.cli.run_support import _run_output_payload

    monkeypatch.setattr("agent_forge.cli.run_support.USER_CONFIG_DIR", tmp_path)
    run = AgentRun(task="t", repo_path=str(tmp_path), config=AgentConfig())
    run.verification = VerificationResult(
        base_revision="a" * 40, patch=patch_text, reason="verified", command="check", kind=kind
    )

    verification = _run_output_payload(run)["verification"]

    assert isinstance(verification, dict)
    if kind == "patch":
        assert verification["patch_sha256"] == hashlib.sha256(b"diff\n").hexdigest()
    else:
        assert "patch_sha256" not in verification
