"""``agent-forge submit`` against a stand-in server."""

from __future__ import annotations

import subprocess
from typing import TYPE_CHECKING, Any

import httpx
import pytest
from click.testing import CliRunner

from agent_forge_cloud.cli.submit import submit

if TYPE_CHECKING:
    from pathlib import Path

PATCH = "diff --git a/app.py b/app.py\n--- a/app.py\n+++ b/app.py\n@@ -1 +1 @@\n-old\n+new\n"


@pytest.fixture
def repo(tmp_path: Path) -> Path:
    folder = tmp_path / "repo"
    folder.mkdir()
    (folder / "app.py").write_text("old\n")
    for args in (
        ["init", "-q"],
        ["add", "-A"],
        ["-c", "user.name=t", "-c", "user.email=t@t", "commit", "-qm", "first"],
    ):
        subprocess.run(["git", "-C", str(folder), *args], check=True)  # noqa: S603, S607
    return folder


def _serve(monkeypatch: pytest.MonkeyPatch, *, end: str, upload: int = 201) -> list[str]:
    """Answer as the service does; return the calls it gets."""
    calls: list[str] = []
    states = iter(["accepted", "running", end])

    def status() -> dict[str, Any]:
        state = next(states)
        error = {
            "code": "sandbox_execution_failed",
            "message": "tests [failed]",
            "retryable": False,
        }
        return {
            "run_id": "run_1",
            "status": state,
            "created_at": "now",
            "client": {"name": "c", "request_id": "1"},
            "profile": {"id": "thorough"},
            "status_url": "/v1/runs/run_1",
            "artifacts": [],
            "error": error if state == "failed" else None,
        }

    def answer(request: httpx.Request) -> httpx.Response:
        calls.append(f"{request.method} {request.url.path}")
        assert request.headers["X-Agent-Forge-API-Key"] == "secret"
        if request.url.path == "/v1/sources":
            if upload != 201:
                return httpx.Response(upload, json={"detail": "invalid service API key"})
            body = {"uri": "upload://src_1", "size_bytes": 1, "sha256": "0"}
            return httpx.Response(201, json={**body, "expires_in_seconds": 1})
        if request.url.path.endswith("/report"):
            report = {"schema_version": "s", "run_id": "run_1", "summary": "Verified: ok"}
            return httpx.Response(200, json={**report, "patch": PATCH})
        if request.url.path.endswith("/receipt"):
            change = {"path": "app.py", "added": 1, "removed": 1, "edits": 1}
            receipt = {"run_id": "run_1", "files": [change], "commands": [], "tokens": {}}
            rest = {"cost_usd": 0, "duration_seconds": 1, "tool_calls": 1, "state": "completed"}
            return httpx.Response(200, json={**receipt, **rest, "problems": []})
        return httpx.Response(200, json=status())

    real = httpx.AsyncClient
    monkeypatch.setattr(
        httpx, "AsyncClient", lambda **kw: real(transport=httpx.MockTransport(answer), **kw)
    )
    monkeypatch.setenv("AGENT_FORGE_LOCAL_CLIENT_KEY", "secret")
    return calls


def _submit(repo: Path, *extra: str) -> Any:
    args = ["--repo", str(repo), "--task", "fix", "--verify-command", "true", *extra]
    return CliRunner().invoke(submit, args)


def test_the_verified_patch_is_saved_and_applied(
    repo: Path, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    calls = _serve(monkeypatch, end="completed")
    saved = tmp_path / "out.patch"

    result = _submit(repo, "--output", str(saved), "--apply")

    assert result.exit_code == 0, result.output
    assert saved.read_text() == PATCH
    assert (repo / "app.py").read_text() == "new\n"
    assert "Changed: app.py" in result.output
    assert calls[:2] == ["POST /v1/sources", "POST /v1/runs"]


def test_files_stay_as_they_are_without_apply(
    repo: Path, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    _serve(monkeypatch, end="completed")
    (repo / "draft.txt").write_text("mine")

    result = _submit(repo, "--output", str(tmp_path / "out.patch"))

    assert result.exit_code == 0, result.output
    assert (repo / "app.py").read_text() == "old\n"
    assert "uncommitted changes are not sent" in result.output


def test_a_failed_run_says_why_and_changes_nothing(
    repo: Path, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    _serve(monkeypatch, end="failed")

    result = _submit(repo, "--output", str(tmp_path / "out.patch"), "--apply")

    assert result.exit_code == 1
    assert "tests [failed]" in result.output
    assert not (tmp_path / "out.patch").exists()
    assert (repo / "app.py").read_text() == "old\n"


def test_a_wrong_key_names_the_variable(repo: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    _serve(monkeypatch, end="completed", upload=401)

    result = _submit(repo)

    assert result.exit_code == 1
    assert "Set AGENT_FORGE_LOCAL_CLIENT_KEY" in result.output


def test_a_folder_without_a_commit_is_refused(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    calls = _serve(monkeypatch, end="completed")

    result = _submit(tmp_path)

    assert result.exit_code == 1
    assert "at least one commit" in result.output
    assert not calls
