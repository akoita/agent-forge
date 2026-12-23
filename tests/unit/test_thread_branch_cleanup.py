"""Thread branches that hold nothing left to land are deleted (petstore dogfood)."""

from __future__ import annotations

import asyncio
from typing import TYPE_CHECKING

from agent_forge.orchestration.super_agent import TicketState
from agent_forge.orchestration.super_agent_store import load_super_ledger
from agent_forge.super_agent.super_threads import ThreadService
from tests.unit.test_super_threads import _commit_branch, _git, _init_repo, _settle

if TYPE_CHECKING:
    from pathlib import Path

    import pytest

    from agent_forge.super_agent.super_dispatch import DispatchRequest, DispatchResult


class _Workers:
    """Commits each run on a new branch, as real runs do, or fails a run."""

    def __init__(self, change: dict[str, str]) -> None:
        self.change = change
        self.runs = 0
        self.fail_next = False

    async def __call__(self, request: DispatchRequest) -> DispatchResult:
        self.runs += 1
        ledger, _ = load_super_ledger(request.root)
        ticket = next(
            t
            for t in ledger.list_tickets(parent_input_id=request.parent_input_id)
            if t.state == TicketState.ADMITTED
        )
        tid = ticket.ticket_id
        ledger.transition_ticket(tid, TicketState.DISPATCHED)
        if self.fail_next:
            ledger.transition_ticket(tid, TicketState.FAILED, blocked_reason="worker crashed")
            return {"ready_for_review": [], "integrated": [], "blocked": [], "failed": [tid]}
        ledger.transition_ticket(tid, TicketState.VERIFYING)
        change = {name: f"{text}# run {self.runs}\n" for name, text in self.change.items()}
        branch = _commit_branch(request.root, f"agent-forge/super/{tid}-a{self.runs}", change)
        ledger.transition_ticket(tid, TicketState.READY_FOR_REVIEW, branch=branch)
        return {"ready_for_review": [tid], "integrated": [], "blocked": [], "failed": []}


def _branches(repo: Path) -> list[str]:
    return _git(repo, "branch", "--format=%(refname:short)").split()


def _repo(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Path:
    monkeypatch.setattr(
        "agent_forge.orchestration.super_agent_store.USER_CONFIG_DIR", tmp_path / "user-cfg"
    )
    return _init_repo(tmp_path / "repo")


def test_apply_deletes_the_branch_and_keeps_the_diff(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    repo = _repo(tmp_path, monkeypatch)

    async def scenario() -> None:
        service = ThreadService(dispatch_fn=_Workers({"new.py": "X = 1\n"}))
        item = await service.start_thread(repo, title="Add", instructions="Add new.py.")
        await _settle(service, repo, item["id"])
        assert f"agent-forge/super/{item['id']}-a1" in _branches(repo)
        applied = await service.apply_thread(repo, item["id"])
        assert applied["landed"] == "applied"
        assert _branches(repo) == ["main"]
        assert service.list_threads(repo)[0]["has_diff"] is True

    asyncio.run(scenario())


def test_rerun_deletes_the_branch_it_replaces_only_once_it_lands(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    repo = _repo(tmp_path, monkeypatch)

    async def scenario() -> None:
        workers = _Workers({"new.py": "X = 1\n"})
        service = ThreadService(dispatch_fn=workers)
        item = await service.start_thread(repo, title="Add", instructions="Add new.py.")
        tid = item["id"]
        await _settle(service, repo, tid)

        await service.message_thread(repo, tid, "Also add a docstring.")
        done = await _settle(service, repo, tid)
        assert done["status"] == "ready"
        assert _branches(repo) == [f"agent-forge/super/{tid}-a2", "main"]

        # A re-run that fails keeps the earlier work.
        workers.fail_next = True
        await service.message_thread(repo, tid, "And a test.")
        await _settle(service, repo, tid)
        assert f"agent-forge/super/{tid}-a2" in _branches(repo)

    asyncio.run(scenario())


def test_user_branches_are_never_deleted(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    repo = _repo(tmp_path, monkeypatch)

    async def scenario() -> None:
        _git(repo, "branch", "my-feature")
        service = ThreadService(dispatch_fn=_Workers({"new.py": "X = 1\n"}))
        item = await service.start_thread(repo, title="Add", instructions="Add new.py.")
        await _settle(service, repo, item["id"])
        await service._drop_thread_branch(repo, "my-feature")
        await service.apply_thread(repo, item["id"])
        assert _branches(repo) == ["main", "my-feature"]

    asyncio.run(scenario())
