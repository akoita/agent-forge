"""A release is reviewed against the plan its owner froze before it (#862)."""

from __future__ import annotations

import json
from datetime import date
from typing import TYPE_CHECKING

import pytest
from click.testing import CliRunner

from agent_forge.cli import main as cli
from agent_forge.release_review import (
    ReleaseRecordError,
    load_release_record,
    release_digest,
    render_results,
    review_release,
    sandbox_runner,
    write_results,
)
from agent_forge.sandbox.base import ExecResult, SandboxConfig

if TYPE_CHECKING:
    from pathlib import Path

PLAN = """\
## Goal

A new user installs the package and it starts.

## Evidence needed

| # | Signal | Where it comes from | Expected value or range | Command |
| --- | --- | --- | --- | --- |
| E1 | It installs | The wheel | `{version}` | `install app=={version} && app --version` |
| E2 | The report runs | The published wheel | exit 0 | `install app=={version} && app report` |
| E3 | No crash reports | Issue tracker | 0 open | By hand: the owner reads the tracker |

## When to check

| Check | When | Signals |
| --- | --- | --- |
| C1 | 2026-12-26, at release | E1, E2 |
| C2 | 2027-01-02 | E3 |

## Triggers

- **Roll back if:** E1 misses.
- **Adjust if:** E2 or E3 misses.
- **Keep if:** every signal meets its value at C2.
"""

REST = """\
## Results

| Signal | Deployed version confirmed | Actual value | Verdict | Time to gather |
| --- | --- | --- | --- | --- |
| E1 | | | Pending | |
| E2 | | | Pending | |
| E3 | {e3_confirmed} | {e3_actual} | {e3} | |

## Decision

Not decided yet.

## Evidence

- Assumption: the tracker is read by hand.
"""


def _digest() -> str:
    sections: dict[str, str] = {}
    name = ""
    for line in PLAN.split("\n"):
        if line.startswith("## "):
            name = line[3:]
            sections[name] = ""
        elif name:
            sections[name] += line + "\n"
    return release_digest(sections)


def _record(
    tmp_path: Path, *, frozen: str | None = None, e3: str = "Pending", plan: str = PLAN
) -> Path:
    digest = _digest() if frozen is None else frozen
    header = (
        "---\nrecord: release\ntitle: Release 1.4.0\nowner: Dana\nstatus: decided\n"
        f"released_on: 2026-12-26\nfrozen_sha256: {digest}\n---\n\n# Release 1.4.0\n\n"
    )
    rest = REST.format(
        e3=e3,
        e3_confirmed="yes, on 1.4.0" if e3 != "Pending" else "",
        e3_actual="0 reports" if e3 == "Meets" else "",
    )
    path = tmp_path / "release-1.4.0.md"
    path.write_text(header + plan + "\n" + rest)
    return path


class _Runner:
    """Answers each command as the published package would."""

    def __init__(self, answers: dict[str, ExecResult]) -> None:
        self.answers = answers
        self.ran: list[str] = []

    async def __call__(self, command: str) -> ExecResult:
        self.ran.append(command)
        for part, answer in self.answers.items():
            if part in command:
                return answer
        return ExecResult(0, "", "")


GOOD = {"app --version": ExecResult(0, "app 1.4.0\n", ""), "app report": ExecResult(0, "ok\n", "")}
AT_RELEASE = date(2026, 12, 26)
A_WEEK_LATER = date(2027, 1, 2)


def test_the_record_is_read_with_the_version_filled_in(tmp_path: Path) -> None:
    record = load_release_record(_record(tmp_path))

    assert (record.title, record.owner, record.version) == ("Release 1.4.0", "Dana", "1.4.0")
    assert record.frozen == "frozen"
    assert [signal.id for signal in record.signals] == ["E1", "E2", "E3"]
    assert record.signals[0].command == "install app==1.4.0 && app --version"
    assert record.signals[0].expected == "`1.4.0`"
    assert record.signals[2].command == ""
    assert record.signals[0].due == AT_RELEASE and record.signals[2].due == A_WEEK_LATER
    assert record.triggers["roll back"] == "E1 misses."


async def test_signals_are_read_by_their_commands_and_later_checks_stay_pending(
    tmp_path: Path,
) -> None:
    runner = _Runner(GOOD)
    review = await review_release(load_release_record(_record(tmp_path)), runner, today=AT_RELEASE)

    assert [item.verdict for item in review.results] == ["Meets", "Meets", "Pending"]
    assert review.results[0].confirmed == "yes: the command names 1.4.0"
    assert review.results[0].actual == "app 1.4.0"
    assert len(runner.ran) == 2
    assert review.proposal.decision == "wait" and "E3" in review.proposal.reason


async def test_keep_needs_every_signal_on_a_frozen_plan(tmp_path: Path) -> None:
    done = load_release_record(_record(tmp_path, e3="Meets"))
    review = await review_release(done, _Runner(GOOD), today=A_WEEK_LATER)

    assert [item.verdict for item in review.results] == ["Meets", "Meets", "Meets"]
    assert review.results[2].by_hand and review.results[2].actual == "0 reports"
    assert review.proposal.decision == "keep"
    assert "every signal meets its value at C2" in review.proposal.reason

    never = load_release_record(_record(tmp_path, frozen="", e3="Meets"))
    unfrozen = await review_release(never, _Runner(GOOD), today=A_WEEK_LATER)
    assert unfrozen.proposal.decision == "wait" and "never frozen" in unfrozen.proposal.reason


async def test_a_miss_named_by_the_roll_back_trigger_proposes_a_roll_back(tmp_path: Path) -> None:
    wrong = {**GOOD, "app --version": ExecResult(0, "app 1.3.9\n", "")}
    review = await review_release(
        load_release_record(_record(tmp_path)), _Runner(wrong), today=AT_RELEASE
    )

    assert review.results[0].verdict == "Misses"
    assert "no `1.4.0` in: app 1.3.9" in review.results[0].actual
    assert review.proposal.decision == "roll back"
    assert "E1 missed" in review.proposal.reason


async def test_any_other_miss_proposes_an_adjustment(tmp_path: Path) -> None:
    broken = {**GOOD, "app report": ExecResult(2, "", "Traceback: boom\n")}
    review = await review_release(
        load_release_record(_record(tmp_path)), _Runner(broken), today=AT_RELEASE
    )

    assert review.results[1].verdict == "Misses"
    assert review.results[1].actual == "exit 2: Traceback: boom"
    assert review.proposal.decision == "adjust"
    assert review.proposal.reason == "E2 missed. E2 or E3 misses."

    by_hand = load_release_record(_record(tmp_path, e3="Misses"))
    late = await review_release(by_hand, _Runner(GOOD), today=A_WEEK_LATER)
    assert late.proposal.decision == "adjust" and "E3 missed" in late.proposal.reason


async def test_a_command_that_names_no_version_is_no_evidence(tmp_path: Path) -> None:
    loose = PLAN.replace("`install app=={version} && app report`", "`app report`")
    runner = _Runner(GOOD)
    review = await review_release(
        load_release_record(_record(tmp_path, plan=loose, frozen="")), runner, today=AT_RELEASE
    )

    assert review.results[1].verdict == "Not enough evidence"
    assert "does not name the released version" in review.results[1].confirmed
    assert runner.ran == ["install app==1.4.0 && app --version"]


async def test_a_stopped_or_broken_run_is_no_evidence(tmp_path: Path) -> None:
    record = load_release_record(_record(tmp_path))
    slow = await review_release(
        record, _Runner({**GOOD, "app report": ExecResult(124, "", "")}), today=AT_RELEASE
    )

    async def cannot_start(_command: str) -> ExecResult:
        raise RuntimeError("no sandbox here")

    broken = await review_release(record, cannot_start, today=AT_RELEASE)

    assert slow.results[1].verdict == "Not enough evidence"
    assert slow.results[1].actual == "stopped at the time limit"
    assert [item.verdict for item in broken.results[:2]] == ["Not enough evidence"] * 2
    assert "no sandbox here" in broken.results[0].actual
    assert slow.proposal.decision == broken.proposal.decision == "wait"


async def test_a_plan_edited_after_the_release_is_no_test(tmp_path: Path) -> None:
    easier = PLAN.replace("E1 misses.", "never.")
    record = load_release_record(_record(tmp_path, plan=easier, frozen=_digest(), e3="Meets"))
    review = await review_release(record, _Runner(GOOD), today=A_WEEK_LATER)

    assert record.frozen == "changed"
    assert review.proposal.decision == "wait"
    assert "edited after it was frozen" in review.proposal.reason


async def test_without_commands_only_the_written_results_count(tmp_path: Path) -> None:
    review = await review_release(
        load_release_record(_record(tmp_path, e3="Meets")), None, today=A_WEEK_LATER
    )

    assert [item.verdict for item in review.results] == ["Pending", "Pending", "Meets"]
    assert all(item.by_hand for item in review.results)


async def test_results_are_written_back_and_the_plan_stays_frozen(tmp_path: Path) -> None:
    path = _record(tmp_path)
    review = await review_release(load_release_record(path), _Runner(GOOD), today=AT_RELEASE)

    write_results(review)

    again = load_release_record(path)
    text = path.read_text()
    assert again.frozen == "frozen"
    assert again.results["E1"].verdict == "Meets" and again.results["E3"].verdict == "Pending"
    assert "| E1 | yes: the command names 1.4.0 | app 1.4.0 | Meets |" in text
    assert "## Decision\n\nNot decided yet." in text and "- Assumption:" in text
    assert render_results(review.results) in text


def test_other_files_are_refused_with_a_reason(tmp_path: Path) -> None:
    spec = tmp_path / "spec.md"
    spec.write_text("---\nrecord: spec\ntitle: x\n---\n\n## Goal\n\nx\n")
    empty = tmp_path / "empty.md"
    empty.write_text("---\nrecord: release\ntitle: Release 1.0\n---\n\n## Goal\n\nx\n")

    with pytest.raises(ReleaseRecordError, match="record: release"):
        load_release_record(spec)
    with pytest.raises(ReleaseRecordError, match="names no signal"):
        load_release_record(empty)
    with pytest.raises(ReleaseRecordError, match="Could not read"):
        load_release_record(tmp_path / "missing.md")


async def test_the_sandbox_runner_uses_an_empty_folder_and_a_narrow_network() -> None:
    seen: dict[str, object] = {}

    class _Sandbox:
        async def start(self, folder: str, config: SandboxConfig) -> None:
            import os

            seen["empty"] = os.listdir(folder) == []
            seen["config"] = config

        async def exec(self, command: str, *, timeout_seconds: int) -> ExecResult:
            seen["command"] = command
            return ExecResult(0, "done", "")

        async def stop(self) -> None:
            seen["stopped"] = True

    base = SandboxConfig(env_vars={"OPENAI_API_KEY": "k", "LANG": "C"}, network_enabled=True)
    run = sandbox_runner(base, lambda _config: _Sandbox(), hosts=["github.com"])  # type: ignore[arg-type,return-value]

    done = await run("app --version")

    config = seen["config"]
    assert isinstance(config, SandboxConfig)
    assert done.stdout == "done" and seen["empty"] and seen["stopped"]
    assert (config.network_enabled, config.network_mode) == (False, "allowlist")
    assert config.allowed_egress_domains == ["github.com"]
    assert "OPENAI_API_KEY" not in config.env_vars
    registries_only = sandbox_runner(base, lambda _config: _Sandbox())  # type: ignore[arg-type,return-value]
    await registries_only("x")
    assert seen["config"].network_mode == "registries"  # type: ignore[attr-defined]


def test_the_terminal_shows_the_review_and_exits_by_the_proposal(tmp_path: Path) -> None:
    waiting = CliRunner().invoke(cli, ["release-review", str(_record(tmp_path, e3="Misses"))])

    assert waiting.exit_code == 1, waiting.output
    assert "Release 1.4.0 (version 1.4.0). Plan: frozen, unchanged." in waiting.output
    assert "Proposal: adjust. E3 missed." in waiting.output
    assert "Dana decides" in waiting.output

    raw = CliRunner().invoke(
        cli, ["release-review", str(_record(tmp_path)), "--output-format", "json"]
    )
    assert raw.exit_code == 2
    assert json.loads(raw.output)["proposal"]["decision"] == "wait"

    other = tmp_path / "notes.md"
    other.write_text("# Notes\n")
    refused = CliRunner().invoke(cli, ["release-review", str(other)])
    assert refused.exit_code == 1 and "not a Release record" in refused.output
