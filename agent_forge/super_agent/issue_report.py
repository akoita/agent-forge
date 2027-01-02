"""Report each issue's result back on the issue, in one comment kept up to date (#843).

For every input the issue intake routed (#840), the report says where the work
stands, each part's check, whether the agent changed that check, its pull
request, its risk and its lane. The comment carries a hidden marker, so a later
report edits the same comment instead of adding one.

Nothing is posted from here on its own. :func:`draft_reports` says what would be
posted, a person decides on each draft, and :func:`post_report` posts one.
"""

from __future__ import annotations

import hashlib
from dataclasses import dataclass
from typing import TYPE_CHECKING, Literal, Protocol

from agent_forge.agent.private_details import without_private_details
from agent_forge.orchestration.issue_intake import ISSUE_METADATA_KEY
from agent_forge.orchestration.lanes import LANE_KEY, LanePolicy
from agent_forge.orchestration.super_agent import _ANSWER_KINDS, TicketState
from agent_forge.super_agent.result_facts import (
    assess_risk,
    changed_nothing,
    holds_result,
    original_tests_line,
    own_check_line,
)
from agent_forge.super_agent.thread_pr import CommentGoneError
from agent_forge.super_agent.thread_pr_text import harmless_markdown

if TYPE_CHECKING:
    from pathlib import Path

    from agent_forge.orchestration.super_agent import ProjectInput, Ticket, TicketLedger

REPORT_KEY = "issue_report"
"""Input metadata: ``comment_id`` and ``digest`` of the last report posted, and
``skipped``, the digest of one the person chose not to post."""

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
_UNSETTLED = ("Planned", "In progress")
_SUMMARY_CHARS = 200


def report_marker(input_id: str) -> str:
    """The hidden marker that identifies the report comment of *input_id*."""
    return f"<!-- agent-forge:issue-report {input_id} -->"


def _cell(text: str) -> str:
    flat = " ".join(str(text).split())
    if len(flat) > _SUMMARY_CHARS:
        flat = flat[: _SUMMARY_CHARS - 1] + "…"
    return _line(flat).replace("|", "\\|") or "-"


def _line(text: str) -> str:
    """*text* on one line, unable to notify people, close issues or hide text on GitHub."""
    return " ".join(harmless_markdown(text).split())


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


def _quality_lines(tickets: list[Ticket], policy: LanePolicy) -> list[str]:
    """Say for each checked change how far its check can be trusted."""
    lines: list[str] = []
    for ticket in tickets:
        if ticket.kind in _ANSWER_KINDS or not holds_result(ticket):
            continue
        lines.append(f"- **{_cell(ticket.title)}**")
        if changed_nothing(ticket):
            lines.append("  - Nothing had to change.")
            continue
        lines.append(f"  - Changed its own check: {own_check_line(ticket)}")
        originals = original_tests_line(ticket)
        if originals:
            lines.append(f"  - Tests as they were before: {_line(originals)}")
        lines.append(f"  - Risk: {_line(assess_risk(ticket, policy).summary())}")
    return lines or ["- No change has been checked yet."]


def render_report(
    project_input: ProjectInput, tickets: list[Ticket], policy: LanePolicy | None = None
) -> str:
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
    parts = [f"**Agent Forge: {status}**", "", *rows, "", "Can you trust the result?", ""]
    parts += _quality_lines(tickets, policy or LanePolicy())
    if lanes:
        parts += ["", "Risk lanes:", "", *lanes]
    parts += ["", report_marker(project_input.input_id)]
    return "\n".join(parts) + "\n"


class CommentStore(Protocol):
    """Where report comments go: GitHub's issue comments, or a fake in tests."""

    async def find(self, number: int, marker: str) -> int | None: ...
    async def create(self, number: int, body: str) -> int: ...
    async def update(self, comment_id: int, body: str) -> None: ...


def issue_inputs(ledger: TicketLedger, repo: str | None = None) -> list[ProjectInput]:
    """Return the inputs the intake routed from issues, of *repo* only when given, oldest first."""
    found = []
    for project_input in ledger.list_inputs():
        link = project_input.metadata.get(ISSUE_METADATA_KEY)
        if (
            isinstance(link, dict)
            and link.get("number")
            and link.get("repo")
            and repo in (None, link["repo"])
        ):
            found.append(project_input)
    return found


@dataclass(frozen=True)
class ReportDraft:
    """One comment as it would be posted, for a person to read first."""

    input_id: str
    repo: str
    number: int
    title: str
    status: str
    body: str
    digest: str
    """Identifies this text: an approval of it covers no other text."""
    comment_id: int | None = None
    """The comment it replaces, when one was posted before."""
    settled: bool = False
    """Whether the work reached a result or waits for a person, and not just started."""
    skipped: bool = False
    """Whether the person already chose not to post this same text."""

    @property
    def url(self) -> str:
        """The issue on GitHub."""
        return f"https://github.com/{self.repo}/issues/{self.number}"


def draft_reports(
    ledger: TicketLedger,
    repo: str | None = None,
    *,
    project_folder: str | Path | None = None,
    policy: LanePolicy | None = None,
) -> tuple[list[ReportDraft], list[int]]:
    """Return the comments that would change, and the issues whose comment is up to date.

    Reads only the ledger: nothing is sent to GitHub.

    Args:
        ledger: The folder's ticket ledger.
        repo: ``owner/name``, to report only that repository's issues.
        project_folder: The user's folder, whose path must not be posted.
        policy: The folder's risk rules; the built-in ones when not given.
    """
    drafts: list[ReportDraft] = []
    unchanged: list[int] = []
    for project_input in issue_inputs(ledger, repo):
        link = project_input.metadata[ISSUE_METADATA_KEY]
        number = int(link["number"])
        tickets = ledger.list_tickets(parent_input_id=project_input.input_id)
        body = render_report(project_input, tickets, policy)
        digest = hashlib.sha256(body.encode("utf-8", errors="replace")).hexdigest()
        last = project_input.metadata.get(REPORT_KEY) or {}
        if last.get("digest") == digest:
            unchanged.append(number)
            continue
        status = overall_status(tickets)
        comment_id = last.get("comment_id")
        drafts.append(
            ReportDraft(
                input_id=project_input.input_id,
                repo=str(link["repo"]),
                number=number,
                title=_one_title(tickets) or f"Issue #{number}",
                status=status,
                body=without_private_details(body, project_folder=project_folder),
                digest=digest,
                comment_id=int(comment_id) if comment_id else None,
                settled=status not in _UNSETTLED,
                skipped=last.get("skipped") == digest,
            )
        )
    return drafts, unchanged


def _one_title(tickets: list[Ticket]) -> str:
    return tickets[0].title if len(tickets) == 1 else ""


async def post_report(
    ledger: TicketLedger, comments: CommentStore, draft: ReportDraft
) -> Literal["created", "updated"]:
    """Post *draft*, which a person approved, and record it on its input.

    The issue's earlier comment is replaced. When its record was lost it is found
    by its marker, and when it was deleted a new one is posted.

    Raises:
        PullRequestError: GitHub could not be reached or refused the comment.
    """
    marker = report_marker(draft.input_id)
    comment_id = draft.comment_id or await comments.find(draft.number, marker)
    done: Literal["created", "updated"] = "updated"
    try:
        if comment_id:
            await comments.update(comment_id, draft.body)
    except CommentGoneError:
        comment_id = None
    if not comment_id:
        comment_id = await comments.create(draft.number, draft.body)
        done = "created"
    ledger.update_input_metadata(
        draft.input_id, {REPORT_KEY: {"comment_id": int(comment_id), "digest": draft.digest}}
    )
    return done


def skip_report(ledger: TicketLedger, draft: ReportDraft) -> None:
    """Note that the person does not want *draft* posted. A later result is offered again."""
    last = ledger.get_input(draft.input_id).metadata.get(REPORT_KEY) or {}
    ledger.update_input_metadata(draft.input_id, {REPORT_KEY: {**last, "skipped": draft.digest}})


__all__ = [
    "REPORT_KEY",
    "CommentStore",
    "ReportDraft",
    "draft_reports",
    "issue_inputs",
    "overall_status",
    "post_report",
    "render_report",
    "report_marker",
    "skip_report",
]
