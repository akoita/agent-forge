"""The monthly factory report is computed from what is stored on this computer (#861)."""

from __future__ import annotations

import json
import os
import subprocess
from datetime import UTC, datetime
from typing import TYPE_CHECKING

import pytest
from click.testing import CliRunner
from fastapi.testclient import TestClient

from agent_forge.acp.server import ACPServer
from agent_forge.acp.ws_transport import create_acp_ws_app
from agent_forge.agent.session import DevSession, SessionStore, SessionTurn
from agent_forge.cli import main as cli
from agent_forge.config import ForgeConfig
from agent_forge.factory_metrics import (
    FactoryMonthError,
    factory_report,
    render_markdown,
)
from agent_forge.orchestration.super_agent import InboxItem, Ticket, TicketKind, TicketState
from agent_forge.orchestration.super_agent_store import load_super_ledger
from agent_forge.orchestration.super_agent_work import (
    USAGE_COMPLETION_TOKENS_KEY,
    USAGE_COST_KEY,
    USAGE_PROMPT_TOKENS_KEY,
)
from agent_forge.orchestration.super_swarm import Swarm, SwarmMember

if TYPE_CHECKING:
    from pathlib import Path

DEC = "2026-12-10T10:00:00+00:00"
NOV = "2026-11-10T10:00:00+00:00"
BODY = "".join(f"value_{n} = {n}\n" for n in range(10))


def _git(cwd: Path, *args: str, date: str = "") -> str:
    env = {
        **os.environ,
        "GIT_AUTHOR_NAME": "t",
        "GIT_AUTHOR_EMAIL": "t@example.invalid",
        "GIT_COMMITTER_NAME": "t",
        "GIT_COMMITTER_EMAIL": "t@example.invalid",
    }
    if date:
        env["GIT_AUTHOR_DATE"] = env["GIT_COMMITTER_DATE"] = date
    return subprocess.run(  # noqa: S603
        ["git", *args],  # noqa: S607
        cwd=cwd,
        env=env,
        check=True,
        capture_output=True,
        text=True,
    ).stdout.strip()


@pytest.fixture
def repo(tmp_path: Path) -> Path:
    root = tmp_path / "project"
    root.mkdir()
    _git(root, "init", "-q", "-b", "main")
    (root / "README.md").write_text("hello\n")
    _git(root, "add", "-A")
    _git(root, "commit", "-qm", "start", date=NOV)
    return root


def _thread(
    repo: Path,
    *,
    state: TicketState = TicketState.READY_FOR_REVIEW,
    when: str = DEC,
    cost: float = 0.0,
    tokens: int = 0,
    kind: TicketKind = TicketKind.IMPLEMENT,
    **metadata: str,
) -> Ticket:
    ledger, _ = load_super_ledger(repo)
    ticket = Ticket(
        parent_input_id="i",
        title="Fix it",
        goal="g",
        kind=kind,
        state=state,
        created_at=when,
        updated_at=when,
        metadata={
            USAGE_COST_KEY: cost,
            USAGE_PROMPT_TOKENS_KEY: tokens,
            USAGE_COMPLETION_TOKENS_KEY: 0,
            **metadata,
        },
    )
    return ledger.add_ticket(ticket)


def _ask(repo: Path, kind: str, asked: str, answered: str = "") -> None:
    ledger, _ = load_super_ledger(repo)
    ledger.add_or_update_inbox_item(
        InboxItem(
            kind=kind,  # type: ignore[arg-type]
            summary="s",
            created_at=asked,
            resolved=bool(answered),
            resolved_at=answered,
        )
    )


def test_cost_is_divided_by_the_changes_that_finished_verified(repo: Path) -> None:
    _thread(repo, cost=1.5)
    _thread(repo, state=TicketState.INTEGRATED, cost=0.5)
    _thread(repo, cost=0.4, verification_reason="unverified")
    _thread(repo, state=TicketState.FAILED, cost=0.6)
    _thread(repo, state=TicketState.DISPATCHED, cost=1.0)
    _thread(repo, cost=9.0, when=NOV)

    report = factory_report(repo, month="2026-12", zone=UTC)

    assert (report.verified, report.unverified, report.failed) == (2, 1, 1)
    assert report.thread_cost_usd == 4.0
    assert report.cost_per_verified_change_usd == 2.0
    assert factory_report(repo, month="2026-11", zone=UTC).cost_per_verified_change_usd == 9.0


def test_answers_and_empty_results_are_not_changes(repo: Path) -> None:
    _thread(repo, kind=TicketKind.RESEARCH, cost=0.2)
    _thread(repo, integration_status="no_changes", cost=0.3)

    report = factory_report(repo, month="2026-12", zone=UTC)

    assert (report.verified, report.unverified, report.failed) == (0, 0, 0)
    assert report.thread_cost_usd == 0.5
    assert report.cost_per_verified_change_usd is None
    assert report.interruptions_per_verified_change is None


def test_a_swarm_is_one_change(repo: Path) -> None:
    ledger, _ = load_super_ledger(repo)
    parts = [_thread(repo, cost=1.0), _thread(repo, cost=1.0, verification_reason="unverified")]
    tries = [_thread(repo, cost=1.0), _thread(repo, state=TicketState.FAILED, cost=1.0)]

    def swarm(tickets: list[Ticket], branch: str) -> Swarm:
        members = [
            SwarmMember(title=f"m{n}", instructions="do", ticket_id=ticket.ticket_id)
            for n, ticket in enumerate(tickets)
        ]
        return Swarm(title="t", goal="g", pattern="p", members=members, branch=branch)

    ledger.add_swarm(swarm(parts, "agent-forge/swarm"))
    ledger.add_swarm(swarm(tries, ""))

    report = factory_report(repo, month="2026-12", zone=UTC)

    # Every part of a split must hold; one attempt that holds is enough.
    assert (report.verified, report.unverified, report.failed) == (1, 1, 0)
    assert report.cost_per_verified_change_usd == 4.0


def test_tokens_without_a_price_are_named_not_counted_as_free(repo: Path) -> None:
    _thread(repo, tokens=1200)

    report = factory_report(repo, month="2026-12", zone=UTC)

    assert report.unpriced_tokens == 1200
    assert "1,200 tokens" in report.notes[0]


def test_chat_turns_of_the_month_add_their_cost(repo: Path) -> None:
    store = SessionStore()
    chat = DevSession(repo_path=str(repo), title="Chat")
    for index, (when, cost) in enumerate(((NOV, 0.25), (DEC, 0.75), (DEC, 0.5))):
        chat.turns.append(
            SessionTurn(
                turn_index=index,
                prompt="go",
                started_at=datetime.fromisoformat(when),
                cost_usd=cost,
            )
        )
    store.save(chat)
    _thread(repo, cost=0.75)

    report = factory_report(repo, month="2026-12", zone=UTC)

    assert report.chat_cost_usd == 1.25
    assert report.cost_usd == 2.0
    assert report.cost_per_verified_change_usd == 2.0


def test_interruptions_and_waiting_time_come_from_the_inbox(repo: Path) -> None:
    _thread(repo)
    _ask(repo, "approval", "2026-12-01T10:00:00+00:00", "2026-12-01T10:10:00+00:00")
    _ask(repo, "approval", "2026-12-02T10:00:00+00:00", "2026-12-02T12:00:00+00:00")
    _ask(repo, "clarification", "2026-12-03T10:00:00+00:00")
    _ask(repo, "review_bundle", "2026-11-30T23:00:00+00:00", "2026-12-01T00:30:00+00:00")
    _ask(repo, "approval", "2026-11-05T10:00:00+00:00", "2026-11-05T10:01:00+00:00")

    report = factory_report(repo, month="2026-12", zone=UTC)

    assert report.interruptions == 3
    assert report.interruptions_by_kind == {"approval": 2, "clarification": 1}
    assert report.interruptions_per_verified_change == 3.0
    assert report.answered == 3
    assert report.waiting_minutes == 220.0
    assert report.median_waiting_minutes == 90.0
    assert report.still_waiting == 1


def _merged_thread(repo: Path, name: str) -> tuple[Ticket, str]:
    ticket = _thread(repo)
    (repo / name).write_text(BODY)
    _git(repo, "add", "-A")
    _git(repo, "commit", "-qm", f"add {name}", date=DEC)
    commit = _git(repo, "rev-parse", "HEAD")
    load_super_ledger(repo)[0].update_ticket_metadata(
        ticket.ticket_id, {"integration_status": "merged", "merged_revision": commit}
    )
    return ticket, commit


def test_a_reverted_merged_change_is_a_rollback(repo: Path) -> None:
    ticket, commit = _merged_thread(repo, "a.py")
    _merged_thread(repo, "b.py")
    _git(repo, "revert", "--no-edit", commit, date="2026-12-20T10:00:00+00:00")
    reverted_by = _git(repo, "rev-parse", "HEAD")

    report = factory_report(repo, month="2026-12", zone=UTC)

    assert report.merged == 2
    assert [(r.id, r.commit, r.reverted_by) for r in report.rollbacks] == [
        (ticket.ticket_id, commit, reverted_by)
    ]
    assert report.rollbacks[0].date.startswith("2026-12-20")
    assert factory_report(repo, month="2026-11", zone=UTC).rollbacks == []


def test_a_revert_of_someone_elses_commit_is_not_a_rollback(repo: Path) -> None:
    _merged_thread(repo, "a.py")
    (repo / "mine.py").write_text("x = 1\n")
    _git(repo, "add", "-A")
    _git(repo, "commit", "-qm", "by hand", date=DEC)
    _git(repo, "revert", "--no-edit", "HEAD", date=DEC)

    assert factory_report(repo, month="2026-12", zone=UTC).rollbacks == []


def test_a_project_without_threads_gets_an_empty_report(repo: Path, tmp_path: Path) -> None:
    report = factory_report(repo, month="2026-12", zone=UTC)
    assert report.to_json()["cost_usd"] == 0.0
    assert report.branch == "main"

    plain = tmp_path / "plain"
    plain.mkdir()
    assert factory_report(plain, month="2026-12", zone=UTC).branch == ""


def test_the_month_must_be_written_as_year_and_month(repo: Path) -> None:
    with pytest.raises(FactoryMonthError, match="YYYY-MM"):
        factory_report(repo, month="December")


def test_the_markdown_page_shows_every_measure(repo: Path) -> None:
    _, commit = _merged_thread(repo, "a.py")
    _git(repo, "revert", "--no-edit", commit, date=DEC)
    _ask(repo, "approval", "2026-12-01T10:00:00+00:00", "2026-12-01T10:30:00+00:00")

    page = render_markdown(factory_report(repo, month="2026-12", zone=UTC), project="demo")

    assert page.startswith("# Factory report, 2026-12: demo\n")
    assert "| Verified | 1 |" in page
    assert "| Cost per verified change | $0.00 |" in page
    assert "| Interruptions | 1 (approval 1) |" in page
    assert "| Time requests waited for a person | 30 min |" in page
    assert "## Rollbacks" in page
    assert f"`{commit[:7]}` reverted by" in page


def test_the_terminal_prints_text_json_and_markdown(repo: Path) -> None:
    _thread(repo, cost=1.25)
    base = ["factory-report", "--repo", str(repo), "--month", "2026-12"]

    text = CliRunner().invoke(cli, base)
    assert text.exit_code == 0, text.output
    assert "Factory report for 2026-12" in text.output
    assert "Cost per verified change:" in text.output
    assert "$1.25" in text.output

    raw = CliRunner().invoke(cli, [*base, "--output-format", "json"])
    assert json.loads(raw.output)["verified"] == 1

    page = CliRunner().invoke(cli, [*base, "--output-format", "markdown"])
    assert page.output.startswith("# Factory report, 2026-12: project\n")

    wrong = CliRunner().invoke(cli, ["factory-report", "--repo", str(repo), "--month", "12/2026"])
    assert wrong.exit_code == 2
    assert "YYYY-MM" in wrong.output


def test_studio_reads_the_same_report_after_sign_in(repo: Path) -> None:
    _thread(repo, cost=1.25)
    app = create_acp_ws_app(
        workspace_root=repo,
        server_factory=lambda: ACPServer(config=ForgeConfig()),
        bearer_token="t" * 32,
        sandbox_idle_timeout_seconds=None,
        config_loader=ForgeConfig,
    )
    with TestClient(app) as client:
        assert client.get("/workspace/factory-report").status_code == 401
        client.post("/auth/session", headers={"Authorization": "Bearer " + "t" * 32})
        answer = client.get("/workspace/factory-report", params={"month": "2026-12"})
        assert client.get("/workspace/factory-report", params={"month": "x"}).status_code == 400
    assert answer.json()["verified"] == 1
    assert answer.json()["cost_per_verified_change_usd"] == 1.25
