"""The monthly factory report: what verified changes cost, and what they asked of people (#861).

Four questions, answered for one project and one calendar month:

1. **Cost per verified change.** Everything the model calls of the month cost,
   in threads and in chats, divided by the changes that finished verified.
   Failed and unverified work is part of the cost: it was paid for.
2. **Reviewer time.** How long requests waited for a person's answer. Agent
   Forge records when it asked and when the answer came, not how long the
   person looked, so this is waiting time and an upper bound on attention.
3. **Interruptions.** How many times a thread asked a person for something.
4. **Rollbacks.** Merged changes that a later commit on main reverted.

Everything is read from files already on this computer: the thread ledger, the
saved chats, the merged-changes record and the repository. Nothing is sent.
"""

from __future__ import annotations

import re
import statistics
import subprocess
from dataclasses import asdict, dataclass, field
from datetime import UTC, datetime, tzinfo
from pathlib import Path
from typing import TYPE_CHECKING, Any

from agent_forge.host_git import safe_git_argv
from agent_forge.merged_changes import MergedChange, merged_changes
from agent_forge.observability import get_logger

if TYPE_CHECKING:
    from agent_forge.agent.session import SessionStore
    from agent_forge.orchestration.super_agent import InboxItem, Ticket, TicketLedger

_logger = get_logger(__name__)

_MONTH = re.compile(r"^(\d{4})-(0[1-9]|1[0-2])$")
_REVERTS = re.compile(r"This reverts commit ([0-9a-f]{7,40})")
_COMMIT_MARK = "\x01"
_FIELD_MARK = "\x02"
_GIT_TIMEOUT = 60

#: Results of a check that do not prove the change.
_NOT_PROVEN = frozenset({"unverified", "check_timed_out"})


class FactoryMonthError(ValueError):
    """The month is not written as ``YYYY-MM``."""


@dataclass(frozen=True)
class Rollback:
    """A merged change that a later commit on main reverted."""

    #: The session, thread or swarm that made the change.
    id: str
    title: str
    #: The commit that brought the change to main.
    commit: str
    #: The commit that reverted it, and when, in ISO 8601 with a time zone.
    reverted_by: str
    date: str


@dataclass(frozen=True)
class FactoryReport:
    """One project's factory metrics for one calendar month."""

    #: The month, as ``YYYY-MM``, in the time zone of this computer.
    month: str
    #: The main branch, or empty when the project has none.
    branch: str = ""
    #: Changes whose work ended in the month, by how it ended.
    verified: int = 0
    unverified: int = 0
    failed: int = 0
    #: Changes made with Agent Forge that reached main in the month.
    merged: int = 0
    #: Model cost of the month, in US dollars.
    thread_cost_usd: float = 0.0
    chat_cost_usd: float = 0.0
    #: ``None`` when no change finished verified.
    cost_per_verified_change_usd: float | None = None
    #: Tokens of models without a known price: their cost is not in the totals.
    unpriced_tokens: int = 0
    #: Times a thread asked a person, by what it asked for.
    interruptions: int = 0
    interruptions_by_kind: dict[str, int] = field(default_factory=dict)
    #: ``None`` when no change finished verified.
    interruptions_per_verified_change: float | None = None
    #: Requests answered in the month, and how long they waited.
    answered: int = 0
    waiting_minutes: float = 0.0
    median_waiting_minutes: float | None = None
    #: Requests of the month that nobody has answered yet.
    still_waiting: int = 0
    rollbacks: list[Rollback] = field(default_factory=list)
    #: What could not be counted, in sentences a person can read.
    notes: list[str] = field(default_factory=list)

    @property
    def cost_usd(self) -> float:
        """Thread and chat cost together."""
        return round(self.thread_cost_usd + self.chat_cost_usd, 6)

    def to_json(self) -> dict[str, Any]:
        """The form every interface shows."""
        data = asdict(self)
        data["cost_usd"] = self.cost_usd
        return data


@dataclass
class _Change:
    """One thread, or one swarm, as the report counts it."""

    ended: str
    outcome: str  # "verified", "unverified", "failed" or "" while it still runs


def current_month(zone: tzinfo | None = None) -> str:
    """This month as ``YYYY-MM``, in *zone* or the time zone of this computer."""
    return datetime.now(UTC).astimezone(zone).strftime("%Y-%m")


def factory_report(
    folder: str | Path,
    *,
    month: str | None = None,
    session_store: SessionStore | None = None,
    zone: tzinfo | None = None,
) -> FactoryReport:
    """Build the factory report of *folder* for one calendar month.

    Blocking: call it from a worker thread in async code.

    Args:
        folder: The project folder.
        month: The month as ``YYYY-MM``; the current month when omitted.
        session_store: Where the chat sessions are kept; the default store when omitted.
        zone: The time zone that decides where a month starts; this computer's when omitted.

    Raises:
        FactoryMonthError: *month* is not written as ``YYYY-MM``.
    """
    from agent_forge.agent.session import SessionStore
    from agent_forge.orchestration.super_agent_store import load_super_ledger, resolve_ledger_dir

    chosen = month or current_month(zone)
    if not _MONTH.match(chosen):
        raise FactoryMonthError(f"Write the month as YYYY-MM, for example 2026-12. Got: {month}")
    root = Path(folder).resolve()
    store = session_store or SessionStore()

    def inside(moment: str | datetime | None) -> bool:
        return _month_of(moment, zone) == chosen

    notes: list[str] = []
    tickets: list[Ticket] = []
    inbox: list[InboxItem] = []
    changes: list[_Change] = []
    if resolve_ledger_dir(root).is_dir():
        ledger, _path = load_super_ledger(root)
        tickets = ledger.list_tickets()
        inbox = ledger.list_inbox()
        changes = _changes(ledger, tickets)

    ended = [change for change in changes if change.outcome and inside(change.ended)]
    verified = sum(1 for change in ended if change.outcome == "verified")

    thread_cost, unpriced = _thread_cost([t for t in tickets if inside(t.updated_at)])
    chat_cost = _chat_cost(store, root, inside)
    total = thread_cost + chat_cost
    if unpriced:
        notes.append(
            f"{unpriced:,} tokens came from models without a known price. "
            "Their cost is missing from the totals."
        )

    asked = [item for item in inbox if inside(item.created_at)]
    by_kind: dict[str, int] = {}
    for item in asked:
        by_kind[item.kind] = by_kind.get(item.kind, 0) + 1
    waits = [
        minutes
        for item in inbox
        if item.resolved
        and inside(item.resolved_at)
        and (minutes := _minutes_between(item.created_at, item.resolved_at)) is not None
    ]

    merged = merged_changes(root, session_store=store)
    if merged.note:
        notes.append(merged.note)
    rollbacks = [
        item for item in _rollbacks(root, merged.branch, merged.changes) if inside(item.date)
    ]

    return FactoryReport(
        month=chosen,
        branch=merged.branch,
        verified=verified,
        unverified=sum(1 for change in ended if change.outcome == "unverified"),
        failed=sum(1 for change in ended if change.outcome == "failed"),
        merged=sum(1 for change in merged.changes if inside(change.date)),
        thread_cost_usd=round(thread_cost, 6),
        chat_cost_usd=round(chat_cost, 6),
        cost_per_verified_change_usd=round(total / verified, 4) if verified else None,
        unpriced_tokens=unpriced,
        interruptions=len(asked),
        interruptions_by_kind=dict(sorted(by_kind.items())),
        interruptions_per_verified_change=round(len(asked) / verified, 2) if verified else None,
        answered=len(waits),
        waiting_minutes=round(sum(waits), 1),
        median_waiting_minutes=round(statistics.median(waits), 1) if waits else None,
        still_waiting=sum(1 for item in asked if not item.resolved),
        rollbacks=rollbacks,
        notes=notes,
    )


def render_markdown(report: FactoryReport, *, project: str = "") -> str:
    """The report as a Markdown page, to keep or to publish.

    Args:
        report: The report to write out.
        project: The project's name for the title; left out when empty.
    """
    title = f"Factory report, {report.month}" + (f": {project}" if project else "")
    ended = report.verified + report.unverified + report.failed
    lines = [
        f"# {title}",
        "",
        "| Measure | Value |",
        "| --- | --- |",
        f"| Changes that ended | {ended} |",
        f"| Verified | {report.verified} |",
        f"| Not verified | {report.unverified} |",
        f"| Failed or cancelled | {report.failed} |",
        f"| Merged on {report.branch or 'main'} | {report.merged} |",
        f"| Model cost | {_usd(report.cost_usd)} "
        f"(threads {_usd(report.thread_cost_usd)}, chats {_usd(report.chat_cost_usd)}) |",
        f"| Cost per verified change | {_usd(report.cost_per_verified_change_usd)} |",
        f"| Interruptions | {report.interruptions}{_kinds(report.interruptions_by_kind)} |",
        "| Interruptions per verified change | "
        f"{_number(report.interruptions_per_verified_change)} |",
        f"| Requests answered | {report.answered} |",
        f"| Time requests waited for a person | {_duration(report.waiting_minutes)} |",
        f"| Median wait | {_duration(report.median_waiting_minutes)} |",
        f"| Requests still waiting | {report.still_waiting} |",
        f"| Rollbacks | {len(report.rollbacks)} |",
    ]
    if report.rollbacks:
        lines += ["", "## Rollbacks", ""]
        lines += [
            f"- {item.date[:10]}: {' '.join(item.title.split())} "
            f"(`{item.commit[:7]}` reverted by `{item.reverted_by[:7]}`)"
            for item in report.rollbacks
        ]
    if report.notes:
        lines += ["", "## Notes", ""]
        lines += [f"- {note}" for note in report.notes]
    return "\n".join(lines) + "\n"


def _usd(amount: float | None) -> str:
    return "n/a" if amount is None else f"${amount:,.2f}"


def _number(value: float | None) -> str:
    return "n/a" if value is None else f"{value:g}"


def _duration(minutes: float | None) -> str:
    if minutes is None:
        return "n/a"
    if minutes < 60:
        return f"{minutes:g} min"
    return f"{minutes / 60:.1f} h"


def _kinds(by_kind: dict[str, int]) -> str:
    if not by_kind:
        return ""
    return " (" + ", ".join(f"{kind.replace('_', ' ')} {n}" for kind, n in by_kind.items()) + ")"


def _month_of(moment: str | datetime | None, zone: tzinfo | None) -> str:
    """The ``YYYY-MM`` that *moment* falls in, or empty when it is no date."""
    if not moment:
        return ""
    try:
        when = datetime.fromisoformat(moment) if isinstance(moment, str) else moment
    except ValueError:
        return ""
    if when.tzinfo is None:
        when = when.replace(tzinfo=UTC)
    return when.astimezone(zone).strftime("%Y-%m")


def _minutes_between(start: str, end: str) -> float | None:
    try:
        seconds = (datetime.fromisoformat(end) - datetime.fromisoformat(start)).total_seconds()
    except (TypeError, ValueError):
        return None
    return max(seconds, 0.0) / 60


def _outcome(ticket: Ticket) -> str:
    """How a thread's work ended, or empty while it has not."""
    from agent_forge.orchestration.super_agent import TicketState

    if ticket.state in (TicketState.FAILED, TicketState.CANCELLED):
        return "failed"
    if ticket.state not in (TicketState.READY_FOR_REVIEW, TicketState.INTEGRATED):
        return ""
    if ticket.metadata.get("integration_status") == "no_changes":
        return ""
    return "unverified" if ticket.metadata.get("verification_reason") in _NOT_PROVEN else "verified"


def _changes(ledger: TicketLedger, tickets: list[Ticket]) -> list[_Change]:
    """One entry per thread and per swarm whose result is a change, not an answer."""
    from agent_forge.orchestration.super_agent import TicketKind

    answers = {TicketKind.RESEARCH, TicketKind.REVIEW, TicketKind.INVESTIGATE}
    by_id = {ticket.ticket_id: ticket for ticket in tickets if ticket.kind not in answers}
    found: list[_Change] = []
    grouped: set[str] = set()
    for swarm in ledger.list_swarms():
        ids = swarm.member_ticket_ids
        grouped.update(ids)
        members = [by_id[ticket_id] for ticket_id in ids if ticket_id in by_id]
        if not members:
            continue
        outcomes = [_outcome(member) for member in members]
        ended = max(member.updated_at for member in members)
        found.append(_Change(ended, _swarm_outcome(outcomes, split=bool(swarm.branch))))
    found.extend(
        _Change(ticket.updated_at, _outcome(ticket))
        for ticket_id, ticket in by_id.items()
        if ticket_id not in grouped
    )
    return found


def _swarm_outcome(outcomes: list[str], *, split: bool) -> str:
    """A split swarm needs every part; a swarm of attempts needs one that holds."""
    if "" in outcomes:
        return ""
    if split:
        for worst in ("failed", "unverified"):
            if worst in outcomes:
                return worst
        return "verified"
    for best in ("verified", "unverified"):
        if best in outcomes:
            return best
    return "failed"


def _thread_cost(tickets: list[Ticket]) -> tuple[float, int]:
    """Cost of *tickets*, and the tokens whose price is unknown."""
    from agent_forge.orchestration.super_agent_work import (
        USAGE_COMPLETION_TOKENS_KEY,
        USAGE_COST_KEY,
        USAGE_PROMPT_TOKENS_KEY,
    )

    cost = 0.0
    unpriced = 0
    for ticket in tickets:
        meta = ticket.metadata
        spent = float(meta.get(USAGE_COST_KEY) or 0.0)
        tokens = int(meta.get(USAGE_PROMPT_TOKENS_KEY) or 0) + int(
            meta.get(USAGE_COMPLETION_TOKENS_KEY) or 0
        )
        cost += spent
        if tokens and not spent:
            unpriced += tokens
    return cost, unpriced


def _chat_cost(store: SessionStore, root: Path, inside: Any) -> float:
    cost = 0.0
    for summary in store.list_sessions(repo_path=root):
        try:
            session = store.load(summary.id)
        except Exception as exc:  # noqa: BLE001 - one unreadable chat must not hide the report
            _logger.info("factory_report_chat_not_read", session=summary.id, error=str(exc))
            continue
        cost += sum(turn.cost_usd for turn in session.turns if inside(turn.started_at))
    return cost


def _rollbacks(root: Path, branch: str, changes: list[MergedChange]) -> list[Rollback]:
    """Merged changes that a commit on *branch* reverted, newest first."""
    if not branch or not changes:
        return []
    try:
        done = subprocess.run(  # noqa: S603 - fixed git argv, no shell
            safe_git_argv(
                root,
                "log",
                "--first-parent",
                "--grep=This reverts commit",
                f"--format={_COMMIT_MARK}%H{_FIELD_MARK}%ct{_FIELD_MARK}%B",
                branch,
                "--",
            ),
            cwd=root,
            capture_output=True,
            check=False,
            timeout=_GIT_TIMEOUT,
        )
    except (OSError, subprocess.TimeoutExpired):
        return []
    if done.returncode != 0:
        return []
    found: list[Rollback] = []
    seen: set[str] = set()
    for entry in done.stdout.decode("utf-8", "replace").split(_COMMIT_MARK)[1:]:
        commit, stamp, body = entry.split(_FIELD_MARK, 2)
        for reverted in _REVERTS.findall(body):
            for change in changes:
                if change.commit.startswith(reverted) and change.id not in seen:
                    seen.add(change.id)
                    when = datetime.fromtimestamp(int(stamp), UTC).isoformat()
                    found.append(Rollback(change.id, change.title, change.commit, commit, when))
    return found


__all__ = [
    "FactoryMonthError",
    "FactoryReport",
    "Rollback",
    "current_month",
    "factory_report",
    "render_markdown",
]
