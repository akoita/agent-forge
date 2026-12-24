"""Each issue's result goes back on the issue, in one comment kept up to date (#843)."""

from __future__ import annotations

import json
from typing import TYPE_CHECKING, Any

import httpx
import pytest

from agent_forge.orchestration.issue_intake import Issue, IssueSource, sync_issues
from agent_forge.orchestration.super_agent import (
    AdmissionPolicy,
    SuperAgentRouter,
    TicketLedger,
    TicketState,
)
from agent_forge.super_agent.issue_report import (
    INTEGRITY_KEY,
    REPORT_KEY,
    STRENGTH_KEY,
    overall_status,
    render_report,
    report_issues,
    report_marker,
)
from agent_forge.super_agent.thread_pr import IssueComments, PullRequestError

if TYPE_CHECKING:
    from pathlib import Path

REPO = "acme/app"


class FakeComments:
    def __init__(self) -> None:
        self.bodies: dict[int, str] = {}
        self.issue_of: dict[int, int] = {}
        self.calls: list[str] = []

    async def find(self, number: int, marker: str) -> int | None:
        self.calls.append(f"find {number}")
        for cid, body in self.bodies.items():
            if self.issue_of[cid] == number and marker in body:
                return cid
        return None

    async def create(self, number: int, body: str) -> int:
        self.calls.append(f"create {number}")
        cid = 100 + len(self.bodies)
        self.bodies[cid] = body
        self.issue_of[cid] = number
        return cid

    async def update(self, comment_id: int, body: str) -> None:
        self.calls.append(f"update {comment_id}")
        self.bodies[comment_id] = body


class Source(IssueSource):
    def __init__(self, *issues: Issue) -> None:
        self.issues = list(issues)

    async def list_labelled(self, label: str) -> list[Issue]:
        return self.issues


def _issue(number: int, title: str = "Add a helper | fast") -> Issue:
    return Issue(
        repo=REPO,
        number=number,
        title=title,
        body="",
        labels=("agent-forge",),
        state="open",
        url=f"https://github.com/{REPO}/issues/{number}",
    )


async def _ledger(tmp_path: Path, *issues: Issue) -> TicketLedger:
    router = SuperAgentRouter(
        repo_path=tmp_path, ledger=TicketLedger(), admission=AdmissionPolicy(mode="auto")
    )
    await sync_issues(router, Source(*issues), label="agent-forge")
    return router.ledger


def _advance(ledger: TicketLedger, ticket_id: str, *states: TicketState, **kw: Any) -> None:
    for state in states:
        ledger.transition_ticket(ticket_id, state, **kw)


class TestReport:
    async def test_one_comment_per_issue_updated_in_place(self, tmp_path: Path) -> None:
        ledger = await _ledger(tmp_path, _issue(3), _issue(4, "Fix the docs"))
        comments = FakeComments()

        first = await report_issues(ledger, comments, REPO)
        again = await report_issues(ledger, comments, REPO)
        (ticket,) = ledger.list_tickets(parent_input_id=ledger.list_inputs()[0].input_id)
        _advance(
            ledger,
            ticket.ticket_id,
            TicketState.DISPATCHED,
            TicketState.VERIFYING,
            TicketState.READY_FOR_REVIEW,
            verification_summary="pytest: 12 passed",
        )
        ledger.update_ticket_metadata(
            ticket.ticket_id, {"pr_url": f"https://github.com/{REPO}/pull/77"}
        )
        third = await report_issues(ledger, comments, REPO)

        assert first.created == [3, 4]
        assert again.unchanged == [3, 4]
        assert third.updated == [3]
        assert third.unchanged == [4]
        assert len(comments.bodies) == 2
        body = comments.bodies[100]
        assert body.startswith("**Agent Forge: Ready for review**")
        assert "Add a helper \\| fast (issue #3)" in body
        assert "pytest: 12 passed" in body
        assert f"[77](https://github.com/{REPO}/pull/77)" in body
        assert "not measured" in body
        assert ledger.list_inputs()[0].metadata[REPORT_KEY]["comment_id"] == 100

    async def test_a_lost_record_finds_the_comment_by_its_marker(self, tmp_path: Path) -> None:
        ledger = await _ledger(tmp_path, _issue(5))
        comments = FakeComments()
        await report_issues(ledger, comments, REPO)
        input_id = ledger.list_inputs()[0].input_id
        ledger.update_input_metadata(input_id, {REPORT_KEY: {}})
        (ticket,) = ledger.list_tickets()
        ledger.transition_ticket(ticket.ticket_id, TicketState.DISPATCHED)

        result = await report_issues(ledger, comments, REPO)

        assert result.updated == [5]
        assert comments.calls[-2:] == ["find 5", "update 100"]
        assert len(comments.bodies) == 1

    async def test_other_repositories_are_left_out(self, tmp_path: Path) -> None:
        ledger = await _ledger(tmp_path, _issue(6))
        result = await report_issues(ledger, FakeComments(), "other/repo")
        assert result.to_dict() == {"created": [], "updated": [], "unchanged": []}

    async def test_integrity_strength_and_lane_appear_when_recorded(self, tmp_path: Path) -> None:
        ledger = await _ledger(tmp_path, _issue(7))
        (ticket,) = ledger.list_tickets()
        ticket = ledger.update_ticket_metadata(
            ticket.ticket_id,
            {
                INTEGRITY_KEY: {"verdict": "check_tampered", "files": ["tests/test_a.py"]},
                STRENGTH_KEY: {"summary": "4 of 5 mutants killed"},
                "lane": {"name": "always-human", "reasons": ["dependency changes: uv.lock"]},
            },
        )
        body = render_report(ledger.list_inputs()[0], [ticket])
        assert "integrity check_tampered (tests/test_a.py); strength 4 of 5 mutants killed" in body
        assert "lane `always-human` (dependency changes: uv.lock)" in body
        assert report_marker(ledger.list_inputs()[0].input_id) in body


@pytest.mark.parametrize(
    ("states", "expected"),
    [
        ([], "Planned"),
        ([TicketState.DISPATCHED], "In progress"),
        ([TicketState.READY_FOR_REVIEW, TicketState.INTEGRATED], "Ready for review"),
        ([TicketState.INTEGRATED, TicketState.CANCELLED], "Merged"),
        ([TicketState.CANCELLED], "Cancelled"),
        ([TicketState.BLOCKED_ON_HUMAN, TicketState.DISPATCHED], "Waits for a person"),
        ([TicketState.FAILED, TicketState.INTEGRATED], "Failed"),
    ],
)
def test_overall_status(states: list[TicketState], expected: str) -> None:
    from agent_forge.orchestration.super_agent import Ticket

    tickets = [Ticket(parent_input_id="i", title="t", goal="g", state=s) for s in states]
    assert overall_status(tickets) == expected


class TestIssueComments:
    async def test_find_create_and_update_on_github(self, monkeypatch: pytest.MonkeyPatch) -> None:
        monkeypatch.setattr("agent_forge.super_agent.thread_pr.github_token", lambda: "tok")
        seen: list[tuple[str, str, Any]] = []

        def handler(request: httpx.Request) -> httpx.Response:
            body = json.loads(request.content) if request.content else None
            seen.append((request.method, request.url.path, body))
            if request.method == "GET":
                return httpx.Response(200, json=[{"id": 9, "body": "x <!-- m --> y"}])
            return httpx.Response(201 if request.method == "POST" else 200, json={"id": 11})

        comments = IssueComments(
            REPO, api_url="https://api.example.test", transport=httpx.MockTransport(handler)
        )
        assert await comments.find(3, "<!-- m -->") == 9
        assert await comments.find(3, "<!-- other -->") is None
        assert await comments.create(3, "hello") == 11
        await comments.update(9, "again")

        assert seen[2] == ("POST", f"/repos/{REPO}/issues/3/comments", {"body": "hello"})
        assert seen[3] == ("PATCH", f"/repos/{REPO}/issues/comments/9", {"body": "again"})

    async def test_refusal_is_a_plain_error(self, monkeypatch: pytest.MonkeyPatch) -> None:
        monkeypatch.setattr("agent_forge.super_agent.thread_pr.github_token", lambda: None)
        comments = IssueComments(
            REPO,
            api_url="https://api.example.test",
            transport=httpx.MockTransport(lambda _r: httpx.Response(403, json={})),
        )
        with pytest.raises(PullRequestError, match="403"):
            await comments.create(3, "hello")
