"""Threads wait while the user's branch is behind, and keep finished work when a rerun ends."""

from __future__ import annotations

import asyncio
from typing import TYPE_CHECKING, Any

import pytest

from agent_forge.agent.chat_super import ChatThreads
from agent_forge.config import ForgeConfig
from agent_forge.orchestration.super_agent_dispatcher import FOLLOW_UPS_KEY
from agent_forge.super_agent.super_threads import ThreadError, ThreadService

from .test_super_threads import _FakeWorkers, _git, _settle, _ticket, repo  # noqa: F401

if TYPE_CHECKING:
    from pathlib import Path


@pytest.fixture
def behind(repo: Path, tmp_path: Path) -> Path:  # noqa: F811
    """The user's folder, two commits behind an origin that was never fetched since."""
    origin = tmp_path / "origin.git"
    other = tmp_path / "other"
    _git(tmp_path, "init", "-q", "--bare", "-b", "main", str(origin))
    _git(repo, "remote", "add", "origin", str(origin))
    _git(repo, "push", "-q", "-u", "origin", "main")
    _git(tmp_path, "clone", "-q", str(origin), str(other))
    _git(other, "config", "user.name", "O")
    _git(other, "config", "user.email", "o@example.com")
    for name in ("new1.py", "new2.py"):
        (other / name).write_text("NEW = 1\n")
        _git(other, "add", ".")
        _git(other, "commit", "-q", "-m", name)
    _git(other, "push", "-q")
    return repo


async def _start(service: ThreadService, root: Path, **options: Any) -> dict[str, Any]:
    options = {"title": "Fix it", "instructions": "Fix the bug.", **options}
    return await service.start_thread(root, **options)


def _steps(service: ThreadService, root: Path, tid: str) -> str:
    return "\n".join(a["text"] for a in service.detail(root, tid)["activity"])


async def test_update_starts_every_thread_that_waited(behind: Path) -> None:
    workers = _FakeWorkers()
    service = ThreadService(dispatch_fn=workers)
    (behind / "notes.txt").write_text("mine\n")
    first = await _start(service, behind)
    second = await _start(service, behind, title="Other")
    assert first["status"] == "needs_you"
    assert first["behind"] == {"branch": "main", "upstream": "origin/main", "count": 2}
    assert "2 commits behind origin/main" in first["detail"]
    assert workers.calls == []

    summary = await service.pull(behind)

    assert "Waiting threads start" in summary
    for item in (first, second):
        assert (await _settle(service, behind, item["id"]))["status"] == "ready"
    assert len(workers.calls) == 2
    ticket = _ticket(behind, first["id"])
    # It starts from the updated files with the user's own edits, and knows they moved.
    start = ticket.metadata["start_snapshot"]
    assert {"new2.py", "notes.txt"} <= set(
        _git(behind, "ls-tree", "--name-only", start).splitlines()
    )
    assert "was updated after these instructions" in ticket.metadata[FOLLOW_UPS_KEY][0]
    assert (behind / "notes.txt").read_text() == "mine\n"


async def test_start_anyway_is_asked_once_for_the_same_commits(behind: Path) -> None:
    workers = _FakeWorkers()
    service = ThreadService(dispatch_fn=workers)
    head = _git(behind, "rev-parse", "HEAD")
    first = await _start(service, behind)
    await service.approve_thread(behind, first["id"])
    assert (await _settle(service, behind, first["id"]))["status"] == "ready"
    again = await _start(service, behind)
    assert again["behind"] is None
    assert "2 commits behind" in again["start_note"]
    await _settle(service, behind, again["id"])
    assert _git(behind, "rev-parse", "HEAD") == head


async def test_a_blocked_update_keeps_the_threads_waiting(behind: Path) -> None:
    service = ThreadService(dispatch_fn=_FakeWorkers())
    (behind / "new1.py").write_text("mine\n")
    item = await _start(service, behind)
    with pytest.raises(ThreadError):
        await service.pull(behind)
    assert service.detail(behind, item["id"])["behind"]
    assert (behind / "new1.py").read_text() == "mine\n"


async def test_a_message_waits_with_the_thread(behind: Path) -> None:
    workers = _FakeWorkers()
    service = ThreadService(dispatch_fn=workers)
    item = await _start(service, behind)
    sent = await service.message_thread(behind, item["id"], "Also add a test.")
    assert (sent["outcome"], workers.calls) == ("held", [])
    await service.pull(behind)
    await _settle(service, behind, item["id"])
    assert _ticket(behind, item["id"]).metadata[FOLLOW_UPS_KEY][0] == "Also add a test."


@pytest.mark.parametrize("case", ["question", "swarm", "diverged", "offline", "off"])
async def test_other_cases_start_at_once(behind: Path, case: str) -> None:
    options: dict[str, Any] = {}
    cfg = ForgeConfig()
    note = "2 commits behind"
    if case == "question":
        options["kind"] = "research"
    elif case == "swarm":
        options["metadata"] = {"swarm_id": "swm-1"}
    elif case == "diverged":
        (behind / "own.py").write_text("OWN = 1\n")
        _git(behind, "add", ".")
        _git(behind, "commit", "-q", "-m", "own")
        note = "and has 1 commit of its own"
    elif case == "offline":
        _git(behind, "remote", "set-url", "origin", "/nowhere/gone.git")
        note = "Could not check origin"
    else:
        cfg.super_agent.check_remote = False
        note = ""
    workers = _FakeWorkers()
    service = ThreadService(dispatch_fn=workers, config_loader=lambda: cfg)
    item = await _start(service, behind, **options)
    assert item["behind"] is None
    assert note in item["start_note"]
    await _settle(service, behind, item["id"])
    assert len(workers.calls) == 1


async def test_a_thread_that_needs_approval_is_asked_about_once(
    behind: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    cfg = ForgeConfig()
    cfg.super_agent.admission_mode = "strict"
    workers = _FakeWorkers()
    service = ThreadService(dispatch_fn=workers, config_loader=lambda: cfg)
    (behind / "notes.txt").write_text("mine\n")
    item = await _start(service, behind)
    assert (item["status"], item["behind"]) == ("needs_you", None)
    assert "2 commits behind" in _steps(service, behind, item["id"])
    assert _ticket(behind, item["id"]).metadata["start_snapshot"]
    await service.approve_thread(behind, item["id"])
    assert (await _settle(service, behind, item["id"]))["status"] == "ready"


async def test_the_terminal_offers_both_answers(behind: Path) -> None:
    chat = ChatThreads(
        str(behind), ForgeConfig(), say=lambda _line: None, dispatch_fn=_FakeWorkers()
    )
    try:
        item = await _start(chat.service, behind)
        shown = await chat.command(item["id"])
        assert f"/threads update, or /threads {item['id']} run" in shown
        assert "The waiting thread starts" in await chat.command("update")
        assert (await _settle(chat.service, behind, item["id"]))["status"] == "ready"
    finally:
        await chat.aclose()


# ── earlier finished work ───────────────────────────────────────────────


async def _finished(service: ThreadService, root: Path) -> dict[str, Any]:
    item = await _start(service, root)
    done = await _settle(service, root, item["id"])
    assert done["status"] == "ready" and done["branch"]
    return done


async def test_stopping_a_rerun_keeps_open_pr(repo: Path) -> None:  # noqa: F811
    opened: list[str] = []

    async def _open(root: Path, *, branch: str, title: str, body: str) -> str:
        opened.append(_git(root, "diff", "--name-only", "main", branch).strip())
        return "https://github.com/acme/app/pull/1"

    workers = _FakeWorkers(change={"fix.py": "FIX = 1\n"})
    service = ThreadService(dispatch_fn=workers, pr_opener=_open)
    (repo / "private.html").write_text("not for the pull request\n")
    done = await _finished(service, repo)
    workers.gate = asyncio.Event()
    await service.message_thread(repo, done["id"], "Run the check again")
    while _ticket(repo, done["id"]).attempts != 2:
        await asyncio.sleep(0.01)

    stopped = await service.cancel_thread(repo, done["id"])

    assert (stopped["status"], stopped["branch"]) == ("ready", done["branch"])
    assert service.detail(repo, done["id"])["follow_ups"] == []
    await service.open_thread_pr(repo, done["id"])
    assert opened == ["fix.py"]


async def test_a_failed_rerun_can_go_back(repo: Path) -> None:  # noqa: F811
    workers = _FakeWorkers(change={"fix.py": "FIX = 1\n"})
    service = ThreadService(dispatch_fn=workers)
    done = await _finished(service, repo)
    workers.outcome = "failed"
    await service.message_thread(repo, done["id"], "Again")
    failed = await _settle(service, repo, done["id"])
    assert (failed["status"], failed["earlier_result"]) == ("failed", True)

    back = await service.use_earlier_result(repo, done["id"])

    assert (back["status"], back["branch"], back["error"]) == ("ready", done["branch"], None)
    assert not back["earlier_result"]
    # Cancelling the finished work itself still ends the thread.
    assert (await service.cancel_thread(repo, done["id"]))["status"] == "cancelled"


async def test_no_way_back_when_the_branch_is_gone(repo: Path) -> None:  # noqa: F811
    workers = _FakeWorkers(change={"fix.py": "FIX = 1\n"})
    service = ThreadService(dispatch_fn=workers)
    done = await _finished(service, repo)
    workers.outcome = "failed"
    await service.message_thread(repo, done["id"], "Again")
    await _settle(service, repo, done["id"])
    _git(repo, "branch", "-D", done["branch"])
    with pytest.raises(ThreadError, match="no earlier finished work"):
        await service.use_earlier_result(repo, done["id"])
