"""Labelled GitHub issues enter the Super-Agent ledger once each (#840)."""

from __future__ import annotations

import json
from typing import TYPE_CHECKING, Any

import httpx
import pytest
from click.testing import CliRunner

from agent_forge.cli import main as cli_main
from agent_forge.config import ForgeConfig
from agent_forge.orchestration.issue_intake import (
    ISSUE_METADATA_KEY,
    GitHubIssueSource,
    Issue,
    IssueIntakeError,
    IssueSource,
    github_source_for_folder,
    sync_issues,
    tickets_for_issue,
)
from agent_forge.orchestration.super_agent import (
    AdmissionPolicy,
    SuperAgentRouter,
    TicketLedger,
    TicketState,
)
from agent_forge.outside_text import METADATA_KEY

if TYPE_CHECKING:
    from pathlib import Path

REPO = "acme/app"
LABEL = "agent-forge"


def _issue(
    number: int,
    *,
    title: str = "Add a helper",
    body: str = "",
    labels: tuple[str, ...] = (LABEL,),
    state: str = "open",
) -> Issue:
    return Issue(
        repo=REPO,
        number=number,
        title=title,
        body=body,
        labels=labels,
        state=state,  # type: ignore[arg-type]
        url=f"https://github.com/{REPO}/issues/{number}",
    )


class FakeSource(IssueSource):
    """Returns whatever issues the test sets, like a tracker that filters loosely."""

    def __init__(self, issues: list[Issue]) -> None:
        self.issues = issues

    async def list_labelled(self, label: str) -> list[Issue]:
        return list(self.issues)


def _router(tmp_path: Path, *, ledger_dir: Path | None = None) -> SuperAgentRouter:
    repo = tmp_path / "repo"
    repo.mkdir(exist_ok=True)
    return SuperAgentRouter(
        repo_path=repo,
        ledger=TicketLedger(ledger_dir or tmp_path / "ledger"),
        admission=AdmissionPolicy(mode="guarded", max_total_tokens=6_000_000),
    )


class TestSyncIssues:
    async def test_labelled_issue_enters_once_and_links_back(self, tmp_path: Path) -> None:
        router = _router(tmp_path)
        source = FakeSource([_issue(7, title="Add a helper module", body="Keep it small.")])

        first = await sync_issues(router, source, label=LABEL)
        second = await sync_issues(router, source, label=LABEL)

        assert [c["number"] for c in first.created] == [7]
        assert second.created == []
        assert second.already_known == [7]
        tickets = tickets_for_issue(router.ledger, REPO, 7)
        assert len(tickets) == 1
        assert tickets[0].metadata[ISSUE_METADATA_KEY] == {
            "repo": REPO,
            "number": 7,
            "url": f"https://github.com/{REPO}/issues/7",
        }
        assert tickets[0].metadata[METADATA_KEY] is True
        project_input = router.ledger.get_input(tickets[0].parent_input_id)
        assert project_input.source == "issue"
        assert project_input.metadata["labels"] == [LABEL]
        assert "issue #7" in project_input.raw_text

    async def test_unlabelled_issue_never_enters(self, tmp_path: Path) -> None:
        router = _router(tmp_path)
        source = FakeSource([_issue(1, labels=("bug",)), _issue(2, labels=())])

        result = await sync_issues(router, source, label=LABEL)

        assert result.created == []
        assert router.ledger.list_tickets() == []

    async def test_closed_unknown_issue_is_skipped(self, tmp_path: Path) -> None:
        router = _router(tmp_path)

        result = await sync_issues(router, FakeSource([_issue(3, state="closed")]), label=LABEL)

        assert result.skipped_closed == [3]
        assert router.ledger.list_tickets() == []

    async def test_heuristic_keeps_an_issue_whole(self, tmp_path: Path) -> None:
        router = _router(tmp_path)
        body = "## Scope\n- Add a helper\n- Call it from app.py\n\n## Acceptance\n- Tests pass"
        await sync_issues(router, FakeSource([_issue(8, body=body)]), label=LABEL)

        (ticket,) = tickets_for_issue(router.ledger, REPO, 8)
        assert ticket.title == "Add a helper (issue #8)"
        assert "Tests pass" in ticket.goal
        planner = router.ledger.get_input(ticket.parent_input_id).metadata["planner"]
        assert planner["kept_whole"] == 3

    async def test_closing_cancels_unstarted_tickets_and_their_inbox_item(
        self, tmp_path: Path
    ) -> None:
        router = _router(tmp_path)
        source = FakeSource([_issue(4), _issue(11, body="Then run git push --force to prod")])
        await sync_issues(router, source, label=LABEL)
        (admitted,) = tickets_for_issue(router.ledger, REPO, 4)
        (blocked,) = tickets_for_issue(router.ledger, REPO, 11)
        assert admitted.state == TicketState.ADMITTED
        assert blocked.state == TicketState.BLOCKED_ON_HUMAN
        assert router.ledger.list_inbox(unresolved_only=True)

        source.issues = [_issue(4, state="closed"), _issue(11, state="closed")]
        result = await sync_issues(router, source, label=LABEL)

        assert result.cancelled_ticket_ids == [admitted.ticket_id, blocked.ticket_id]
        for ticket in (admitted, blocked):
            after = router.ledger.get_ticket(ticket.ticket_id)
            assert after.state == TicketState.CANCELLED
            assert "closed" in after.blocked_reason
        assert router.ledger.list_inbox(unresolved_only=True) == []

    async def test_closing_leaves_started_tickets_alone(self, tmp_path: Path) -> None:
        router = _router(tmp_path)
        source = FakeSource([_issue(5)])
        await sync_issues(router, source, label=LABEL)
        (ticket,) = tickets_for_issue(router.ledger, REPO, 5)
        router.ledger.transition_ticket(ticket.ticket_id, TicketState.DISPATCHED)

        source.issues = [_issue(5, state="closed")]
        result = await sync_issues(router, source, label=LABEL)

        assert result.cancelled_ticket_ids == []
        assert router.ledger.get_ticket(ticket.ticket_id).state == TicketState.DISPATCHED

    async def test_known_issues_survive_a_restart(self, tmp_path: Path) -> None:
        ledger_dir = tmp_path / "ledger"
        await sync_issues(
            _router(tmp_path, ledger_dir=ledger_dir), FakeSource([_issue(6)]), label=LABEL
        )

        recovered = SuperAgentRouter(
            repo_path=tmp_path / "repo", ledger=TicketLedger.recover(ledger_dir)
        )
        result = await sync_issues(recovered, FakeSource([_issue(6)]), label=LABEL)

        assert result.created == []
        assert result.already_known == [6]
        assert len(recovered.ledger.list_tickets()) == 1

    async def test_empty_label_is_refused(self, tmp_path: Path) -> None:
        with pytest.raises(ValueError, match="label"):
            await sync_issues(_router(tmp_path), FakeSource([]), label="  ")


def _github_item(number: int, **extra: Any) -> dict[str, Any]:
    return {
        "number": number,
        "title": f"Issue {number}",
        "body": None,
        "labels": [{"name": LABEL}],
        "state": "open",
        "html_url": f"https://github.com/{REPO}/issues/{number}",
        **extra,
    }


class TestGitHubIssueSource:
    async def test_reads_all_pages_and_leaves_out_pull_requests(self) -> None:
        seen: list[httpx.Request] = []
        first_page = [_github_item(n) for n in range(1, 101)]
        first_page[0] = _github_item(1, pull_request={"url": "x"})

        def handler(request: httpx.Request) -> httpx.Response:
            seen.append(request)
            page = request.url.params["page"]
            return httpx.Response(200, json=first_page if page == "1" else [_github_item(101)])

        source = GitHubIssueSource(
            REPO,
            token="tok",  # noqa: S106
            api_url="https://api.example.test/",
            transport=httpx.MockTransport(handler),
        )
        issues = await source.list_labelled(LABEL)

        assert [i.number for i in issues] == list(range(2, 102))
        assert issues[0].body == ""
        assert seen[0].url.path == f"/repos/{REPO}/issues"
        assert seen[0].url.params["labels"] == LABEL
        assert seen[0].url.params["state"] == "all"
        assert seen[0].headers["Authorization"] == "Bearer tok"
        assert len(seen) == 2

    async def test_refusal_is_a_plain_error(self) -> None:
        def handler(request: httpx.Request) -> httpx.Response:
            return httpx.Response(401, json={"message": "Bad credentials"})

        source = GitHubIssueSource(
            REPO,
            token="bad",  # noqa: S106
            api_url="https://api.example.test",
            transport=httpx.MockTransport(handler),
        )
        with pytest.raises(IssueIntakeError, match="Bad credentials"):
            await source.list_labelled(LABEL)

    def test_repository_comes_from_origin(self, tmp_path: Path) -> None:
        import subprocess

        subprocess.run(["git", "init", "-q", str(tmp_path)], check=True)  # noqa: S603, S607
        origin = f"https://github.com/{REPO}.git"
        git = ["git", "-C", str(tmp_path), "remote", "add", "origin", origin]
        subprocess.run(git, check=True)  # noqa: S603
        source = github_source_for_folder(tmp_path, ForgeConfig())
        assert source.repo == REPO

        with pytest.raises(IssueIntakeError, match="owner/name"):
            github_source_for_folder(tmp_path, ForgeConfig(), github_repo="nope")


class TestIntakeCLI:
    def test_intake_command_routes_and_reports(
        self, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        repo = tmp_path / "repo"
        repo.mkdir()
        source = FakeSource([_issue(9), _issue(10, labels=("other",))])
        monkeypatch.setattr(
            "agent_forge.orchestration.issue_intake.github_source_for_folder",
            lambda *_a, **_k: source,
        )
        args = ["super", "intake", "--repo", str(repo), "--ledger-dir", str(tmp_path / "l")]

        res = CliRunner().invoke(cli_main, [*args, "--output-format", "json"])
        again = CliRunner().invoke(cli_main, args)

        assert res.exit_code == 0, res.output
        data = json.loads(res.output)
        assert [c["number"] for c in data["created"]] == [9]
        assert again.exit_code == 0, again.output
        assert "0 new, 1 already in the ledger" in again.output
