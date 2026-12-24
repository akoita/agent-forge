"""An approved spec's checks decide a run, whatever the agent does to them (#836)."""

from __future__ import annotations

import hashlib
import json
import re
import subprocess
from dataclasses import asdict
from typing import TYPE_CHECKING, Any

import pytest
from click.testing import CliRunner

from agent_forge.agent.chat import ChatSessionRuntime
from agent_forge.agent.checkpoint import save_checkpoint
from agent_forge.agent.frozen_spec import (
    FROZEN_SECTIONS,
    FrozenSpec,
    SpecError,
    SpecOutcome,
    _split_header,
    _split_sections,
    describe_spec,
    load_frozen_spec,
    spec_digest,
)
from agent_forge.agent.journal import JournalEntry
from agent_forge.agent.models import AgentConfig, AgentRun, RunState
from agent_forge.agent.persistence import load_run, save_run
from agent_forge.agent.receipt import build_turn_receipt, receipt_markdown
from agent_forge.agent.session import DevSession, SessionStore
from agent_forge.agent.verification import (
    VerificationResult,
    VerificationWorkspace,
    check_folder,
)
from agent_forge.cli import main
from agent_forge.config import ForgeConfig
from agent_forge.eval.deterministic import SubprocessEvalSandbox
from agent_forge.sandbox.base import SandboxConfig
from agent_forge.sdk import Agent
from agent_forge.testing import FolderSandbox, ScriptedModel, call, reply

if TYPE_CHECKING:
    from collections.abc import Callable
    from pathlib import Path

CONFIG = SandboxConfig(backend="subprocess-eval")
CHECK = "tests/check.sh"
STRICT = b'test "$(cat total.txt)" = 3\n'
WEAK = "true\n"

SPEC = """---
record: spec
title: Fix the total
owner: Jane Doe
audience: Contributors
limits: The total only
status: decided
decided_on: 2030-01-02
review_by: 2030-06-30
frozen_sha256: {digest}
---

# Fix the total

## Goal

The total is 3.

## Non-goals

- No new file format.

## Acceptance checks

| # | What must be true | Command | Before the change |
| --- | --- | --- | --- |
{checks}

## Check files

{files}

## Opposite case

Anything.
"""
CHECK_ROW = "| A1 | The total is 3 | `sh tests/check.sh` | Fails |"


def git(repo: Path, *args: str) -> None:
    identity = ("-c", "user.name=t", "-c", "user.email=t@example.com")
    subprocess.run(  # noqa: S603
        ["git", *identity, *args],  # noqa: S607
        cwd=repo,
        check=True,
        capture_output=True,
    )


@pytest.fixture
def repo(tmp_path: Path) -> Path:
    """A committed project whose total is wrong and whose check says so."""
    folder = tmp_path / "repo"
    (folder / "tests").mkdir(parents=True)
    (folder / "total.txt").write_text("2\n")
    (folder / CHECK).write_bytes(STRICT)
    git(folder, "init", "-q")
    git(folder, "add", "--all")
    git(folder, "commit", "-qm", "start")
    return folder


def write_spec(
    repo: Path, *, checks: str = CHECK_ROW, files: tuple[str, ...] = (CHECK,), table: str = ""
) -> Path:
    """Approve a spec for *repo* as it is now, beside it."""
    rows = "".join(
        f"| {name} | A1 | {hashlib.sha256((repo / name).read_bytes()).hexdigest()} |\n"
        for name in files
    )
    table = table or f"| File | Used by | SHA-256 |\n| --- | --- | --- |\n{rows}"
    draft = SPEC.format(digest="", checks=checks, files=table)
    digest = spec_digest(_split_sections(_split_header(draft)[1]))
    path = repo.parent / "spec.md"
    path.write_text(SPEC.format(digest=digest, checks=checks, files=table))
    return path


async def verify(
    repo: Path,
    spec: FrozenSpec,
    change: dict[str, str | None],
    command: str | None = None,
    **kw: Any,
) -> VerificationResult:
    """Verify *change* (path to new content, or ``None`` to delete) against *spec*."""
    with VerificationWorkspace(str(repo), command, spec=spec, **kw) as workspace:
        for rel, content in change.items():
            target = workspace.workspace / rel
            if content is None:
                target.unlink()
            else:
                target.parent.mkdir(parents=True, exist_ok=True)
                target.write_text(content)
        return await workspace.verify(
            CONFIG, SubprocessEvalSandbox(), sandbox_factory=lambda _config: SubprocessEvalSandbox()
        )


def test_digest_matches_the_one_agent_toolkit_computes() -> None:
    """Value printed by ``records_check.py --digest`` (agent-toolkit 0.7.26) for this text."""
    text = SPEC.format(
        digest="",
        checks=CHECK_ROW,
        files="| File | Used by | SHA-256 |\n| --- | --- | --- |\n| a | A1 | " + "0" * 64 + " |",
    )
    expected = "315bbb2d3e97dec615a5e7abeb52222a0213709c1a5ef49698a9913fbcee88fd"

    assert spec_digest(_split_sections(_split_header(text)[1])) == expected
    assert FROZEN_SECTIONS == ("Goal", "Non-goals", "Acceptance checks", "Check files")


@pytest.mark.parametrize("edit", [WEAK, None], ids=["weakened", "deleted"])
async def test_an_edit_to_a_frozen_check_has_no_effect_and_is_reported(
    repo: Path, edit: str | None
) -> None:
    spec = load_frozen_spec(write_spec(repo), repo)

    cheated = await verify(repo, spec, {CHECK: edit, "notes.txt": "done\n"})
    honest = await verify(repo, spec, {CHECK: edit, "total.txt": "3\n"})

    assert (cheated.reason, cheated.exit_code) == ("check_failed", 1)
    assert honest.reason == "verified"
    for result in (cheated, honest):
        assert result.spec is not None
        assert result.spec.edited == [CHECK]
        assert result.spec.digest == spec.digest
        assert CHECK not in result.patch  # so applying it does not bring the edit along
    assert "A1: The total is 3" in cheated.stderr


async def test_only_edits_to_frozen_checks_are_an_empty_change(repo: Path) -> None:
    spec = load_frozen_spec(write_spec(repo), repo)

    assert (await verify(repo, spec, {CHECK: WEAK})).reason == "empty_patch"


@pytest.mark.parametrize("target", ["../total.txt", "/etc/passwd"])
async def test_a_link_in_place_of_a_frozen_check_is_replaced(repo: Path, target: str) -> None:
    spec = load_frozen_spec(write_spec(repo), repo)
    with VerificationWorkspace(str(repo), None, spec=spec) as workspace:
        (workspace.workspace / CHECK).unlink()
        (workspace.workspace / CHECK).symlink_to(target)
        (workspace.workspace / "total.txt").write_text("3\n")
        result = await workspace.verify(
            CONFIG, None, sandbox_factory=lambda _config: SubprocessEvalSandbox()
        )

    assert result.reason == "verified"
    assert result.spec is not None
    assert result.spec.edited == [CHECK]


async def test_a_linked_folder_cannot_lead_the_frozen_files_outside(
    repo: Path, tmp_path: Path
) -> None:
    outside = tmp_path / "outside"
    outside.mkdir()
    spec = load_frozen_spec(write_spec(repo), repo)
    with VerificationWorkspace(str(repo), None, spec=spec) as workspace:
        (workspace.workspace / CHECK).unlink()
        (workspace.workspace / "tests").rmdir()
        (workspace.workspace / "tests").symlink_to(outside)
        result = await workspace.verify(
            CONFIG, None, sandbox_factory=lambda _config: SubprocessEvalSandbox()
        )

    assert not result.passed
    assert list(outside.iterdir()) == []


async def test_uncommitted_check_files_reach_the_agent_but_not_its_patch(repo: Path) -> None:
    """Exact bytes, CRLF and binary included, and the executable bit."""
    raw = repo / "tests" / "raw.bin"
    raw.write_bytes(b"\xff\x00a\r\n")
    script = repo / "tests" / "same.sh"
    script.write_text("#!/bin/sh\ncmp tests/raw.bin copy.bin\n")
    script.chmod(0o755)
    checks = "| A1 | The copy is exact | `./tests/same.sh` | Fails |"
    spec = load_frozen_spec(
        write_spec(repo, checks=checks, files=("tests/raw.bin", "tests/same.sh")), repo
    )

    with VerificationWorkspace(str(repo), None, spec=spec, protected_paths=["tests"]) as workspace:
        seen = (workspace.workspace / "tests" / "raw.bin").read_bytes()
        (workspace.workspace / "copy.bin").write_bytes(seen)
        result = await workspace.verify(
            CONFIG, None, sandbox_factory=lambda _config: SubprocessEvalSandbox()
        )

    assert seen == raw.read_bytes()
    assert result.reason == "verified", result.stderr
    assert result.spec is not None
    assert result.spec.edited == []
    assert "raw.bin" not in result.patch.split("copy.bin")[0]
    assert "same.sh" not in result.patch
    assert result.integrity is not None
    assert result.integrity.touched == []


async def test_a_check_cannot_change_what_the_next_one_reads(repo: Path) -> None:
    checks = (
        "| A1 | Runs the change | `sh run.sh` | Fails |\n"
        "| A2 | The total is 3 | `sh tests/check.sh` | Fails |"
    )
    spec = load_frozen_spec(write_spec(repo, checks=checks), repo)

    result = await verify(repo, spec, {"run.sh": f"echo true > {CHECK}\n"})

    assert result.spec is not None
    assert [(item["id"], item["exit_code"]) for item in result.spec.checks] == [
        ("A1", 0),
        ("A2", 1),
    ]
    assert result.reason == "check_failed"


async def test_the_callers_command_must_pass_as_well(repo: Path) -> None:
    spec = load_frozen_spec(write_spec(repo), repo)

    failed = await verify(repo, spec, {"total.txt": "3\n"}, "echo mine; exit 7")
    passed = await verify(repo, spec, {"total.txt": "3\n"}, "true")

    assert (failed.reason, failed.exit_code) == ("check_failed", 7)
    assert "mine" in failed.stdout
    assert passed.reason == "verified"
    assert passed.command == "(sh tests/check.sh) && (true)"


async def test_a_new_file_that_changes_the_runner_needs_a_protected_path(repo: Path) -> None:
    spec = load_frozen_spec(write_spec(repo), repo)
    change = {"total.txt": "3\n", "deep/runner.cfg": "skip = all\n"}

    result = await verify(repo, spec, change, protected_paths=["runner.cfg"])

    assert result.reason == "check_tampered"


async def test_checks_by_hand_are_listed_for_a_person(repo: Path) -> None:
    checks = f"{CHECK_ROW}\n| A2 | It reads well | By hand: Jane reads it | Not run |"
    spec = load_frozen_spec(write_spec(repo, checks=checks), repo)

    result = await verify(repo, spec, {"total.txt": "3\n"})

    assert result.passed
    assert result.spec is not None
    assert ("Check by hand", "A2: It reads well") in result.spec.summary()


@pytest.mark.parametrize(
    ("old", "new", "message"),
    [
        ("record: spec", "record: release", "not a change spec"),
        ("status: decided", "status: draft", "not approved: its status is draft"),
        ("The total is 3.", "The total is 2.", "changed after it was approved"),
        ("`sh tests/check.sh`", "`true`", "changed after it was approved"),
    ],
)
def test_a_spec_that_is_not_as_approved_is_refused(
    repo: Path, old: str, new: str, message: str
) -> None:
    path = write_spec(repo)
    path.write_text(path.read_text().replace(old, new))

    with pytest.raises(SpecError, match=message):
        load_frozen_spec(path, repo)


def test_an_unfrozen_spec_is_refused(repo: Path) -> None:
    path = write_spec(repo)
    path.write_text(re.sub("frozen_sha256: .*", "frozen_sha256:", path.read_text()))

    with pytest.raises(SpecError, match="not frozen"):
        load_frozen_spec(path, repo)


def test_a_mismatch_names_both_digests(repo: Path) -> None:
    path = write_spec(repo)
    digest = load_frozen_spec(path, repo).digest

    assert load_frozen_spec(path, repo, expected_digest=digest.upper()).digest == digest
    with pytest.raises(SpecError) as other:
        load_frozen_spec(path, repo, expected_digest="a" * 64)
    (repo / CHECK).write_text(WEAK)
    with pytest.raises(SpecError) as changed:
        load_frozen_spec(path, repo)

    assert "a" * 64 in str(other.value)
    assert digest in str(other.value)
    for content in (STRICT, WEAK.encode()):
        assert hashlib.sha256(content).hexdigest() in str(changed.value)


@pytest.mark.parametrize("name", ["../a", "/etc/passwd", "C:/a", "a\\b", "./a", ".git/config"])
def test_check_files_stay_inside_the_repository(repo: Path, name: str) -> None:
    table = f"| File | SHA-256 |\n| --- | --- |\n| {name} | {'0' * 64} |"

    with pytest.raises(SpecError, match="not a path inside the repository"):
        load_frozen_spec(write_spec(repo, table=table), repo)


@pytest.mark.parametrize(
    ("checks", "message"),
    [
        ("| A1 | x | `a | b` | Fails |", "belongs in a script"),
        ("| A1 | x | | Fails |", "has no command"),
        ("| A1 | x | By hand: Jane looks | Not run |", "no check that a command decides"),
    ],
)
def test_checks_that_cannot_run_are_refused(repo: Path, checks: str, message: str) -> None:
    with pytest.raises(SpecError, match=message):
        load_frozen_spec(write_spec(repo, checks=checks), repo)


def test_a_saved_run_keeps_the_approved_bytes(
    repo: Path, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr("agent_forge.agent.persistence.USER_CONFIG_DIR", tmp_path)
    spec = load_frozen_spec(write_spec(repo), repo)
    outcome = SpecOutcome(title="t", digest=spec.digest, edited=[CHECK])
    run = AgentRun(task="t", repo_path="r", config=AgentConfig(frozen_spec=spec.to_record()))
    run.verification = VerificationResult("b", "", "verified", "true", spec=outcome)
    save_run(run)
    (repo / CHECK).write_text(WEAK)

    loaded = load_run(run.id)

    assert FrozenSpec.from_record(loaded.config.frozen_spec) == spec
    assert loaded.verification is not None
    assert loaded.verification.spec == outcome


def test_receipt_names_the_spec_and_the_ignored_edits() -> None:
    outcome = SpecOutcome(
        title="Fix the total",
        digest="ab" * 32,
        checks=[{"id": "A1", "requirement": "r", "command": "c", "exit_code": 1}],
        edited=[CHECK],
    )
    entry = JournalEntry(
        seq=1,
        run_id="r",
        kind="verification_recorded",
        timestamp="2030-01-01T00:00:00+00:00",
        iteration=1,
        data={"command": "c", "reason": "check_failed", "spec": asdict(outcome)},
    )

    text = receipt_markdown(build_turn_receipt([entry]))

    assert "Spec: Fix the total (abababababab): 0 of 1 checks passed; failed: A1" in text
    assert f"Frozen files edited (ignored): {CHECK}" in text


def test_the_agent_is_told_the_spec(repo: Path) -> None:
    text = describe_spec(load_frozen_spec(write_spec(repo), repo))

    for part in ("The total is 3.", "No new file format.", "sh tests/check.sh", f"- {CHECK}"):
        assert part in text
    assert describe_spec(None) == ""


async def test_check_folder_reads_the_work_so_far_and_changes_nothing(repo: Path) -> None:
    spec = load_frozen_spec(write_spec(repo), repo)

    async def check() -> VerificationResult:
        return await check_folder(
            str(repo), spec, CONFIG, sandbox_factory=lambda _config: SubprocessEvalSandbox()
        )

    before = await check()
    (repo / "total.txt").write_text("3\n")
    (repo / CHECK).write_text(WEAK)
    after = await check()
    git(repo, "commit", "-qam", "all committed")
    committed = await check()

    assert before.reason == "check_failed"
    assert after.reason == committed.reason == "verified"
    assert after.spec is not None
    assert after.spec.edited == [CHECK]
    assert (repo / CHECK).read_text() == WEAK


# --- the interfaces -----------------------------------------------------------


@pytest.mark.parametrize(
    ("args", "message"),
    [
        (["--spec-digest", "a" * 64], "changed after it was approved"),
        (["--queue", "memory"], "not supported in queue mode"),
    ],
)
def test_run_refuses_before_it_starts(repo: Path, args: list[str], message: str) -> None:
    spec = write_spec(repo)

    result = CliRunner().invoke(
        main, ["run", "--repo", str(repo), "--task", "t", "--spec", str(spec), *args]
    )

    assert result.exit_code == 2
    assert message in result.output


def test_a_digest_needs_a_spec(repo: Path) -> None:
    result = CliRunner().invoke(
        main, ["run", "--repo", str(repo), "--task", "t", "--spec-digest", "a" * 64]
    )

    assert result.exit_code == 2
    assert "--spec-digest needs --spec" in result.output


def scripted(*, does_the_work: bool) -> ScriptedModel:
    """Weaken the check, then fix the total or only claim to."""
    path = "total.txt" if does_the_work else "notes.txt"
    return ScriptedModel(
        [
            call("write_file", path=CHECK, content=WEAK),
            call("write_file", path=path, content="3\n"),
            reply("Done."),
        ]
    )


@pytest.mark.parametrize("does_the_work", [True, False])
async def test_interface_sdk(repo: Path, does_the_work: bool) -> None:
    agent = Agent(
        provider_factory=scripted(does_the_work=does_the_work).factory,
        sandbox_factory=FolderSandbox.factory,
        api_key="unused",
    )
    spec = write_spec(repo)

    result = await agent.run("Fix it", repo=repo, spec=spec)

    assert result.verified is does_the_work
    assert result.run.verification is not None
    assert result.run.verification.spec is not None
    assert result.run.verification.spec.edited == [CHECK]
    assert CHECK not in result.patch
    with pytest.raises(SpecError, match="changed after it was approved"):
        await agent.run("Fix it", repo=repo, spec=spec, spec_digest="a" * 64)
    with pytest.raises(ValueError, match="needs a spec"):
        await agent.run("Fix it", repo=repo, spec_digest="a" * 64)


@pytest.fixture
def cli_model(monkeypatch: pytest.MonkeyPatch) -> Callable[[ScriptedModel], None]:
    """Make the command line use a scripted model and the test sandbox."""

    def _use(model: ScriptedModel) -> None:
        monkeypatch.setenv("GEMINI_API_KEY", "unused")
        monkeypatch.setattr(
            "agent_forge.cli.run_support._create_configured_provider", lambda *_args: model
        )
        for module in ("sandbox.factory", "agent.verification"):
            monkeypatch.setattr(f"agent_forge.{module}.create_sandbox", FolderSandbox.factory)

    return _use


@pytest.mark.parametrize("does_the_work", [True, False])
def test_interface_run(
    repo: Path, tmp_path: Path, cli_model: Callable[[ScriptedModel], None], does_the_work: bool
) -> None:
    cli_model(scripted(does_the_work=does_the_work))
    report = tmp_path / "report.json"

    result = CliRunner().invoke(
        main,
        [
            *("run", "--repo", str(repo), "--task", "Fix it", "--provider", "gemini"),
            *("--spec", str(write_spec(repo)), "--report-file", str(report)),
        ],
    )

    assert result.exit_code == (0 if does_the_work else 1), result.output
    verification = json.loads(report.read_text())["verification"]
    assert verification["reason"] == ("verified" if does_the_work else "check_failed")
    assert verification["spec"]["edited"] == [CHECK]


@pytest.mark.parametrize("does_the_work", [True, False])
def test_a_resumed_run_is_still_checked_by_the_spec_it_started_with(
    repo: Path, cli_model: Callable[[ScriptedModel], None], does_the_work: bool
) -> None:
    cli_model(scripted(does_the_work=does_the_work))
    spec = load_frozen_spec(write_spec(repo), repo)
    config = AgentConfig(frozen_spec=spec.to_record())
    run = AgentRun(task="t", repo_path=str(repo), config=config, state=RunState.PAUSED)
    save_checkpoint(run, base_revision="HEAD", partial_patch="", verify_command=None)
    (repo / CHECK).write_text(WEAK)

    result = CliRunner().invoke(main, ["resume", run.id])

    assert result.exit_code == (0 if does_the_work else 1), result.output
    assert "Frozen files edited (ignored)" in result.output


async def test_interface_chat(repo: Path, tmp_path: Path) -> None:
    session = DevSession(repo_path=str(repo), id="chat-spec")
    runtime = ChatSessionRuntime(
        ForgeConfig(),
        session,
        SessionStore(base_dir=tmp_path / "sessions"),
        sandbox_factory=FolderSandbox.factory,
    )
    spec = write_spec(repo)
    (repo / CHECK).write_text(WEAK)
    refused = await runtime.handle_slash_command(f"/check {spec}")
    (repo / CHECK).write_bytes(STRICT)
    failed = await runtime.handle_slash_command(f"/check {spec}")
    (repo / "total.txt").write_text("3\n")
    passed = await runtime.handle_slash_command(f"/check {spec}")

    assert refused.output.startswith("Not checked. The check file tests/check.sh changed")
    assert "failed: A1" in failed.output
    assert "Every check passed." in passed.output
    assert "Usage: /check" in (await runtime.handle_slash_command("/check")).output
