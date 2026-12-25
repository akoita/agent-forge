"""The receipt and the report record which sandbox ran the independent check."""

from __future__ import annotations

import subprocess
from dataclasses import asdict
from typing import TYPE_CHECKING, Any

import pytest

from agent_forge.agent.check_sandbox import clean_sandbox_record, sandbox_phrase
from agent_forge.agent.frozen_spec import FrozenSpec, SpecCheck
from agent_forge.agent.journal import JournalEntry
from agent_forge.agent.receipt import build_turn_receipt, receipt_markdown
from agent_forge.agent.verification import VerificationResult, VerificationWorkspace
from agent_forge.sandbox.base import SandboxConfig
from agent_forge.testing import FolderSandbox

if TYPE_CHECKING:
    from pathlib import Path


class _NamedSandbox(FolderSandbox):
    """A stand-in that describes itself, paths included, as a real backend might."""

    def describe(self) -> dict[str, str]:
        return {
            "backend": "bwrap",
            "label": "OS sandbox (stand-in)",
            "launcher": "/home/someone/bin/forge-sandbox",
            "image": "registry.example.com/team/image:1",
            "limits": "memory only",
        }


def test_the_record_holds_no_paths() -> None:
    record = clean_sandbox_record(_NamedSandbox().describe())

    assert record == {
        "backend": "bwrap",
        "label": "OS sandbox (stand-in)",
        "launcher": "forge-sandbox",
    }


@pytest.mark.parametrize(
    ("value", "expected"),
    [
        ({"label": "/opt/launcher", "backend": "bwrap"}, {"backend": "bwrap"}),
        ({"launcher": "C:\\tools\\forge-sandbox.exe"}, {"launcher": "forge-sandbox.exe"}),
        ({"runtime": "runsc\n`x`"}, {"runtime": "runsc 'x'"}),
        ({"backend": 3}, None),
        ("docker", None),
        (None, None),
    ],
)
def test_saved_records_are_cleaned(value: object, expected: dict[str, str] | None) -> None:
    assert clean_sandbox_record(value) == expected


@pytest.mark.asyncio
async def test_the_record_comes_from_the_sandbox_that_ran_the_check(tmp_path: Path) -> None:
    repo = tmp_path / "repo"
    repo.mkdir()
    (repo / "app.txt").write_text("committed\n")
    for args in (
        ["init", "-q"],
        ["add", "app.txt"],
        ["-c", "user.name=T", "-c", "user.email=t@example.com", "commit", "-qm", "base"],
    ):
        subprocess.run(["git", "-c", "commit.gpgsign=false", *args], cwd=repo, check=True)  # noqa: S603, S607

    # The settings ask for one thing; the record says what actually ran.
    with VerificationWorkspace(str(repo), "true") as workspace:
        (workspace.workspace / "added.txt").write_text("new\n")
        result = await workspace.verify(
            SandboxConfig(backend="docker"), None, sandbox_factory=_NamedSandbox
        )

    assert result.passed
    assert result.sandbox is not None
    assert result.sandbox["label"] == "OS sandbox (stand-in)"
    assert result.sandbox["backend"] == "bwrap"
    saved = asdict(result)
    assert VerificationResult(**saved).sandbox == result.sandbox


@pytest.mark.asyncio
async def test_a_later_start_does_not_replace_unconfirmed_folders(tmp_path: Path) -> None:
    repo = tmp_path / "repo"
    repo.mkdir()
    (repo / "app.txt").write_text("committed\n")
    for args in (
        ["init", "-q"],
        ["add", "app.txt"],
        ["-c", "user.name=T", "-c", "user.email=t@example.com", "commit", "-qm", "base"],
    ):
        subprocess.run(["git", "-c", "commit.gpgsign=false", *args], cwd=repo, check=True)  # noqa: S603, S607
    started: list[_DockerLike] = []

    class _DockerLike(FolderSandbox):
        def describe(self) -> dict[str, str]:
            if self is not started[0]:
                return {"backend": "docker", "label": "Docker container"}
            return {
                "backend": "docker",
                "label": "Docker container, folders not confirmed",
                "mounts": "unconfirmed",
            }

    def factory(config: SandboxConfig) -> _DockerLike:
        started.append(_DockerLike(config))
        return started[-1]

    spec = FrozenSpec(
        title="t",
        digest="0" * 64,
        goal="g",
        non_goals="n",
        checks=(SpecCheck("A1", "holds", "true"),),
    )
    with VerificationWorkspace(str(repo), "true", spec=spec) as workspace:
        (workspace.workspace / "added.txt").write_text("new\n")
        result = await workspace.verify(SandboxConfig(), None, sandbox_factory=factory)

    assert result.passed
    assert len(started) == 2
    assert result.sandbox is not None
    assert result.sandbox["mounts"] == "unconfirmed"
    assert result.sandbox["label"].endswith("folders not confirmed")


@pytest.mark.asyncio
@pytest.mark.parametrize("unconfirmed", [False, True])
async def test_the_original_tests_comparison_does_not_rename_the_record(
    tmp_path: Path, *, unconfirmed: bool
) -> None:
    repo = tmp_path / "repo"
    (repo / "tests").mkdir(parents=True)
    (repo / "tests" / "test_app.py").write_text("before\n")
    for args in (
        ["init", "-q"],
        ["add", "."],
        ["-c", "user.name=T", "-c", "user.email=t@example.com", "commit", "-qm", "base"],
    ):
        subprocess.run(["git", "-c", "commit.gpgsign=false", *args], cwd=repo, check=True)  # noqa: S603, S607
    started: list[FolderSandbox] = []

    class _Changing(FolderSandbox):
        def describe(self) -> dict[str, str]:
            if self is started[0]:
                return {"backend": "bwrap", "label": "first"}
            later = {"backend": "docker", "label": "second"}
            return {**later, "mounts": "unconfirmed"} if unconfirmed else later

    def factory(config: SandboxConfig) -> _Changing:
        started.append(_Changing(config))
        return started[-1]

    with VerificationWorkspace(
        str(repo), "true", compare_original_tests=True, test_paths=["tests/**"]
    ) as workspace:
        (workspace.workspace / "tests" / "test_app.py").write_text("after\n")
        result = await workspace.verify(SandboxConfig(), None, sandbox_factory=factory)

    assert len(started) > 1
    assert result.sandbox is not None
    assert result.sandbox["backend"] == "bwrap"
    assert result.sandbox["label"] == ("first, folders not confirmed" if unconfirmed else "first")
    assert result.sandbox.get("mounts") == ("unconfirmed" if unconfirmed else None)


def _receipt(data: dict[str, Any]) -> dict[str, Any]:
    entry = JournalEntry(
        run_id="run",
        seq=0,
        iteration=0,
        kind="verification_recorded",
        data={"command": "pytest", "passed": True, "reason": "verified", **data},
        timestamp="2026-01-01T00:00:00+00:00",
    )
    return build_turn_receipt([entry])


def test_the_check_line_names_the_sandbox() -> None:
    receipt = _receipt({"sandbox": {"label": "OS sandbox (bubblewrap)", "backend": "bwrap"}})

    assert "- `pytest`: passed (verified), in OS sandbox (bubblewrap)" in receipt_markdown(receipt)
    assert receipt["verification"]["sandbox"]["backend"] == "bwrap"


def test_an_older_record_says_not_recorded() -> None:
    receipt = _receipt({})

    assert "sandbox" not in receipt["verification"]
    assert "- `pytest`: passed (verified), sandbox not recorded" in receipt_markdown(receipt)
    assert sandbox_phrase({"runtime": "runsc"}) == "sandbox not recorded"
