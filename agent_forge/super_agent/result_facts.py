"""What a reviewer needs to know about a ticket's result, from Agent Forge's own record (#1039).

The issue report and the pull request say the same things: how the change was
checked, whether it changed its own check, how risky it is and what to read
first. Nothing here comes from the agent's own words.
"""

from __future__ import annotations

import subprocess
from dataclasses import dataclass
from typing import TYPE_CHECKING, Literal

from agent_forge.agent.command_names import NAMED_LIKE_COMMAND_KEY, NamedLikeCommand, shown_path
from agent_forge.agent.original_tests import FAILED, OUTDATED, PASSED, OriginalTests
from agent_forge.host_git import safe_git_argv
from agent_forge.orchestration.check_record import CHECK_RECORD_KEY, CheckRecord, shown
from agent_forge.orchestration.lanes import LANE_KEY, LanePolicy, LanePolicyError
from agent_forge.orchestration.super_agent import RiskLevel, TicketState
from agent_forge.orchestration.super_agent_work import (
    CHECK_FAILED_KEY,
    CHECK_TIMED_OUT_REASON,
    ORIGINAL_TESTS_KEY,
)
from agent_forge.visible_text import one_line

if TYPE_CHECKING:
    from collections.abc import Mapping
    from pathlib import Path

    from agent_forge.orchestration.super_agent import Ticket

MAX_READ_FIRST = 5
_NO_CHANGE_REASONS = ("no_change", "already_satisfied")
_RESULT_STATES = (TicketState.READY_FOR_REVIEW, TicketState.CONFLICT, TicketState.INTEGRATED)


@dataclass(frozen=True)
class Risk:
    """How carefully a change should be read, and why."""

    level: Literal["low", "medium", "high"]
    reasons: tuple[str, ...]

    def summary(self) -> str:
        """The level and its reasons, as one line of Markdown."""
        return f"{self.level}, because {'; '.join(self.reasons)}."


def review_policy(root: Path) -> LanePolicy:
    """The folder's own risk rules, or the built-in ones when it has none that work.

    The built-in rules rate a change here even when risk lanes are off.
    """
    try:
        return LanePolicy.load(root) or LanePolicy()
    except (LanePolicyError, OSError, ValueError):
        return LanePolicy()


def holds_result(ticket: Ticket) -> bool:
    """Whether the ticket's record is about the work it holds now, not an earlier run."""
    if ticket.state == TicketState.BLOCKED_ON_HUMAN:
        failed = ticket.metadata.get(CHECK_FAILED_KEY)
        return bool(failed) and failed == ticket.blocked_reason
    return ticket.state in _RESULT_STATES


def changed_nothing(ticket: Ticket) -> bool:
    """Whether the work ended without a change."""
    return ticket.metadata.get("verification_reason") in _NO_CHANGE_REASONS


def check_line(ticket: Ticket) -> str:
    """How the change was checked."""
    reason = ticket.metadata.get("verification_reason")
    if reason == "verified":
        return ticket.verification_summary or "passed."
    if reason == CHECK_TIMED_OUT_REASON:
        return "it did not finish in time, so this change is not checked."
    if reason in ("check_failed", "check_tampered"):
        return ticket.verification_summary or "failed."
    return "none ran on this change."


def own_check_line(ticket: Ticket) -> str:
    """Whether the change touched the tests or files that decide its own check."""
    record = _record(ticket)
    return record.summary() if record is not None else "Not recorded for this change."


def original_tests_line(ticket: Ticket) -> str:
    """What the tests say as they were before the change, or ``""`` when not compared."""
    compared = OriginalTests.from_record(ticket.metadata.get(ORIGINAL_TESTS_KEY) or None)
    return compared.summary() if compared is not None else ""


def not_checked(ticket: Ticket) -> list[str]:
    """What nobody should take as checked, from what Agent Forge ran and did not run."""
    if ticket.metadata.get("verification_reason") != "verified":
        return ["the whole change"]
    missing = []
    record = _record(ticket)
    compared = OriginalTests.from_record(ticket.metadata.get(ORIGINAL_TESTS_KEY) or None)
    if record is None or record.unknown:
        missing.append("whether the change touched its own check")
    elif record.touched and (compared is None or compared.status not in (PASSED, FAILED, OUTDATED)):
        missing.append("whether the edited tests still pass as they were before")
    missing.append("this change together with work merged since it started")
    return missing


def assess_risk(ticket: Ticket, policy: LanePolicy) -> Risk:
    """Rate *ticket*'s change from the files it touches and what its check showed."""
    high = _high_risks(ticket, policy)
    medium = _medium_risks(ticket)
    if high:
        return Risk("high", (*high, *medium))
    if medium:
        return Risk("medium", tuple(medium))
    return Risk("low", ("its check passed, and it touches no test and no sensitive file",))


def _high_risks(ticket: Ticket, policy: LanePolicy) -> list[str]:
    reasons = [
        f'it falls under "{why}"' + (f" ({shown(paths)})" if paths else "")
        for why, paths in _sensitive(ticket, policy).items()
    ]
    record = _record(ticket)
    if ticket.risk_level == RiskLevel.HIGH:
        reasons.append("the request was planned as high risk")
    if record is not None and record.protected and not record.allowed:
        reasons.append("it changes protected files")
    return reasons


def _medium_risks(ticket: Ticket) -> list[str]:
    record = _record(ticket)
    compared = OriginalTests.from_record(ticket.metadata.get(ORIGINAL_TESTS_KEY) or None)
    alike = _named_alike(ticket)
    found = {
        "no check passed on it": ticket.metadata.get("verification_reason") != "verified",
        "the files it touches were not recorded": record is None or record.unknown,
        "it changes files of its own check": record is not None and bool(record.touched),
        "some tests pass only as edited": compared is not None and compared.status == FAILED,
        "it adds files named like its check command": alike is not None and alike.waits_for_person,
    }
    return [why for why, applies in found.items() if applies]


def read_first(
    ticket: Ticket, policy: LanePolicy, lines: Mapping[str, int] | None = None
) -> list[str]:
    """The files to open first, each with why, as Markdown.

    Files of the check come first, then sensitive ones, then those with the most
    changed *lines*.
    """
    why: dict[str, str] = {}
    record = _record(ticket)
    if record is not None:
        why.update(dict.fromkeys(record.protected, "protected file"))
        for path in record.edited:
            why.setdefault(path, "existing test or check script, changed")
    alike = _named_alike(ticket)
    for path in alike.paths if alike is not None else []:
        why.setdefault(path, "new, and named like the check command")
    for reason, paths in _sensitive(ticket, policy).items():
        for path in paths:
            why.setdefault(path, reason)
    for path, count in sorted((lines or {}).items(), key=lambda item: (-item[1], item[0])):
        if count:
            why.setdefault(path, f"{count} changed line{'s' if count != 1 else ''}")
    chosen = list(why.items())[:MAX_READ_FIRST]
    return [f"{shown_path(path)}: {reason}" for path, reason in chosen]


def changed_lines(root: Path, branch: str) -> dict[str, int]:
    """Count the changed lines of each file *branch* changes since it left the current branch.

    A binary file counts 0. Empty when git cannot say.
    """
    done = subprocess.run(  # noqa: S603
        safe_git_argv(
            root,
            *("diff", "--numstat", "--no-renames", "--no-ext-diff", "--no-textconv", "-z"),
            f"HEAD...{branch}",
            "--",
        ),
        cwd=root,
        capture_output=True,
        check=False,
    )
    if done.returncode != 0:
        return {}
    counts: dict[str, int] = {}
    for row in done.stdout.decode(errors="replace").split("\0"):
        added, _, rest = row.partition("\t")
        removed, _, path = rest.partition("\t")
        if path:
            counts[path] = sum(int(number) for number in (added, removed) if number.isdigit())
    return counts


def _record(ticket: Ticket) -> CheckRecord | None:
    return CheckRecord.from_record(ticket.metadata.get(CHECK_RECORD_KEY))


def _named_alike(ticket: Ticket) -> NamedLikeCommand | None:
    return NamedLikeCommand.from_record(ticket.metadata.get(NAMED_LIKE_COMMAND_KEY) or None)


def _sensitive(ticket: Ticket, policy: LanePolicy) -> dict[str, list[str]]:
    """Why a person must land this change: each rule's reason, with the files it matches."""
    record = _record(ticket)
    files = record.files if record is not None else []
    found: dict[str, list[str]] = {}
    for rule in policy.rules:
        if policy.lanes[rule.lane].landing != "person":
            continue
        if hits := rule.matches(files, []):
            known = found.setdefault(one_line(rule.reason or f"lane {rule.lane}"), [])
            known += [path for path in hits if path not in known]
    lane = policy.lane_of(ticket)
    if not found and lane is not None and lane.landing == "person":
        # Its label or planned scope sent it to a lane that a person lands.
        planned = (ticket.metadata.get(LANE_KEY) or {}).get("reasons") or []
        found[one_line(f"lane {lane.name}" + (f" ({'; '.join(planned)})" if planned else ""))] = []
    return found


__all__ = [
    "MAX_READ_FIRST",
    "Risk",
    "assess_risk",
    "changed_lines",
    "changed_nothing",
    "check_line",
    "holds_result",
    "not_checked",
    "original_tests_line",
    "own_check_line",
    "read_first",
    "review_policy",
]
