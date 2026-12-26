"""After a thread stops for refused actions, new work waits for the user."""

from __future__ import annotations

from typing import TYPE_CHECKING

import pytest

from agent_forge.agent.approvals import LANDING_CATEGORY, ApprovalGate
from agent_forge.super_agent.super_swarms import SwarmService
from agent_forge.super_agent.super_threads import ThreadService
from agent_forge.super_agent.supervisor import create_supervisor_registry

from .test_super_swarms import _config
from .test_super_threads import _FakeWorkers, _init_repo, _settle

if TYPE_CHECKING:
    from pathlib import Path


@pytest.fixture
def repo(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Path:
    monkeypatch.setattr(
        "agent_forge.orchestration.super_agent_store.USER_CONFIG_DIR", tmp_path / "user-cfg"
    )
    monkeypatch.setenv("HOME", str(tmp_path / "home"))
    return _init_repo(tmp_path / "repo")


def _stopping_workers() -> _FakeWorkers:
    workers = _FakeWorkers(outcome="failed")
    workers.fail_with = {"metadata_update": {"stopped_on_refusals": True}}
    return workers


@pytest.mark.asyncio
@pytest.mark.parametrize(
    "name", ["start_thread", "message_thread", "start_swarm", "resolve_thread", "pull_branch"]
)
async def test_new_work_asks_after_a_stop_in_the_same_turn(repo: Path, name: str) -> None:
    service = ThreadService(dispatch_fn=_stopping_workers())
    swarms = SwarmService(service, config_loader=lambda: _config())
    registry = create_supervisor_registry(service, repo, swarms=swarms)
    tool = registry.get(name)
    # A swarm always shows its plan and cost first.
    assert tool.requires_approval is (name == "start_swarm")

    item = await service.start_thread(repo, title="Add ORM", instructions="Add an ORM.")
    await _settle(service, repo, item["id"])

    assert tool.requires_approval
    assert tool.approval_category == LANDING_CATEGORY
    arguments = {"title": "Again", "instructions": "Add an ORM.", "thread_id": item["id"]}
    gate = ApprovalGate(mode="auto")
    request, decision = await gate.evaluate(name, arguments, tool=tool)
    if decision is None:
        assert request is not None
        assert request.category == LANDING_CATEGORY
        decision = await gate.decide(request, tool=tool)

    assert decision.approved is False
    assert "stopped after refused actions" in tool.approval_summary(arguments)


@pytest.mark.asyncio
async def test_a_later_turn_starts_threads_without_asking(repo: Path) -> None:
    service = ThreadService(dispatch_fn=_stopping_workers())
    item = await service.start_thread(repo, title="Add ORM", instructions="Add an ORM.")
    await _settle(service, repo, item["id"])

    registry = create_supervisor_registry(service, repo)

    assert not registry.get("start_thread").requires_approval
