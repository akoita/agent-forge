"""Each issue's result goes back on the issue, in one comment kept up to date (#843)."""

from __future__ import annotations

import io
import json
from types import SimpleNamespace
from typing import TYPE_CHECKING, Any

import httpx
import pytest
from click.testing import CliRunner

from agent_forge.cli import main as cli_main
from agent_forge.orchestration.check_record import CheckRecord
from agent_forge.orchestration.issue_intake import Issue, IssueSource, sync_issues
from agent_forge.orchestration.super_agent import (
    AdmissionPolicy,
    SuperAgentRouter,
    Ticket,
    TicketLedger,
    TicketState,
)
from agent_forge.orchestration.super_agent_store import load_super_ledger
from agent_forge.orchestration.team_queue import asking
from agent_forge.super_agent.issue_report import (
    REPORT_KEY,
    draft_reports,
    overall_status,
    post_report,
    render_report,
    report_marker,
    skip_report,
)
from agent_forge.super_agent.super_thread_state import ThreadError
from agent_forge.super_agent.super_threads import ThreadService
from agent_forge.super_agent.thread_pr import (
    CommentGoneError,
    GitHubSignInError,
    IssueComments,
    PullRequestError,
)

from .test_super_threads import repo  # noqa: F401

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
        if comment_id not in self.bodies:
            raise CommentGoneError("gone")
        self.bodies[comment_id] = body


class _Tty(io.StringIO):
    def isatty(self) -> bool:
        return True


class Source(IssueSource):
    repo = REPO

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


def _only_ticket(ledger: TicketLedger, index: int = 0) -> Ticket:
    (ticket,) = ledger.list_tickets(parent_input_id=ledger.list_inputs()[index].input_id)
    return ticket


def _ready(ledger: TicketLedger, ticket_id: str, **metadata: Any) -> Ticket:
    for state in (TicketState.DISPATCHED, TicketState.VERIFYING):
        ledger.transition_ticket(ticket_id, state)
    return ledger.transition_ticket(
        ticket_id,
        TicketState.READY_FOR_REVIEW,
        verification_summary="pytest: 12 passed",
        metadata_update={"verification_reason": "verified", **metadata},
    )


async def _post_all(ledger: TicketLedger, comments: FakeComments) -> dict[int, str]:
    drafts, _unchanged = draft_reports(ledger, REPO)
    return {draft.number: await post_report(ledger, comments, draft) for draft in drafts}


class TestReport:
    async def test_one_comment_per_issue_updated_in_place(self, tmp_path: Path) -> None:
        ledger = await _ledger(tmp_path, _issue(3), _issue(4, "Fix the docs"))
        comments = FakeComments()

        assert await _post_all(ledger, comments) == {3: "created", 4: "created"}
        assert draft_reports(ledger, REPO) == ([], [3, 4])
        pr_url = f"https://github.com/{REPO}/pull/77"
        _ready(ledger, _only_ticket(ledger).ticket_id, pr_url=pr_url)
        assert await _post_all(ledger, comments) == {3: "updated"}

        assert len(comments.bodies) == 2
        body = comments.bodies[100]
        assert body.startswith("**Agent Forge: Ready for review**")
        assert "Add a helper \\| fast (issue #3)" in body
        assert "pytest: 12 passed" in body
        assert f"[77]({pr_url})" in body
        assert ledger.list_inputs()[0].metadata[REPORT_KEY]["comment_id"] == 100

    async def test_drafting_posts_nothing(self, tmp_path: Path) -> None:
        ledger = await _ledger(tmp_path, _issue(3))
        (draft,), _unchanged = draft_reports(ledger)
        assert (draft.url, draft.settled) == (f"https://github.com/{REPO}/issues/3", False)
        assert REPORT_KEY not in ledger.list_inputs()[0].metadata

    async def test_a_lost_record_finds_the_comment_by_its_marker(self, tmp_path: Path) -> None:
        ledger = await _ledger(tmp_path, _issue(5))
        comments = FakeComments()
        await _post_all(ledger, comments)
        ledger.update_input_metadata(ledger.list_inputs()[0].input_id, {REPORT_KEY: {}})

        assert await _post_all(ledger, comments) == {5: "updated"}
        assert comments.calls[-2:] == ["find 5", "update 100"]

    async def test_a_deleted_comment_is_posted_again(self, tmp_path: Path) -> None:
        ledger = await _ledger(tmp_path, _issue(5))
        comments = FakeComments()
        await _post_all(ledger, comments)
        comments.bodies.clear()
        ledger.transition_ticket(_only_ticket(ledger).ticket_id, TicketState.DISPATCHED)

        assert await _post_all(ledger, comments) == {5: "created"}

    async def test_other_repositories_are_left_out(self, tmp_path: Path) -> None:
        ledger = await _ledger(tmp_path, _issue(6))
        assert draft_reports(ledger, "other/repo") == ([], [])

    async def test_a_skipped_result_is_offered_again_once_it_changes(self, tmp_path: Path) -> None:
        ledger = await _ledger(tmp_path, _issue(8))
        ticket = _ready(ledger, _only_ticket(ledger).ticket_id)
        (draft,), _unchanged = draft_reports(ledger)
        skip_report(ledger, draft)
        assert draft_reports(ledger)[0][0].skipped
        ledger.transition_ticket(ticket.ticket_id, TicketState.INTEGRATED)
        assert not draft_reports(ledger)[0][0].skipped

    async def test_it_says_whether_the_agent_changed_its_own_check(self, tmp_path: Path) -> None:
        ledger = await _ledger(tmp_path, _issue(7))
        record = CheckRecord(edited=["tests/test_a.py"], files=["tests/test_a.py", "uv.lock"])
        originals = {"files": ["tests/test_a.py"], "status": "failed"}
        ticket = _ready(
            ledger,
            _only_ticket(ledger).ticket_id,
            check_integrity=record.to_metadata(),
            original_tests={**originals, "failing": ["tests/test_a.py"]},
            lane={"name": "always-human", "reasons": ["dependency changes: uv.lock"]},
        )
        body = render_report(ledger.list_inputs()[0], [ticket])

        assert "existing tests or check scripts were changed: `tests/test_a.py`" in body
        assert "FAIL, only the edited versions pass: tests/test_a.py" in body
        assert 'Risk: high, because it falls under "dependency changes" (`uv.lock`)' in body
        assert "lane `always-human` (dependency changes: uv.lock)" in body
        assert body.rstrip().endswith(report_marker(ledger.list_inputs()[0].input_id))

    async def test_work_that_runs_again_does_not_show_its_old_result(self, tmp_path: Path) -> None:
        ledger = await _ledger(tmp_path, _issue(7))
        ticket = ledger.update_ticket_metadata(
            _only_ticket(ledger).ticket_id, {"check_integrity": CheckRecord().to_metadata()}
        )
        body = render_report(ledger.list_inputs()[0], [ticket])
        assert "No change has been checked yet" in body

    async def test_the_text_cannot_act_on_github_or_leak(self, tmp_path: Path) -> None:
        title = "Ask @octo/team <!-- x --> fixes #9 ![p](https://evil.example/p.png)"
        ledger = await _ledger(tmp_path, _issue(7, title))
        ledger.update_ticket_metadata(
            _only_ticket(ledger).ticket_id, {"lane": {"name": "long", "reasons": ["/srv/w/app/a"]}}
        )
        (draft,), _unchanged = draft_reports(ledger, project_folder="/srv/w/app")
        assert "`@octo/team`" in draft.body and "fixes `#9`" in draft.body
        assert draft.body.count("<!--") == 1  # only the report's own marker
        assert "![" not in draft.body and "/srv/w/app" not in draft.body


class TestCommand:
    @pytest.fixture
    def run(self, tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Any:
        folder, ledger_dir = tmp_path / "repo", tmp_path / "l"
        folder.mkdir()
        base = ["super", "%s", "--repo", str(folder), "--ledger-dir", str(ledger_dir)]
        source = Source(_issue(9))
        monkeypatch.setattr(
            "agent_forge.orchestration.issue_intake.github_source_for_folder",
            lambda *_a, **_k: source,
        )
        comments = FakeComments()
        monkeypatch.setattr(
            "agent_forge.super_agent.thread_pr.IssueComments", lambda *_a, **_k: comments
        )
        taken = CliRunner().invoke(cli_main, [part.replace("%s", "intake") for part in base])
        assert taken.exit_code == 0, taken.output

        def _run(*args: str, answer: str | None = None) -> tuple[Any, FakeComments]:
            with monkeypatch.context() as patch:
                if answer is not None:
                    patch.setattr(
                        "agent_forge.cli.super_agent.sys", SimpleNamespace(stdin=_Tty(), exit=exit)
                    )
                argv = [*(part.replace("%s", "report") for part in base), *args]
                return CliRunner().invoke(cli_main, argv, input=answer), comments

        return _run

    def test_nobody_to_ask_posts_nothing(self, run: Any) -> None:
        result, comments = run()
        assert result.exit_code == 1
        assert "wait for your approval" in result.output
        assert "**Agent Forge: In progress**" in result.output
        assert comments.calls == []

    def test_each_comment_is_shown_and_asked_about(self, run: Any) -> None:
        declined, comments = run(answer="n\n")
        assert declined.exit_code == 0, declined.output
        assert f"on https://github.com/{REPO}/issues/9?" in declined.output
        assert comments.calls == []
        approved, comments = run(answer="y\n")
        assert approved.exit_code == 0, approved.output
        assert comments.calls == ["find 9", "create 9"]

    def test_yes_posts_without_asking(self, run: Any) -> None:
        result, comments = run("--yes", "--output-format", "json")
        assert json.loads(result.output)["created"] == [9]
        assert len(comments.bodies) == 1
        again, _comments = run("--yes", "--output-format", "json")
        assert json.loads(again.output)["unchanged"] == [9]


class TestStudio:
    async def test_only_the_text_that_was_read_is_posted(
        self,
        repo: Path,  # noqa: F811
        monkeypatch: pytest.MonkeyPatch,
    ) -> None:
        ledger, _dir = load_super_ledger(repo)
        router = SuperAgentRouter(
            repo_path=repo, ledger=ledger, admission=AdmissionPolicy(mode="auto")
        )
        await sync_issues(router, Source(_issue(12), _issue(13)), label="agent-forge")
        service, comments = ThreadService(), FakeComments()
        monkeypatch.setattr(service, "_issue_comments", lambda _repo: comments)
        assert service.snapshot(repo)["issue_reports"] == []  # nothing to tell yet

        first, second = (_only_ticket(ledger, index).ticket_id for index in (0, 1))
        _ready(ledger, first)
        _ready(ledger, second)
        shown, other = service.snapshot(repo)["issue_reports"]
        assert (shown["number"], shown["status"]) == (12, "Ready for review")
        load_super_ledger(repo)[0].transition_ticket(first, TicketState.INTEGRATED)
        with pytest.raises(ThreadError, match="changed since you read it"):
            await service.answer_issue_report(
                repo, shown["input_id"], digest=shown["digest"], post=True
            )
        assert comments.calls == []

        await service.answer_issue_report(
            repo, other["input_id"], digest=other["digest"], post=False
        )
        (shown,) = service.snapshot(repo)["issue_reports"]
        await service.answer_issue_report(
            repo, shown["input_id"], digest=shown["digest"], post=True
        )
        assert list(comments.bodies.values()) == [shown["body"]]
        assert service.snapshot(repo)["issue_reports"] == []

    async def test_an_invited_person_cannot_post_from_the_owners_account(
        self,
        repo: Path,  # noqa: F811
    ) -> None:
        token = asking.set(SimpleNamespace(name="Ben"))  # type: ignore[arg-type]
        try:
            with pytest.raises(ThreadError, match="Only the owner"):
                await ThreadService().answer_issue_report(repo, "i", digest="d", post=True)
        finally:
            asking.reset(token)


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
                return httpx.Response(
                    200,
                    json=[{"id": 9, "body": "> <!-- m -->"}, {"id": 9, "body": "x\n<!-- m -->\n"}],
                )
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
        token: list[str | None] = ["tok"]
        monkeypatch.setattr("agent_forge.super_agent.thread_pr.github_token", lambda: token[0])
        comments = IssueComments(
            REPO,
            api_url="https://api.example.test",
            transport=httpx.MockTransport(lambda _r: httpx.Response(403, json={})),
        )
        with pytest.raises(PullRequestError, match="403"):
            await comments.create(3, "hello")
        token[0] = None
        with pytest.raises(GitHubSignInError, match="Sign in to GitHub"):
            await comments.create(3, "hello")
