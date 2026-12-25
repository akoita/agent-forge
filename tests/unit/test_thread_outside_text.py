"""The outside-text mark goes from a chat to its threads and back (ADR-079)."""

from __future__ import annotations

import asyncio
from typing import TYPE_CHECKING, Any

import pytest

from agent_forge.agent.session import DevSession, SessionStore
from agent_forge.orchestration.thread_outside_text import (
    report_read_outside,
    thread_read_outside,
    worker_session_id,
)
from agent_forge.outside_text import METADATA_KEY, judging_after, mark_outside_text
from agent_forge.super_agent.super_threads import ThreadError, ThreadService
from agent_forge.super_agent.supervisor import NullSandbox, create_supervisor_registry

from .test_super_swarms import _Members, _members, _services, _until
from .test_super_threads import _FakeWorkers, _init_repo, _settle, _ticket

if TYPE_CHECKING:
    from pathlib import Path


@pytest.fixture
def repo(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Path:
    monkeypatch.setattr(
        "agent_forge.orchestration.super_agent_store.USER_CONFIG_DIR", tmp_path / "user-cfg"
    )
    monkeypatch.setenv("HOME", str(tmp_path / "home"))
    return _init_repo(tmp_path / "repo")


async def _started(service: ThreadService, repo: Path, *, after_reading: bool) -> str:
    with judging_after(after_reading):
        item = await service.start_thread(repo, title="Fix", instructions="Fix it.")
    await _settle(service, repo, item["id"])
    return str(item["id"])


def _marked(repo: Path, ticket_id: str) -> bool:
    return bool(_ticket(repo, ticket_id).metadata.get(METADATA_KEY))


@pytest.mark.asyncio
@pytest.mark.parametrize("after_reading", [True, False])
async def test_a_new_thread_takes_the_mark_of_the_run_that_starts_it(
    repo: Path, after_reading: bool
) -> None:
    service = ThreadService(dispatch_fn=_FakeWorkers())

    ticket_id = await _started(service, repo, after_reading=after_reading)

    assert _marked(repo, ticket_id) is after_reading


@pytest.mark.asyncio
async def test_a_message_from_a_marked_run_marks_the_thread(repo: Path) -> None:
    service = ThreadService(dispatch_fn=_FakeWorkers())
    ticket_id = await _started(service, repo, after_reading=False)

    with judging_after(True):
        await service.message_thread(repo, ticket_id, "Also this.", by_user=False)
    await _settle(service, repo, ticket_id)

    assert _marked(repo, ticket_id)


@pytest.mark.asyncio
async def test_a_message_queued_for_a_running_thread_marks_it(repo: Path) -> None:
    workers = _FakeWorkers(hold=True)
    service = ThreadService(dispatch_fn=workers)
    item = await service.start_thread(repo, title="Fix", instructions="Fix it.")
    await service.wait(repo, ticket_ids=[item["id"]], timeout_seconds=0.2)

    with judging_after(True):
        queued = await service.message_thread(repo, item["id"], "Also this.", by_user=False)
    workers.gate.set()
    await _settle(service, repo, item["id"])
    await _settle(service, repo, item["id"])

    assert queued["outcome"] == "queued"
    assert len(workers.calls) == 2
    assert _marked(repo, item["id"])


@pytest.mark.asyncio
async def test_a_thread_continued_from_a_marked_one_is_marked(repo: Path) -> None:
    service = ThreadService(dispatch_fn=_FakeWorkers(outcome="failed"))
    ticket_id = await _started(service, repo, after_reading=True)

    follow = await service.message_thread(repo, ticket_id, "Try again.")
    await _settle(service, repo, follow["id"])

    assert follow["id"] != ticket_id
    assert _marked(repo, follow["id"])


@pytest.mark.asyncio
async def test_a_workers_own_reading_counts_for_the_thread(repo: Path, tmp_path: Path) -> None:
    service = ThreadService(dispatch_fn=_FakeWorkers())
    ticket_id = await _started(service, repo, after_reading=False)
    ticket = _ticket(repo, ticket_id)
    store = SessionStore(base_dir=tmp_path / "sessions")
    assert not thread_read_outside(ticket, store)

    session = DevSession(repo_path=str(repo), id=worker_session_id(ticket_id, ticket.attempts))
    mark_outside_text(session)
    store.save(session)

    assert thread_read_outside(ticket, store)


@pytest.mark.asyncio
async def test_a_running_thread_with_a_network_counts(repo: Path, tmp_path: Path) -> None:
    workers = _FakeWorkers(hold=True)
    service = ThreadService(dispatch_fn=workers)
    item = await service.start_thread(repo, title="Fix", instructions="Fix it.")
    await service.wait(repo, ticket_ids=[item["id"]], timeout_seconds=0.2)
    ledger = service.ledger(repo)
    store = SessionStore(base_dir=tmp_path / "sessions")
    report = f"`{item['id']}` | running"

    assert report_read_outside(report, ledger, store, network="registries")
    assert not report_read_outside(report, ledger, store, network="off")
    assert not report_read_outside("No threads yet.", ledger, store, network="registries")

    workers.gate.set()
    await _settle(service, repo, item["id"])


@pytest.mark.asyncio
@pytest.mark.parametrize("after_reading", [True, False])
async def test_reading_a_thread_passes_its_mark_to_the_chat(
    repo: Path, after_reading: bool
) -> None:
    service = ThreadService(dispatch_fn=_FakeWorkers())
    ticket_id = await _started(service, repo, after_reading=after_reading)
    registry = create_supervisor_registry(service, repo)
    calls: list[tuple[str, dict[str, Any]]] = [
        ("list_threads", {}),
        ("read_thread", {"thread_id": ticket_id}),
    ]

    for name, arguments in calls:
        result = await registry.get(name).execute(arguments, NullSandbox())

        assert (result.metadata.get(METADATA_KEY) is True) is after_reading, name


@pytest.mark.asyncio
@pytest.mark.parametrize("fresh", [False, True])
@pytest.mark.parametrize("read_by", ["chat", "worker"])
async def test_a_retried_thread_keeps_the_mark(repo: Path, read_by: str, fresh: bool) -> None:
    service = ThreadService(dispatch_fn=_FakeWorkers(outcome="failed"))
    ticket_id = await _started(service, repo, after_reading=read_by == "chat")
    if read_by == "worker":
        attempt = _ticket(repo, ticket_id).attempts
        session = DevSession(repo_path=str(repo), id=worker_session_id(ticket_id, attempt))
        mark_outside_text(session)
        SessionStore().save(session)

    again = await service.retry_thread(repo, ticket_id, fresh=fresh)
    await _settle(service, repo, again["id"])

    assert again["id"] != ticket_id
    assert _marked(repo, again["id"])


@pytest.mark.asyncio
@pytest.mark.parametrize("why", ["allowed_host", "network_turned_off"])
async def test_a_running_thread_that_can_reach_hosts_counts(repo: Path, why: str) -> None:
    workers = _FakeWorkers(hold=True)
    service = ThreadService(dispatch_fn=workers)
    if why == "network_turned_off":
        service.update_settings(repo, verify_command=None, network="registries")
    item = await service.start_thread(repo, title="Fix", instructions="Fix it.")
    await service.wait(repo, ticket_ids=[item["id"]], timeout_seconds=0.2)
    if why == "allowed_host":
        service._rt(item["id"]).allowed_hosts.append("example.org")
    else:
        service.update_settings(repo, verify_command=None, network="off")
    registry = create_supervisor_registry(service, repo)

    result = await registry.get("read_thread").execute({"thread_id": item["id"]}, NullSandbox())

    assert service.network(repo) == "off"
    assert result.metadata.get(METADATA_KEY) is True
    workers.gate.set()
    await _settle(service, repo, item["id"])


@pytest.mark.asyncio
async def test_a_result_that_names_no_thread_still_passes_the_mark(
    repo: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    service = ThreadService(dispatch_fn=_FakeWorkers())
    ticket_id = await _started(service, repo, after_reading=True)
    registry = create_supervisor_registry(service, repo)

    async def _failed_check(*_args: Any, **_kwargs: Any) -> dict[str, Any]:
        return {"detail": "The check failed.", "output": "1 failed"}

    monkeypatch.setattr(service, "apply_threads", _failed_check)
    result = await registry.get("apply_threads").execute({"thread_ids": [ticket_id]}, NullSandbox())

    assert ticket_id not in result.output
    assert result.metadata.get(METADATA_KEY) is True


@pytest.mark.asyncio
async def test_an_error_about_a_marked_thread_passes_the_mark(
    repo: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    service = ThreadService(dispatch_fn=_FakeWorkers())
    ticket_id = await _started(service, repo, after_reading=True)
    registry = create_supervisor_registry(service, repo)

    async def _refused(*_args: Any, **_kwargs: Any) -> dict[str, Any]:
        raise ThreadError("The check failed.")

    monkeypatch.setattr(service, "resolve_thread", _refused)
    result = await registry.get("resolve_thread").execute({"thread_id": ticket_id}, NullSandbox())

    assert result.error == "The check failed."
    assert result.metadata.get(METADATA_KEY) is True


def test_swarm_members_started_from_a_marked_run_are_marked(repo: Path) -> None:
    async def scenario() -> None:
        _threads, swarms = _services(_Members(repo))
        with judging_after(True):
            sid = swarms.create(
                repo, title="T", goal="G", pattern="best_of_n", members=_members("A", "B")
            )["id"]
            await swarms.approve(repo, sid)
        done = await _until(swarms, repo, sid, "selecting")

        assert [_marked(repo, m["thread_id"]) for m in done["members"]] == [True, True]

    asyncio.run(scenario())
