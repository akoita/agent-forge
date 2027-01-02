"""Bring labelled GitHub issues into the Super-Agent ticket ledger (#840).

Each sync reads the issues that carry the intake label and:

- routes an open issue the ledger has not seen through
  :meth:`SuperAgentRouter.route_input`, once, keyed by ``issue:<repo>#<number>``;
- cancels the tickets of a closed issue that have not started yet.

The label is the gate: on GitHub only people with triage access can add one,
so issue text from anyone else never becomes a ticket. Interfaces call
:func:`sync_issues`; they never read issues themselves.
"""

from __future__ import annotations

import subprocess
from abc import ABC, abstractmethod
from dataclasses import dataclass, field
from datetime import UTC, datetime
from typing import TYPE_CHECKING, Any, Literal

import httpx

from agent_forge.orchestration.super_agent import (
    InboxItem,
    Ticket,
    TicketLedger,
    TicketState,
)
from agent_forge.outside_text import judging_after

if TYPE_CHECKING:
    from pathlib import Path

    from agent_forge.config import ForgeConfig
    from agent_forge.orchestration.super_agent import SuperAgentRouter

ISSUE_METADATA_KEY = "issue"
"""Input and ticket metadata: the issue a ticket came from (repo, number, url)."""

NOT_STARTED_STATES = frozenset(
    {
        TicketState.INTAKE,
        TicketState.TRIAGED,
        TicketState.ADMITTED,
        TicketState.BLOCKED_ON_HUMAN,
    }
)
"""States in which no worker has touched the ticket yet."""

_TERMINAL_STATES = frozenset({TicketState.INTEGRATED, TicketState.FAILED, TicketState.CANCELLED})
_PAGE_SIZE = 100
_MAX_PAGES = 20
_ISSUE_CLOSED_REASON = "The issue was closed before work started."


@dataclass(frozen=True)
class Issue:
    """One issue as the intake needs it, whatever tracker it came from."""

    repo: str
    number: int
    title: str
    body: str
    labels: tuple[str, ...]
    state: Literal["open", "closed"]
    url: str
    assignees: tuple[str, ...] = ()

    @property
    def key(self) -> str:
        """The ledger idempotency key for this issue."""
        return issue_key(self.repo, self.number)

    def link(self) -> dict[str, Any]:
        """The metadata that links a ticket back to this issue."""
        return {"repo": self.repo, "number": self.number, "url": self.url}


def issue_key(repo: str, number: int) -> str:
    """Return the idempotency key of issue *number* in *repo* (``owner/name``)."""
    return f"issue:{repo}#{number}"


class IssueSource(ABC):
    """Reads the issues that carry a label, open and closed."""

    @abstractmethod
    async def list_labelled(self, label: str) -> list[Issue]:
        """Return every issue with *label*, open or closed. Pull requests are left out."""


class GitHubIssueSource(IssueSource):
    """Reads issues from the GitHub REST API with the host's GitHub token.

    Args:
        repo: ``owner/name``.
        token: A GitHub token, or ``None`` for a public repository.
        api_url: The REST API root, ``https://api.github.com`` on github.com.
        transport: An httpx transport, for tests.
    """

    def __init__(
        self,
        repo: str,
        *,
        token: str | None,
        api_url: str,
        transport: httpx.AsyncBaseTransport | None = None,
    ) -> None:
        self.repo = repo
        self._token = token
        self._api_url = api_url.rstrip("/")
        self._transport = transport

    async def list_labelled(self, label: str) -> list[Issue]:
        """Return every issue with *label*, reading at most 2,000 of them.

        Raises:
            IssueIntakeError: GitHub refused the request or could not be reached.
        """
        headers = {
            "Accept": "application/vnd.github+json",
            "X-GitHub-Api-Version": "2022-11-28",
        }
        if self._token:
            headers["Authorization"] = f"Bearer {self._token}"
        url = f"{self._api_url}/repos/{self.repo}/issues"
        issues: list[Issue] = []
        async with httpx.AsyncClient(
            timeout=httpx.Timeout(30.0), headers=headers, transport=self._transport
        ) as client:
            for page in range(1, _MAX_PAGES + 1):
                params = {
                    "labels": label,
                    "state": "all",
                    "per_page": str(_PAGE_SIZE),
                    "page": str(page),
                }
                try:
                    response = await client.get(url, params=params)
                except httpx.HTTPError as exc:
                    raise IssueIntakeError(f"GitHub could not be reached: {exc}") from exc
                if response.status_code != 200:
                    raise IssueIntakeError(_github_refusal(response))
                items = response.json()
                if not isinstance(items, list):
                    raise IssueIntakeError("GitHub answered with something other than a list.")
                issues.extend(
                    _parse_github_issue(self.repo, item)
                    for item in items
                    if isinstance(item, dict) and "pull_request" not in item
                )
                if len(items) < _PAGE_SIZE:
                    break
        return issues


class IssueIntakeError(RuntimeError):
    """The issues could not be read; the message says why, in plain words."""


def github_source_for_folder(
    folder: Path,
    config: ForgeConfig,
    *,
    github_repo: str | None = None,
) -> GitHubIssueSource:
    """Return a source for *github_repo*, or for the GitHub repo of *folder*'s ``origin``.

    Raises:
        IssueIntakeError: No repository was given and ``origin`` is not on GitHub.
    """
    from agent_forge.host_git import safe_git_argv
    from agent_forge.tools.git_common import github_token, parse_github_repo

    repo = (github_repo or "").strip()
    if not repo:
        proc = subprocess.run(  # noqa: S603
            safe_git_argv(folder, "remote", "get-url", "origin"),
            cwd=folder,
            capture_output=True,
            text=True,
            check=False,
        )
        if proc.returncode != 0:
            raise IssueIntakeError("This folder has no 'origin' remote; pass the repository.")
        try:
            repo = parse_github_repo(proc.stdout)
        except ValueError as exc:
            raise IssueIntakeError(f"{exc} Pass the repository as owner/name.") from exc
    if repo.count("/") != 1 or not all(repo.split("/")):
        raise IssueIntakeError(f"'{repo}' is not an owner/name repository.")
    return GitHubIssueSource(repo, token=github_token(), api_url=config.super_agent.github_api_url)


def _github_refusal(response: httpx.Response) -> str:
    try:
        detail = str(response.json().get("message", ""))
    except ValueError:
        detail = ""
    if response.status_code == 404:
        return "GitHub found no such repository, or the token cannot see it."
    if response.status_code in {401, 403}:
        return f"GitHub refused the token ({response.status_code}). {detail}".strip()
    return f"GitHub answered {response.status_code}. {detail}".strip()


def _parse_github_issue(repo: str, item: dict[str, Any]) -> Issue:
    labels = tuple(
        str(label.get("name", "")) if isinstance(label, dict) else str(label)
        for label in item.get("labels") or []
    )
    return Issue(
        repo=repo,
        number=int(item["number"]),
        title=str(item.get("title") or "").strip(),
        body=str(item.get("body") or "").strip(),
        labels=labels,
        state="closed" if item.get("state") == "closed" else "open",
        url=str(item.get("html_url") or ""),
        assignees=tuple(
            str(a.get("login", "")) for a in item.get("assignees") or [] if isinstance(a, dict)
        ),
    )


@dataclass
class IntakeResult:
    """What one sync did."""

    created: list[dict[str, Any]] = field(default_factory=list)
    """One entry per new issue: number, input_id, ticket_ids, admitted_ids, blocked_ids."""
    cancelled_ticket_ids: list[str] = field(default_factory=list)
    already_known: list[int] = field(default_factory=list)
    skipped_closed: list[int] = field(default_factory=list)
    incidents_without_check: list[int] = field(default_factory=list)
    """Incident issues left for later: no verify command could show a failing test (#863)."""

    def to_dict(self) -> dict[str, Any]:
        """Return a JSON-ready summary."""
        return {
            "created": self.created,
            "cancelled_ticket_ids": self.cancelled_ticket_ids,
            "already_known": self.already_known,
            "skipped_closed": self.skipped_closed,
            "incidents_without_check": self.incidents_without_check,
        }


def issue_request_text(issue: Issue) -> str:
    """Return the request the router plans from: the title, then the body."""
    parts = [f"{issue.title} (issue #{issue.number})"]
    if issue.body:
        parts.append(issue.body)
    return "\n\n".join(parts)


def tickets_for_issue(ledger: TicketLedger, repo: str, number: int) -> list[Ticket]:
    """Return the tickets routed from issue *number*, oldest first."""
    project_input = ledger.find_input(issue_key(repo, number))
    if project_input is None:
        return []
    return ledger.list_tickets(parent_input_id=project_input.input_id)


def cancel_unstarted(ledger: TicketLedger, tickets: list[Ticket], reason: str) -> list[str]:
    """Cancel the *tickets* no worker has started, and close inbox items left empty.

    Returns:
        The ids of the tickets cancelled now.
    """
    cancelled: list[str] = []
    for ticket in tickets:
        current = ledger.get_ticket(ticket.ticket_id)
        if current.state in NOT_STARTED_STATES:
            ledger.transition_ticket(
                current.ticket_id, TicketState.CANCELLED, blocked_reason=reason
            )
            cancelled.append(current.ticket_id)
    if cancelled:
        _close_finished_inbox_items(ledger, set(cancelled), reason)
    return cancelled


def _close_finished_inbox_items(ledger: TicketLedger, cancelled: set[str], reason: str) -> None:
    """Resolve open items whose tickets all ended, so nobody is asked about them."""
    for item in ledger.list_inbox(unresolved_only=True):
        if not cancelled.intersection(item.ticket_ids):
            continue
        if all(ledger.get_ticket(tid).state in _TERMINAL_STATES for tid in item.ticket_ids):
            ledger.add_or_update_inbox_item(_resolved(item, reason))


def _resolved(item: InboxItem, reason: str) -> InboxItem:
    return item.model_copy(
        update={
            "resolved": True,
            "resolution": f"reject: {reason}",
            "resolved_at": datetime.now(UTC).isoformat(),
        }
    )


async def sync_issues(
    router: SuperAgentRouter,
    source: IssueSource,
    *,
    label: str,
    incident_label: str = "",
    verify_command: str = "",
) -> IntakeResult:
    """Bring the issues labelled *label* into the router's ledger, once each.

    Args:
        router: Plans and admits each new issue into its ledger.
        source: Where the issues come from.
        label: Only issues with this label are read; others are never routed.
        incident_label: An issue that also has this label becomes one ticket whose
            new test must fail before its fix (#863). Empty treats every issue alike.
        verify_command: The folder's check, which an incident's check needs.

    Returns:
        What was created, cancelled and left alone.
    """
    from agent_forge.orchestration.incident_intake import is_incident, route_incident

    cleaned = label.strip()
    if not cleaned:
        raise ValueError("The intake label must not be empty.")
    ledger = router.ledger
    result = IntakeResult()
    for issue in sorted(await source.list_labelled(cleaned), key=lambda i: i.number):
        if cleaned not in issue.labels:
            continue
        known = ledger.find_input(issue.key) is not None
        if issue.state == "closed":
            if known:
                tickets = tickets_for_issue(ledger, issue.repo, issue.number)
                result.cancelled_ticket_ids.extend(
                    cancel_unstarted(ledger, tickets, _ISSUE_CLOSED_REASON)
                )
            else:
                result.skipped_closed.append(issue.number)
            continue
        if known:
            result.already_known.append(issue.number)
            continue
        metadata = {
            ISSUE_METADATA_KEY: issue.link(),
            # Risk lanes route on these (#841).
            "labels": list(issue.labels),
            # The per-person queue asks them (#842).
            "owners": list(issue.assignees),
        }
        incident = is_incident(issue, incident_label)
        if incident and not verify_command.strip():
            result.incidents_without_check.append(issue.number)
            continue
        # Anyone who can open an issue wrote it: its tickets start with the mark.
        with judging_after(True):
            if incident:
                route = await route_incident(
                    router,
                    issue,
                    issue_request_text(issue),
                    verify_command=verify_command,
                    metadata=metadata,
                )
            else:
                route = await router.route_input(
                    issue_request_text(issue),
                    source="issue",
                    idempotency_key=issue.key,
                    metadata=metadata,
                    whole=True,
                )
        for ticket in route.tickets:
            ledger.update_ticket_metadata(ticket.ticket_id, {ISSUE_METADATA_KEY: issue.link()})
        result.created.append(
            {
                "number": issue.number,
                "input_id": route.project_input.input_id,
                "ticket_ids": [t.ticket_id for t in route.tickets],
                "admitted_ids": list(route.admitted_ids),
                "blocked_ids": list(route.blocked_ids),
                "incident": incident,
            }
        )
    return result


__all__ = [
    "ISSUE_METADATA_KEY",
    "NOT_STARTED_STATES",
    "GitHubIssueSource",
    "IntakeResult",
    "Issue",
    "IssueIntakeError",
    "IssueSource",
    "cancel_unstarted",
    "github_source_for_folder",
    "issue_key",
    "issue_request_text",
    "sync_issues",
    "tickets_for_issue",
]
