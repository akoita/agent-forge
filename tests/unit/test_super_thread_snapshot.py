"""Threads start from the user's files as they are now, and follow-ups run in place (#633)."""

from __future__ import annotations

import asyncio
from typing import TYPE_CHECKING, Any

import pytest

from agent_forge.orchestration.super_agent import START_SNAPSHOT_KEY, TicketState
from agent_forge.orchestration.super_agent_store import load_super_ledger, load_ticket_diff_files
from agent_forge.super_agent.checkout_snapshot import (
    SnapshotError,
    rebase_onto_head,
    snapshot_checkout,
)
from agent_forge.super_agent.super_threads import ThreadService
from tests.unit.test_super_threads import _git, _init_repo, _settle

if TYPE_CHECKING:
    from pathlib import Path

    from agent_forge.super_agent.super_dispatch import DispatchRequest, DispatchResult


class _SnapshotWorkers:
    """Fake workers that start from the thread's snapshot, as the real worktree does.

    ``edit`` turns the file text the worker sees into the text it writes.
    """

    def __init__(self, path: str, edit: Any) -> None:
        self.path = path
        self.edit = edit
        self.seen: list[str] = []

    async def __call__(self, request: DispatchRequest) -> DispatchResult:
        root = request.root
        ledger, _ = load_super_ledger(root)
        ticket = next(t for t in ledger.list_tickets() if t.state == TicketState.ADMITTED)
        tid = ticket.ticket_id
        attempt = ticket.attempts + 1
        ledger.transition_ticket(tid, TicketState.DISPATCHED, attempts=attempt)
        start = str(ticket.metadata.get(START_SNAPSHOT_KEY) or "") or "HEAD"
        branch = f"agent-forge/super/{tid}-a{attempt}"
        wt = root.parent / f"wt-{tid}-{attempt}"
        _git(root, "worktree", "add", "-q", "-b", branch, str(wt), start)
        text = (wt / self.path).read_text(encoding="utf-8") if (wt / self.path).exists() else ""
        self.seen.append(text)
        (wt / self.path).write_text(self.edit(text), encoding="utf-8")
        _git(wt, "add", ".")
        _git(wt, "commit", "-q", "-m", "worker change")
        _git(root, "worktree", "remove", "--force", str(wt))
        ledger.transition_ticket(tid, TicketState.VERIFYING)
        ledger.transition_ticket(
            tid,
            TicketState.READY_FOR_REVIEW,
            branch=branch,
            verification_summary="No check command",
            metadata_update={"verification_reason": "unverified"},
        )
        return {"ready_for_review": [tid], "integrated": [], "blocked": [], "failed": []}


@pytest.fixture
def repo(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Path:
    monkeypatch.setattr(
        "agent_forge.orchestration.super_agent_store.USER_CONFIG_DIR",
        tmp_path / "user-cfg",
    )
    return _init_repo(tmp_path / "repo")


def _ticket(repo: Path, tid: str) -> Any:
    ledger, _ = load_super_ledger(repo)
    return ledger.get_ticket(tid)


def test_snapshot_of_a_clean_checkout_is_none(repo: Path) -> None:
    assert snapshot_checkout(repo) is None


def test_snapshot_records_edits_without_touching_index_or_stash(repo: Path) -> None:
    (repo / "app.py").write_text("VALUE = 1\nMINE = 1\n", encoding="utf-8")
    (repo / "notes.txt").write_text("todo\n", encoding="utf-8")
    _git(repo, "add", "app.py")
    before = _git(repo, "status", "--porcelain")
    snap = snapshot_checkout(repo)
    assert snap
    assert _git(repo, "show", f"{snap}:app.py") == "VALUE = 1\nMINE = 1\n"
    assert _git(repo, "show", f"{snap}:notes.txt") == "todo\n"
    assert _git(repo, "rev-parse", f"{snap}^").strip() == _git(repo, "rev-parse", "HEAD").strip()
    assert _git(repo, "status", "--porcelain") == before
    assert _git(repo, "stash", "list") == ""


def test_thread_starts_from_uncommitted_files_and_shows_only_its_change(repo: Path) -> None:
    async def scenario() -> None:
        (repo / "app.py").write_text("VALUE = 1\nMINE = 1\n", encoding="utf-8")
        workers = _SnapshotWorkers("app.py", lambda text: text + "THREAD = 1\n")
        service = ThreadService(dispatch_fn=workers)
        item = await service.start_thread(repo, title="Add flag", instructions="Add THREAD.")
        await _settle(service, repo, item["id"])
        assert workers.seen == ["VALUE = 1\nMINE = 1\n"]
        diff = load_ticket_diff_files(repo, _ticket(repo, item["id"]))
        assert diff["files"][0]["oldText"] == "VALUE = 1\nMINE = 1\n"
        assert diff["files"][0]["newText"] == "VALUE = 1\nMINE = 1\nTHREAD = 1\n"
        applied = await service.apply_thread(repo, item["id"])
        assert applied["landed"] == "applied"
        text = (repo / "app.py").read_text(encoding="utf-8")
        assert text == "VALUE = 1\nMINE = 1\nTHREAD = 1\n"
        assert _git(repo, "diff", "--cached", "--name-only") == ""

    asyncio.run(scenario())


def test_message_to_applied_thread_runs_again_in_place_from_current_files(repo: Path) -> None:
    async def scenario() -> None:
        (repo / "app.py").write_text("VALUE = 1\nMINE = 1\n", encoding="utf-8")
        workers = _SnapshotWorkers("app.py", lambda text: text + "THREAD = 1\n")
        service = ThreadService(dispatch_fn=workers)
        item = await service.start_thread(repo, title="Seed photos", instructions="Add photos.")
        await _settle(service, repo, item["id"])
        await service.apply_thread(repo, item["id"])
        workers.edit = lambda text: text + "MORE = 1\n"
        result = await service.message_thread(repo, item["id"], "Also add MORE.")
        assert result["outcome"] == "rerun"
        assert result["id"] == item["id"]
        await _settle(service, repo, item["id"])
        # The second run saw the first run's applied work.
        assert workers.seen[1] == "VALUE = 1\nMINE = 1\nTHREAD = 1\n"
        assert len(service.list_threads(repo)) == 1
        await service.apply_thread(repo, item["id"])
        text = (repo / "app.py").read_text(encoding="utf-8")
        assert text == "VALUE = 1\nMINE = 1\nTHREAD = 1\nMORE = 1\n"

    asyncio.run(scenario())


def test_pull_request_carries_only_the_thread_change(repo: Path) -> None:
    opened: list[str] = []

    async def opener(_root: Path, *, branch: str, title: str, body: str) -> str:
        opened.append(branch)
        return "https://github.com/o/r/pull/9"

    async def scenario() -> None:
        (repo / "notes.txt").write_text("mine\n", encoding="utf-8")
        workers = _SnapshotWorkers("app.py", lambda _text: "VALUE = 2\n")
        service = ThreadService(dispatch_fn=workers, pr_opener=opener)
        item = await service.start_thread(repo, title="Bump", instructions="Set 2.")
        await _settle(service, repo, item["id"])
        assert _ticket(repo, item["id"]).metadata[START_SNAPSHOT_KEY]
        result = await service.open_thread_pr(repo, item["id"])
        assert result["pr_url"].endswith("/9")
        branch = opened[0]
        head = _git(repo, "rev-parse", "HEAD").strip()
        assert _git(repo, "rev-parse", f"{branch}^").strip() == head
        assert _git(repo, "ls-tree", "--name-only", branch).split() == ["app.py"]
        assert _git(repo, "show", f"{branch}:app.py") == "VALUE = 2\n"
        assert not _ticket(repo, item["id"]).metadata[START_SNAPSHOT_KEY]

    asyncio.run(scenario())


def test_rebase_refuses_a_change_that_needs_uncommitted_edits(repo: Path) -> None:
    (repo / "app.py").write_text("VALUE = 1\nMINE = 1\n", encoding="utf-8")
    snap = snapshot_checkout(repo)
    assert snap
    _git(repo, "branch", "work", snap)
    wt = repo.parent / "wt-work"
    _git(repo, "worktree", "add", "-q", str(wt), "work")
    (wt / "app.py").write_text("VALUE = 1\nMINE = 2\n", encoding="utf-8")
    _git(wt, "commit", "-qam", "change")
    _git(repo, "worktree", "remove", "--force", str(wt))
    before = _git(repo, "rev-parse", "work").strip()
    with pytest.raises(SnapshotError):
        rebase_onto_head(repo, snap, "work")
    assert _git(repo, "rev-parse", "work").strip() == before


def test_merge_or_pr_policy_keeps_threads_on_the_last_commit(repo: Path) -> None:
    async def scenario() -> None:
        (repo / "app.py").write_text("VALUE = 1\nMINE = 1\n", encoding="utf-8")
        workers = _SnapshotWorkers("other.py", lambda _text: "X = 1\n")
        service = ThreadService(dispatch_fn=workers)
        service.set_on_ready(repo, "pull_request")
        item = await service.start_thread(repo, title="Other", instructions="Add other.py.")
        assert not _ticket(repo, item["id"]).metadata.get(START_SNAPSHOT_KEY)
        await _settle(service, repo, item["id"])

    asyncio.run(scenario())


def test_follow_up_titles_do_not_pile_up(repo: Path) -> None:
    from tests.unit.test_super_threads import _FakeWorkers

    async def scenario() -> None:
        service = ThreadService(dispatch_fn=_FakeWorkers(outcome="failed"))
        item = await service.start_thread(repo, title="Fix (follow-up)", instructions="Fix it.")
        await _settle(service, repo, item["id"])
        result = await service.message_thread(repo, item["id"], "Again.")
        assert result["title"] == "Fix (follow-up)"

    asyncio.run(scenario())
