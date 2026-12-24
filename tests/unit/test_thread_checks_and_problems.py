"""Threads the user asks to test get a real check, and reported problems show (#733)."""

from __future__ import annotations

import asyncio
from typing import TYPE_CHECKING, Any
from unittest.mock import AsyncMock, MagicMock

from agent_forge.orchestration.super_agent_work import CHECK_COMMAND_KEY
from agent_forge.super_agent.super_threads import REPORTED_PROBLEMS_KEY, ThreadService
from agent_forge.super_agent.supervisor import (
    NullSandbox,
    _thread_line,
    build_supervisor_prompt,
    create_supervisor_registry,
)

from .test_super_threads import _FakeWorkers, _settle, _ticket, repo  # noqa: F401

if TYPE_CHECKING:
    from pathlib import Path

    from agent_forge.orchestration.super_agent import Ticket

_PROBLEM = {"kind": "environment", "detail": "mvn test could not resolve quarkus-bom offline."}


def _started(
    service: MagicMock, args: dict[str, Any], tmp_path: Path, *, folder_check: str = ""
) -> dict[str, Any]:
    service.start_thread = AsyncMock(return_value={"id": "t1", "status": "running", "title": "x"})
    service.settings.return_value = {"effective_verify_command": folder_check}
    tools = create_supervisor_registry(service, tmp_path)
    result = asyncio.run(tools.get("start_thread").execute(args, NullSandbox()))
    assert result.error is None
    kwargs = dict(service.start_thread.await_args.kwargs)
    kwargs["_output"] = result.output
    return kwargs


def test_start_thread_turns_the_users_test_command_into_the_threads_check(
    tmp_path: Path,
) -> None:
    schema = create_supervisor_registry(MagicMock(), tmp_path).get("start_thread").parameters
    assert "check_command" in schema["properties"]

    kwargs = _started(
        MagicMock(),
        {"title": "Search API", "instructions": "Add search.", "check_command": " mvn test "},
        tmp_path,
    )
    assert kwargs["metadata"] == {CHECK_COMMAND_KEY: "mvn test"}
    assert "checked with `mvn test`" in kwargs["instructions"]


def test_the_folders_check_command_wins_over_the_models(tmp_path: Path) -> None:
    # Petstore run 2: the model's "mvn -B test" replaced the folder's "mvn -q test".
    kwargs = _started(
        MagicMock(),
        {"title": "A", "instructions": "Do it.", "check_command": "mvn -B test"},
        tmp_path,
        folder_check="mvn -q test",
    )
    assert kwargs["metadata"] is None
    assert "checked with `mvn -q test`" in kwargs["instructions"]
    assert "the folder setting wins" in kwargs["_output"]


def test_no_check_command_or_a_read_only_kind_leaves_the_folder_setting(tmp_path: Path) -> None:
    plain = _started(MagicMock(), {"title": "A", "instructions": "Do it."}, tmp_path)
    assert plain["metadata"] is None
    review = _started(
        MagicMock(),
        {"title": "B", "instructions": "Read.", "kind": "review", "check_command": "mvn test"},
        tmp_path,
    )
    assert review["metadata"] is None


def test_prompt_passes_named_commands_as_checks(tmp_path: Path) -> None:
    prompt = build_supervisor_prompt(tmp_path)
    assert "pass it as the thread's check_command" in prompt
    assert "A check command set for the folder always wins over check_command" in prompt
    assert "never tell the user a thread will run a command you did not pass" in prompt


class _ReportingService(ThreadService):
    """A service whose workers always reported one problem."""

    def _problems(self, ticket: Ticket) -> list[dict[str, str]]:
        return [dict(_PROBLEM)]


def test_reported_problem_is_kept_on_the_thread_and_shown(repo: Path) -> None:  # noqa: F811
    async def scenario() -> None:
        service = _ReportingService(dispatch_fn=_FakeWorkers())
        item = await service.start_thread(repo, title="Search API", instructions="Add search.")
        done = await _settle(service, repo, item["id"])
        assert done["status"] == "ready"
        assert done["problems"] == [_PROBLEM]
        assert _ticket(repo, item["id"]).metadata[REPORTED_PROBLEMS_KEY] == [_PROBLEM]
        texts = [a["text"] for a in service.detail(repo, item["id"])["activity"]]
        assert f"The worker reported a problem: {_PROBLEM['detail']}" in texts
        assert "worker reported a problem: mvn test" in _thread_line(done)

    asyncio.run(scenario())


def test_thread_without_problems_shows_none(repo: Path) -> None:  # noqa: F811
    async def scenario() -> None:
        service = ThreadService(dispatch_fn=_FakeWorkers())
        item = await service.start_thread(repo, title="Plain", instructions="Do it.")
        done = await _settle(service, repo, item["id"])
        assert done["problems"] == []
        assert REPORTED_PROBLEMS_KEY not in _ticket(repo, item["id"]).metadata

    asyncio.run(scenario())
