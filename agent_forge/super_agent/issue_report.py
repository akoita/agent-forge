"""Report each issue's result back on the issue, in one comment kept up to date (#843).

For every input the issue intake routed (#840), the report says where the work
stands, each part's check, its pull request and its risk lane. The comment
carries a hidden marker, so a later report edits the same comment instead of
adding one, and nothing is posted while the text is unchanged.

Check integrity and strength (milestone 37) appear when a ticket's metadata
carries them; until then the comment says they were not measured.
"""

from __future__ import annotations

import hashlib
from dataclasses import dataclass, field
from typing import TYPE_CHECKING, Any, Protocol

from agent_forge.orchestration.issue_intake import ISSUE_METADATA_KEY
from agent_forge.orchestration.lanes import LANE_KEY
from agent_forge.orchestration.super_agent import TicketState

if TYPE_CHECKING:
    from agent_forge.orchestration.super_agent import ProjectInput, Ticket, TicketLedger

REPORT_KEY = "issue_report"
"""Input metadata: ``{"comment_id", "digest"}`` of the last report posted."""
INTEGRITY_KEY = "check_integrity"
"""Ticket metadata (milestone 37): ``{"verdict", "files"}`` for the check's integrity."""
STRENGTH_KEY = "check_strength"
"""Ticket metadata (milestone 37): ``{"summary"}`` for how much the check would catch."""

_STATE_WORDS = {
    TicketState.INTAKE: "Planned",
    TicketState.TRIAGED: "Planned",
    TicketState.ADMITTED: "Queued",
    TicketState.BLOCKED_ON_HUMAN: "Waits for a person",
    TicketState.DISPATCHED: "Working",
    TicketState.VERIFYING: "Checking",
    TicketState.READY_FOR_REVIEW: "Ready for review",
    TicketState.CONFLICT: "Conflicts with other work",
    TicketState.INTEGRATED: "Merged",
    TicketState.FAILED: "Failed",
    TicketState.CANCELLED: "Cancelled",
}
_SUMMARY_CHARS = 200


def report_marker(input_id: str) -> str:
    """The hidden marker that identifies the report comment of *input_id*."""
    return f"<!-- agent-forge:issue-report {input_id} -->"


def _cell(text: str) -> str:
    flat = " ".join(str(text).split())
    if len(flat) > _SUMMARY_CHARS:
        flat = flat[: _SUMMARY_CHARS - 1] + "…"
    return flat.replace("|", "\\|") or "-"


def overall_status(tickets: list[Ticket]) -> str:
    """One phrase for where the issue's work stands."""
    states = {t.state for t in tickets}
    if not tickets:
        return "Planned"
    if TicketState.FAILED in states:
        return "Failed"
    if states & {TicketState.BLOCKED_ON_HUMAN, TicketState.CONFLICT}:
        return "Waits for a person"
    if states == {TicketState.CANCELLED}:
        return "Cancelled"
    if states <= {TicketState.INTEGRATED, TicketState.CANCELLED}:
        return "Merged"
    if states <= {TicketState.READY_FOR_REVIEW, TicketState.INTEGRATED, TicketState.CANCELLED}:
        return "Ready for review"
    return "In progress"


def _check_cell(ticket: Ticket) -> str:
    summary = ticket.verification_summary or str(ticket.metadata.get("verification_reason") or "")
    return _cell(summary) if summary else "-"


def _quality_lines(tickets: list[Ticket]) -> list[str]:
    lines: list[str] = []
    for ticket in tickets:
        integrity = ticket.metadata.get(INTEGRITY_KEY)
        strength = ticket.metadata.get(STRENGTH_KEY)
        if not isinstance(integrity, dict) and not isinstance(strength, dict):
            continue
        parts = []
        if isinstance(integrity, dict):
            files = ", ".join(str(f) for f in integrity.get("files") or [])
            verdict = str(integrity.get("verdict") or "unknown")
            parts.append(f"integrity {verdict}" + (f" ({files})" if files else ""))
        if isinstance(strength, dict):
            parts.append(f"strength {strength.get('summary') or 'unknown'}")
        lines.append(f"- {_cell(ticket.title)}: " + "; ".join(parts))
    return lines or ["- Check integrity and strength: not measured for these tickets yet."]


def render_report(project_input: ProjectInput, tickets: list[Ticket]) -> str:
    """Return the comment text for one issue's input."""
    status = overall_status(tickets)
    rows = ["| Part | State | Check | Pull request |", "| --- | --- | --- | --- |"]
    for ticket in tickets:
        pr_url = str(ticket.metadata.get("pr_url") or "")
        pr = f"[{pr_url.rsplit('/', 1)[-1]}]({pr_url})" if pr_url else "-"
        rows.append(
            f"| {_cell(ticket.title)} | {_STATE_WORDS.get(ticket.state, ticket.state.value)} "
            f"| {_check_cell(ticket)} | {pr} |"
        )
    lanes = []
    for ticket in tickets:
        lane = ticket.metadata.get(LANE_KEY) or {}
        if lane.get("name"):
            why = "; ".join(str(r) for r in lane.get("reasons") or [])
            lanes.append(
                f"- {_cell(ticket.title)}: lane `{lane['name']}`"
                + (f" ({_cell(why)})" if why else "")
            )
    parts = [f"**Agent Forge: {status}**", "", *rows, "", "Checks:", *_quality_lines(tickets)]
    if lanes:
        parts += ["", "Risk lanes:", *lanes]
    parts += ["", report_marker(project_input.input_id)]
    return "\n".join(parts) + "\n"


class CommentStore(Protocol):
    """Where report comments go: GitHub's issue comments, or a fake in tests."""

    async def find(self, number: int, marker: str) -> int | None: ...
    async def create(self, number: int, body: str) -> int: ...
    async def update(self, comment_id: int, body: str) -> None: ...


@dataclass
class ReportResult:
    """What one report pass did, by issue number."""

    created: list[int] = field(default_factory=list)
    updated: list[int] = field(default_factory=list)
    unchanged: list[int] = field(default_factory=list)

    def to_dict(self) -> dict[str, Any]:
        """Return a JSON-ready summary."""
        return {"created": self.created, "updated": self.updated, "unchanged": self.unchanged}


def issue_inputs(ledger: TicketLedger, repo: str) -> list[ProjectInput]:
    """Return the inputs the intake routed from *repo*'s issues, oldest first."""
    found = []
    for project_input in ledger.list_inputs():
        link = project_input.metadata.get(ISSUE_METADATA_KEY)
        if isinstance(link, dict) and link.get("repo") == repo and link.get("number"):
            found.append(project_input)
    return found


async def report_issues(ledger: TicketLedger, comments: CommentStore, repo: str) -> ReportResult:
    """Post or update one comment per issue of *repo* whose report text changed.

    Args:
        ledger: The folder's ticket ledger.
        comments: Where comments are read and written.
        repo: ``owner/name``; only that repository's issues are reported.
    """
    result = ReportResult()
    for project_input in issue_inputs(ledger, repo):
        number = int(project_input.metadata[ISSUE_METADATA_KEY]["number"])
        tickets = ledger.list_tickets(parent_input_id=project_input.input_id)
        body = render_report(project_input, tickets)
        digest = hashlib.sha256(body.encode("utf-8")).hexdigest()
        last = project_input.metadata.get(REPORT_KEY) or {}
        if last.get("digest") == digest:
            result.unchanged.append(number)
            continue
        comment_id = last.get("comment_id") or await comments.find(
            number, report_marker(project_input.input_id)
        )
        if comment_id:
            await comments.update(int(comment_id), body)
            result.updated.append(number)
        else:
            comment_id = await comments.create(number, body)
            result.created.append(number)
        ledger.update_input_metadata(
            project_input.input_id,
            {REPORT_KEY: {"comment_id": int(comment_id), "digest": digest}},
        )
    return result


__all__ = [
    "INTEGRITY_KEY",
    "REPORT_KEY",
    "STRENGTH_KEY",
    "CommentStore",
    "ReportResult",
    "issue_inputs",
    "overall_status",
    "render_report",
    "report_issues",
    "report_marker",
]
