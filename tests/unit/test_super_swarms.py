"""Tests for Super-Agent swarms: the ledger record, the group runtime, caps, and cleanup."""

from __future__ import annotations

import asyncio
import os
import subprocess
import time
from typing import TYPE_CHECKING, Any

import pytest
from waiting import polling

from agent_forge.agent.approvals import ApprovalGate
from agent_forge.config import ForgeConfig, SuperAgentSettings
from agent_forge.orchestration.events import Event, EventBus, EventType
from agent_forge.orchestration.super_agent import TicketLedger, TicketState
from agent_forge.orchestration.super_agent_store import load_super_ledger
from agent_forge.orchestration.super_swarm import (
    InvalidSwarmTransitionError,
    Swarm,
    SwarmMember,
    SwarmState,
)
from agent_forge.orchestration.worktree import WorktreeManager
from agent_forge.super_agent.super_swarms import SwarmError, SwarmService
from agent_forge.super_agent.super_threads import ThreadError, ThreadService
from agent_forge.super_agent.supervisor import (
    NullSandbox,
    build_supervisor_prompt,
    create_supervisor_registry,
)

if TYPE_CHECKING:
    from pathlib import Path

    from agent_forge.super_agent.super_dispatch import DispatchRequest, DispatchResult

_PREFIX = "agent-forge/super"


def _git(path: Path, *args: str) -> subprocess.CompletedProcess[bytes]:
    env = {
        "PATH": os.environ.get("PATH", os.defpath),
        "GIT_CONFIG_NOSYSTEM": "1",
        "GIT_CONFIG_GLOBAL": os.devnull,
        "GIT_TERMINAL_PROMPT": "0",
    }
    return subprocess.run(["git", *args], cwd=path, env=env, check=True, capture_output=True)  # noqa: S603, S607


def _init_repo(path: Path) -> Path:
    path.mkdir(parents=True, exist_ok=True)
    _git(path, "init", "-b", "main")
    _git(path, "config", "user.name", "Test User")
    _git(path, "config", "user.email", "test@example.com")
    (path / "app.py").write_text("VALUE = 1\n", encoding="utf-8")
    _git(path, "add", ".")
    _git(path, "commit", "-m", "initial")
    return path


def _branches(path: Path) -> list[str]:
    out = _git(path, "branch", "--format=%(refname:short)").stdout.decode()
    return [line.strip() for line in out.splitlines() if line.strip()]


def _commit_on_branch(repo: Path, branch: str, app_py: str) -> None:
    """Create *branch* from ``main`` with one commit that rewrites ``app.py``."""
    blob = (
        subprocess.run(
            ["git", "hash-object", "-w", "--stdin"],  # noqa: S607
            cwd=repo,
            input=app_py.encode(),
            check=True,
            capture_output=True,
        )
        .stdout.decode()
        .strip()
    )
    tree = (
        subprocess.run(
            ["git", "mktree"],  # noqa: S607
            cwd=repo,
            input=f"100644 blob {blob}\tapp.py\n".encode(),
            check=True,
            capture_output=True,
        )
        .stdout.decode()
        .strip()
    )
    commit = _git(repo, "commit-tree", tree, "-p", "main", "-m", f"edit on {branch}")
    _git(repo, "branch", branch, commit.stdout.decode().strip())


class _Members:
    """Fake workers keyed by thread title.

    ``outcomes`` maps a title to ``ready`` (default) or ``failed``. Titles in
    ``hold`` wait until :attr:`gate` is set. ``cost`` makes each member report
    that many dollars of usage before it ends. ``edits`` maps a title to the new
    content of ``app.py``, committed on that member's branch.
    """

    def __init__(
        self,
        repo: Path,
        *,
        outcomes: dict[str, str] | None = None,
        hold: set[str] | None = None,
        cost: float = 0.0,
        edits: dict[str, str] | None = None,
    ) -> None:
        self.repo = repo
        self.edits = edits or {}
        self.outcomes = outcomes or {}
        self.hold = hold or set()
        self.cost = cost
        self.gate = asyncio.Event()
        self.started: list[str] = []

    async def __call__(self, request: DispatchRequest) -> DispatchResult:
        ledger, _ = load_super_ledger(request.root)
        ticket = next(
            t
            for t in ledger.list_tickets(parent_input_id=request.parent_input_id)
            if t.state == TicketState.ADMITTED
        )
        tid = ticket.ticket_id
        self.started.append(ticket.title)
        ledger.transition_ticket(tid, TicketState.DISPATCHED, attempts=ticket.attempts + 1)
        if self.cost and request.event_sink is not None:
            await request.event_sink(
                Event(
                    type=EventType.TOKEN_USAGE,
                    run_id=f"{tid}-run",
                    data={"run": {"total_tokens": 1_000, "cost_usd": self.cost}},
                )
            )
        if ticket.title in self.hold:
            try:
                await self.gate.wait()
            except asyncio.CancelledError:
                ledger.transition_ticket(tid, TicketState.CANCELLED, blocked_reason="Cancelled.")
                raise
        if self.outcomes.get(ticket.title) == "failed":
            ledger.transition_ticket(tid, TicketState.FAILED, blocked_reason="tests failed")
            return {"ready_for_review": [], "integrated": [], "blocked": [], "failed": [tid]}
        branch = f"{_PREFIX}/{tid}-a1"
        if ticket.title in self.edits:
            _commit_on_branch(self.repo, branch, self.edits[ticket.title])
        else:
            _git(self.repo, "branch", branch)
        ledger.transition_ticket(tid, TicketState.VERIFYING)
        ledger.transition_ticket(
            tid,
            TicketState.READY_FOR_REVIEW,
            branch=branch,
            verification_summary="checks passed",
            metadata_update={"verification_reason": "passed"},
        )
        return {"ready_for_review": [tid], "integrated": [], "blocked": [], "failed": []}


def _config(**overrides: Any) -> ForgeConfig:
    settings = {"swarms_enabled": True, "admission_mode": "auto", **overrides}
    return ForgeConfig(super_agent=SuperAgentSettings(**settings))


def _services(
    workers: _Members,
    *,
    clock: Any = None,
    bus: EventBus | None = None,
    judge_policy: Any = None,
    **cfg: Any,
) -> tuple[ThreadService, SwarmService]:
    config = _config(**cfg)
    threads = ThreadService(dispatch_fn=workers, config_loader=lambda: config)
    kwargs: dict[str, Any] = {"config_loader": lambda: config, "poll_seconds": 0.01}
    if clock is not None:
        kwargs["clock"] = clock
    # No judge unless a test passes one: these tests must never call a real model.
    kwargs["judge_policy"] = judge_policy or (lambda _cfg: None)
    swarms = SwarmService(threads, event_bus=bus, **kwargs)
    return threads, swarms


def _members(*titles: str) -> list[dict[str, Any]]:
    return [{"title": t, "instructions": f"Attempt {t}: set VALUE to 2."} for t in titles]


async def _until(swarms: SwarmService, repo: Path, sid: str, *states: str) -> dict[str, Any]:
    for _ in polling():
        item = swarms.detail(repo, sid)
        if item["state"] in states:
            return item
        await asyncio.sleep(0.01)
    raise AssertionError(f"swarm stayed {swarms.detail(repo, sid)['state']}")


@pytest.fixture
def repo(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Path:
    monkeypatch.setattr(
        "agent_forge.orchestration.super_agent_store.USER_CONFIG_DIR",
        tmp_path / "user-cfg",
    )
    return _init_repo(tmp_path / "repo")


# -- ledger record ----------------------------------------------------------


def test_ledger_persists_swarms_and_recovers_them(tmp_path: Path) -> None:
    ledger = TicketLedger(tmp_path / "ledger")
    swarm = ledger.add_swarm(
        Swarm(
            title="Health route",
            goal="Add /health",
            pattern="best_of_n",
            members=[SwarmMember(title="A", instructions="Do it.")],
        )
    )
    ledger.update_swarm(swarm.swarm_id, state=SwarmState.RUNNING, started_at="t0")
    recovered = TicketLedger.recover(tmp_path / "ledger")
    again = recovered.get_swarm(swarm.swarm_id)
    assert again.state == SwarmState.RUNNING
    assert again.started_at == "t0"
    assert [s.swarm_id for s in recovered.list_swarms()] == [swarm.swarm_id]


def test_ledger_refuses_an_illegal_swarm_transition(tmp_path: Path) -> None:
    ledger = TicketLedger(tmp_path / "ledger")
    swarm = ledger.add_swarm(Swarm(title="T", goal="G", pattern="split"))
    with pytest.raises(InvalidSwarmTransitionError):
        ledger.update_swarm(swarm.swarm_id, state=SwarmState.READY)


# -- creating ---------------------------------------------------------------


def test_create_refuses_when_swarms_are_off(repo: Path) -> None:
    workers = _Members(repo)
    _threads, swarms = _services(workers, swarms_enabled=False)
    with pytest.raises(SwarmError) as err:
        swarms.create(repo, title="T", goal="G", pattern="best_of_n", members=_members("A"))
    assert err.value.status_code == 403


def test_studio_turns_swarms_on_for_one_folder_and_keeps_the_choice(repo: Path) -> None:
    threads, swarms = _services(_Members(repo), swarms_enabled=False)
    assert swarms.enabled(repo) is False
    assert swarms.set_enabled(repo, True) is True
    assert swarms.defaults(repo)["enabled"] is True
    assert swarms.defaults()["enabled"] is False  # the config itself is unchanged
    swarms.create(repo, title="T", goal="G", pattern="best_of_n", members=_members("A"))
    names = {
        d.name for d in create_supervisor_registry(threads, repo, swarms=swarms).list_definitions()
    }
    assert names >= _SWARM_TOOLS
    # Other thread settings keep the choice, and so does a restart.
    threads.update_settings(repo, verify_command="pytest")
    _threads2, swarms2 = _services(_Members(repo), swarms_enabled=False)
    assert swarms2.enabled(repo) is True
    # None follows the config again.
    assert swarms2.set_enabled(repo, None) is False


def test_studio_can_turn_swarms_off_when_the_config_has_them_on(repo: Path) -> None:
    _threads, swarms = _services(_Members(repo))
    assert swarms.set_enabled(repo, False) is False
    with pytest.raises(SwarmError, match="Swarms menu"):
        swarms.create(repo, title="T", goal="G", pattern="best_of_n", members=_members("A"))


@pytest.mark.parametrize(
    ("kwargs", "message"),
    [
        ({"pattern": "debate"}, "Unknown pattern"),
        ({"members": _members(*"ABCDEFGHI")}, "limit is 8"),
        ({"members": []}, "at least one member"),
        ({"caps": {"stop_after_ready": 3}}, "stop_after_ready"),
        ({"caps": {"members": 5}}, "caps.members is 5"),
        ({"caps": {"max_cost_usd": -1}}, "Invalid swarm plan"),
    ],
)
def test_create_refuses_plans_over_a_limit(
    repo: Path, kwargs: dict[str, Any], message: str
) -> None:
    _threads, swarms = _services(_Members(repo))
    plan: dict[str, Any] = {"pattern": "best_of_n", "members": _members("A", "B"), **kwargs}
    with pytest.raises(SwarmError, match=message):
        swarms.create(repo, title="T", goal="G", **plan)


def test_create_refuses_a_cost_cap_above_the_configured_total(repo: Path) -> None:
    _threads, swarms = _services(_Members(repo), max_total_cost_usd=0.5)
    with pytest.raises(SwarmError, match="above the configured limit"):
        swarms.create(repo, title="T", goal="G", pattern="best_of_n", members=_members("A"))


def test_create_waits_for_approval_with_configured_defaults(repo: Path) -> None:
    _threads, swarms = _services(_Members(repo), swarm_default_max_minutes=12.0)
    item = swarms.create(repo, title="T", goal="G", pattern="best_of_n", members=_members("A", "B"))
    assert item["state"] == "awaiting_approval"
    assert item["caps"]["members"] == 2
    assert item["caps"]["max_minutes"] == 12.0
    assert [m["status"] for m in item["members"]] == ["planned", "planned"]


# -- running ----------------------------------------------------------------


def test_approved_swarm_runs_every_member_and_waits_for_selection(repo: Path) -> None:
    async def scenario() -> None:
        workers = _Members(repo, outcomes={"B": "failed"})
        bus = EventBus()
        seen: list[str] = []

        async def on_update(event: Event) -> None:
            seen.append(event.data["state"])

        await bus.subscribe(EventType.SUPER_SWARM_UPDATED, on_update)
        threads, swarms = _services(workers, bus=bus)
        sid = swarms.create(
            repo, title="T", goal="G", pattern="best_of_n", members=_members("A", "B", "C")
        )["id"]
        running = await swarms.approve(repo, sid)
        assert running["state"] == "running"
        done = await _until(swarms, repo, sid, "selecting")
        assert done["counts"] == {"ready": 2, "failed": 1}
        assert done["detail"] == "2 of 3 members ready."
        assert sorted(workers.started) == ["A", "B", "C"]
        for member in done["members"]:
            thread = threads.detail(repo, member["thread_id"])
            assert thread["swarm_id"] == sid
        await asyncio.sleep(0.05)
        assert seen[0] == "awaiting_approval"
        assert "selecting" in seen

    asyncio.run(scenario())


def test_approve_twice_is_refused(repo: Path) -> None:
    async def scenario() -> None:
        _threads, swarms = _services(_Members(repo))
        sid = swarms.create(repo, title="T", goal="G", pattern="best_of_n", members=_members("A"))[
            "id"
        ]
        await swarms.approve(repo, sid)
        with pytest.raises(SwarmError, match="not waiting for approval"):
            await swarms.approve(repo, sid)
        await _until(swarms, repo, sid, "selecting")

    asyncio.run(scenario())


def test_swarm_fails_when_no_member_is_ready_and_removes_nothing_it_did_not_make(
    repo: Path,
) -> None:
    async def scenario() -> None:
        workers = _Members(repo, outcomes={"A": "failed", "B": "failed"})
        _threads, swarms = _services(workers)
        sid = swarms.create(
            repo, title="T", goal="G", pattern="best_of_n", members=_members("A", "B")
        )["id"]
        await swarms.approve(repo, sid)
        done = await _until(swarms, repo, sid, "failed")
        lines = done["detail"].splitlines()
        assert lines[0] == "No member finished with a ready change."
        assert lines[1:] == ["A: failed (tests failed)", "B: failed (tests failed)"]
        assert done["finished_at"]
        assert _branches(repo) == ["main"]

    asyncio.run(scenario())


def test_stop_after_ready_cancels_the_remaining_members(repo: Path) -> None:
    async def scenario() -> None:
        workers = _Members(repo, hold={"C"})
        _threads, swarms = _services(workers)
        sid = swarms.create(
            repo,
            title="T",
            goal="G",
            pattern="best_of_n",
            members=_members("A", "B", "C"),
            caps={"stop_after_ready": 2},
        )["id"]
        await swarms.approve(repo, sid)
        done = await _until(swarms, repo, sid, "selecting")
        assert done["detail"] == "2 members ready; stopped the rest."
        statuses = {m["title"]: m["status"] for m in done["members"]}
        assert statuses == {"A": "ready", "B": "ready", "C": "cancelled"}

    asyncio.run(scenario())


def test_cost_cap_stops_the_swarm_and_cancels_running_members(repo: Path) -> None:
    async def scenario() -> None:
        workers = _Members(repo, hold={"A", "B"}, cost=0.30)
        _threads, swarms = _services(workers)
        sid = swarms.create(
            repo,
            title="T",
            goal="G",
            pattern="best_of_n",
            members=_members("A", "B"),
            caps={"max_cost_usd": 0.5},
        )["id"]
        await swarms.approve(repo, sid)
        done = await _until(swarms, repo, sid, "failed")
        assert done["detail"] == "Reached the cost cap of $0.50."
        assert done["usage"]["cost_usd"] == pytest.approx(0.6)
        assert done["usage"]["tokens"] == 2_000
        assert {m["status"] for m in done["members"]} == {"cancelled"}

    asyncio.run(scenario())


def test_time_cap_stops_the_swarm(repo: Path) -> None:
    async def scenario() -> None:
        now = [0.0]
        workers = _Members(repo, hold={"A"})
        _threads, swarms = _services(workers, clock=lambda: now[0])
        sid = swarms.create(
            repo,
            title="T",
            goal="G",
            pattern="best_of_n",
            members=_members("A"),
            caps={"max_minutes": 1},
        )["id"]
        await swarms.approve(repo, sid)
        now[0] = 61.0
        done = await _until(swarms, repo, sid, "failed")
        assert done["detail"] == "Reached the time cap of 1 minutes."

    asyncio.run(scenario())


# -- stopping ---------------------------------------------------------------


def test_cancel_stops_members_and_removes_their_branches(repo: Path) -> None:
    async def scenario() -> None:
        workers = _Members(repo, hold={"B"})
        _threads, swarms = _services(workers)
        sid = swarms.create(
            repo, title="T", goal="G", pattern="best_of_n", members=_members("A", "B")
        )["id"]
        await swarms.approve(repo, sid)
        for _ in polling():
            item = swarms.detail(repo, sid)
            if item["counts"].get("ready") == 1:
                break
            await asyncio.sleep(0.01)
        assert any(b.startswith(_PREFIX) for b in _branches(repo))
        done = await swarms.cancel(repo, sid)
        assert done["state"] == "cancelled"
        assert {m["title"]: m["status"] for m in done["members"]} == {
            "A": "cancelled",
            "B": "cancelled",
        }
        assert _branches(repo) == ["main"]
        with pytest.raises(SwarmError, match="already ended"):
            await swarms.cancel(repo, sid)

    asyncio.run(scenario())


def test_cancel_before_approval_ends_the_swarm(repo: Path) -> None:
    async def scenario() -> None:
        workers = _Members(repo)
        _threads, swarms = _services(workers)
        sid = swarms.create(repo, title="T", goal="G", pattern="review", members=_members("A"))[
            "id"
        ]
        done = await swarms.cancel(repo, sid)
        assert done["state"] == "cancelled"
        assert workers.started == []

    asyncio.run(scenario())


def test_running_swarm_from_a_stopped_server_is_marked_failed(repo: Path) -> None:
    ledger, _ = load_super_ledger(repo)
    swarm = ledger.add_swarm(
        Swarm(title="T", goal="G", pattern="best_of_n", state=SwarmState.RUNNING)
    )
    _threads, swarms = _services(_Members(repo))
    item = swarms.detail(repo, swarm.swarm_id)
    assert item["state"] == "failed"
    assert item["detail"] == "Stopped when Agent Forge closed."


def test_remove_branch_only_touches_its_own_prefix(repo: Path) -> None:
    async def scenario() -> None:
        _git(repo, "branch", "feature/mine")
        _git(repo, "branch", f"{_PREFIX}/tkt-1-a1")
        manager = WorktreeManager(repo, branch_prefix=_PREFIX)
        assert await manager.remove_branch("feature/mine") is False
        assert await manager.remove_branch(f"{_PREFIX}/tkt-1-a1") is True
        assert sorted(_branches(repo)) == ["feature/mine", "main"]

    asyncio.run(scenario())


# -- best-of-N fan-in -------------------------------------------------------


async def _selecting(
    repo: Path, workers: _Members, *titles: str, pattern: str = "best_of_n"
) -> tuple[ThreadService, SwarmService, str]:
    threads, swarms = _services(workers)
    sid = swarms.create(repo, title="T", goal="G", pattern=pattern, members=_members(*titles))["id"]
    await swarms.approve(repo, sid)
    await _until(swarms, repo, sid, "selecting", "failed")
    return threads, swarms, sid


def _thread_id(item: dict[str, Any], title: str) -> str:
    return next(m["thread_id"] for m in item["members"] if m["title"] == title)


def test_best_of_n_lists_ready_members_with_their_diff_and_check(repo: Path) -> None:
    async def scenario() -> None:
        workers = _Members(
            repo,
            outcomes={"C": "failed"},
            edits={"A": "VALUE = 2\n", "B": "VALUE = 2\nNAME = 'b'\n"},
        )
        _threads, swarms, sid = await _selecting(repo, workers, "A", "B", "C")
        found = await swarms.candidates(repo, sid)
        assert [c["title"] for c in found] == ["A", "B"]
        by_title = {c["title"]: c for c in found}
        assert by_title["A"]["diff"] == {"files": 1, "insertions": 1, "deletions": 1}
        assert by_title["B"]["diff"] == {"files": 1, "insertions": 2, "deletions": 1}
        assert by_title["A"]["checked"] is True
        assert by_title["A"]["check_summary"] == "checks passed"
        assert not any(c["chosen"] for c in found)

    asyncio.run(scenario())


def test_best_of_n_integrates_only_the_chosen_member(repo: Path) -> None:
    async def scenario() -> None:
        workers = _Members(repo, edits={"A": "VALUE = 2\n", "B": "VALUE = 3\n"})
        threads, swarms, sid = await _selecting(repo, workers, "A", "B")
        item = swarms.detail(repo, sid)
        chosen = await swarms.select(repo, sid, _thread_id(item, "B"), reason="smaller diff")
        assert chosen["state"] == "ready"
        assert chosen["selection"]["title"] == "B"
        assert chosen["selection"]["by"] == "user"
        assert chosen["selection"]["reason"] == "smaller diff"
        done = await swarms.integrate(repo, sid)
        assert done["state"] == "integrated"
        assert done["detail"] == "Merged B."
        statuses = {m["title"]: m["status"] for m in done["members"]}
        assert statuses["A"] == "cancelled"
        assert threads.detail(repo, _thread_id(item, "B"))["state"] == "integrated"
        assert (repo / "app.py").read_text(encoding="utf-8") == "VALUE = 3\n"
        assert _branches(repo) == ["main"]

    asyncio.run(scenario())


def test_best_of_n_choice_can_change_until_integration(repo: Path) -> None:
    async def scenario() -> None:
        workers = _Members(repo, edits={"A": "VALUE = 2\n", "B": "VALUE = 3\n"})
        _threads, swarms, sid = await _selecting(repo, workers, "A", "B")
        item = swarms.detail(repo, sid)
        await swarms.select(repo, sid, _thread_id(item, "B"))
        again = await swarms.select(repo, sid, _thread_id(item, "A"))
        assert again["state"] == "ready"
        assert again["selection"]["title"] == "A"
        found = await swarms.candidates(repo, sid)
        assert [c["title"] for c in found if c["chosen"]] == ["A"]
        await swarms.integrate(repo, sid)
        assert (repo / "app.py").read_text(encoding="utf-8") == "VALUE = 2\n"

    asyncio.run(scenario())


def test_best_of_n_refuses_a_member_without_a_ready_change(repo: Path) -> None:
    async def scenario() -> None:
        workers = _Members(repo, outcomes={"A": "failed"}, edits={"B": "VALUE = 3\n"})
        _threads, swarms, sid = await _selecting(repo, workers, "A", "B")
        item = swarms.detail(repo, sid)
        with pytest.raises(SwarmError, match="no ready change"):
            await swarms.select(repo, sid, _thread_id(item, "A"))
        with pytest.raises(SwarmError, match="not a member"):
            await swarms.select(repo, sid, "tkt-other")
        with pytest.raises(SwarmError, match="choose a member first"):
            await swarms.integrate(repo, sid)

    asyncio.run(scenario())


def test_merge_conflict_keeps_the_swarm_ready(repo: Path) -> None:
    async def scenario() -> None:
        workers = _Members(repo, edits={"A": "VALUE = 2\n"})
        threads, swarms, sid = await _selecting(repo, workers, "A")
        (repo / "app.py").write_text("VALUE = 9\n", encoding="utf-8")
        _git(repo, "commit", "-am", "diverge")
        item = swarms.detail(repo, sid)
        await swarms.select(repo, sid, _thread_id(item, "A"))
        with pytest.raises(SwarmError, match="did not complete") as err:
            await swarms.integrate(repo, sid)
        assert err.value.status_code == 409
        assert swarms.detail(repo, sid)["state"] == "ready"
        assert threads.detail(repo, _thread_id(item, "A"))["state"] != "integrated"

    asyncio.run(scenario())


def test_only_pick_one_patterns_choose_a_member(repo: Path) -> None:
    async def scenario() -> None:
        workers = _Members(repo, edits={"A": "VALUE = 2\n"})
        _threads, swarms, sid = await _selecting(repo, workers, "A", pattern="review")
        item = swarms.detail(repo, sid)
        with pytest.raises(SwarmError, match="does not pick one member"):
            await swarms.select(repo, sid, _thread_id(item, "A"))
        with pytest.raises(SwarmError, match="does not pick one member"):
            await swarms.candidates(repo, sid)

    asyncio.run(scenario())


# -- supervisor tools -------------------------------------------------------

_SWARM_TOOLS = {
    "start_swarm",
    "read_swarm",
    "wait_for_swarm",
    "cancel_swarm",
    "integrate_swarm",
    "list_swarm_plans",
}


def test_supervisor_has_swarm_tools_only_when_swarms_are_on(repo: Path) -> None:
    threads, swarms = _services(_Members(repo))
    on = {
        d.name for d in create_supervisor_registry(threads, repo, swarms=swarms).list_definitions()
    }
    assert on >= _SWARM_TOOLS
    assert not _SWARM_TOOLS & {
        d.name for d in create_supervisor_registry(threads, repo).list_definitions()
    }
    threads_off, swarms_off = _services(_Members(repo), swarms_enabled=False)
    off = create_supervisor_registry(threads_off, repo, swarms=swarms_off)
    assert not _SWARM_TOOLS & {d.name for d in off.list_definitions()}
    assert "## Swarms" in build_supervisor_prompt(repo, swarms=True)
    assert "## Swarms" not in build_supervisor_prompt(repo)


def test_start_swarm_card_shows_the_plan_estimate_and_cap(repo: Path) -> None:
    threads, swarms = _services(_Members(repo), default_ticket_max_tokens=50_000)
    tools = create_supervisor_registry(
        threads, repo, provider="anthropic", model="claude-haiku-5-5", swarms=swarms
    )
    tool = tools.get("start_swarm")
    assert tool.requires_approval is True
    assert tool.approval_mode == "prompt"
    card = tool.approval_summary(
        {
            "title": "Add clamp",
            "goal": "Add clamp()",
            "pattern": "best_of_n",
            "instructions": "Add clamp() to mathx.py.",
            "count": 2,
            "caps": {"max_cost_usd": 0.4},
        }
    )
    assert "Start a best_of_n swarm: Add clamp" in card
    assert "2 members, up to 50,000 tokens each." in card
    assert "Estimated cost up to $" in card
    assert "Hard cap $0.40 and 30 minutes." in card
    assert "- Attempt 1 (claude-haiku-5-5)" in card


def test_estimate_prices_known_models_and_flags_unknown_ones(repo: Path) -> None:
    _threads, swarms = _services(_Members(repo), default_ticket_max_tokens=10_000)
    known = swarms.estimate([{"model": "claude-haiku-5-5"}, {"model": "claude-haiku-5-5"}])
    assert known["tokens"] == 20_000
    assert known["cost_usd"] is not None and known["cost_usd"] > 0
    unknown = swarms.estimate([{"model": "claude-haiku-5-5"}, {"model": "no-such-model"}])
    assert unknown["cost_usd"] is None


def test_supervisor_runs_a_best_of_n_swarm_end_to_end(repo: Path) -> None:
    async def scenario() -> None:
        workers = _Members(repo, edits={"Attempt 1": "VALUE = 2\n", "Attempt 2": "VALUE = 3\n"})
        threads, swarms = _services(workers)
        tools = create_supervisor_registry(threads, repo, swarms=swarms)
        box = NullSandbox()
        started = await tools.get("start_swarm").execute(
            {
                "title": "Bump value",
                "goal": "Set VALUE higher",
                "pattern": "best_of_n",
                "instructions": "Raise VALUE in app.py.",
                "count": 2,
            },
            box,
        )
        assert started.error is None, started.error
        assert "Started swarm" in started.output
        sid = swarms.list_swarms(repo)[0]["id"]
        digest = await tools.get("wait_for_swarm").execute(
            {"swarm_id": sid, "timeout_seconds": 5}, box
        )
        assert "selecting" in digest.output
        assert "Candidates the user can choose from:" in digest.output
        assert "Attempt 2" in digest.output and "+1 -1" in digest.output
        listed = await tools.get("read_swarm").execute({}, box)
        assert sid in listed.output
        pick = next(
            m["thread_id"] for m in swarms.detail(repo, sid)["members"] if m["title"] == "Attempt 2"
        )
        merged = await tools.get("integrate_swarm").execute(
            {"swarm_id": sid, "thread_id": pick}, box
        )
        assert merged.error is None, merged.error
        assert "integrated" in merged.output
        assert swarms.detail(repo, sid)["selection"]["by"] == "user"
        assert (repo / "app.py").read_text(encoding="utf-8") == "VALUE = 3\n"

    asyncio.run(scenario())


def test_swarm_integration_is_refused_without_the_users_approval(repo: Path) -> None:
    async def scenario() -> None:
        threads, swarms = _services(_Members(repo))
        tool = create_supervisor_registry(threads, repo, swarms=swarms).get("integrate_swarm")
        asked: list[str] = []

        async def say_no(request: Any) -> bool:
            asked.append(request.reason)
            return False

        args = {"swarm_id": "swm-0000000000", "thread_id": "tkt-0000000000"}
        request, decision = await ApprovalGate("auto", say_no).evaluate(
            "integrate_swarm", args, tool=tool
        )
        assert request is not None and request.category == "swarm_integration"
        assert decision is not None and decision.approved is False
        assert asked and "Merge member tkt-0000000000" in asked[0]
        _req, denied = await ApprovalGate("deny").evaluate("integrate_swarm", args, tool=tool)
        assert denied is not None and denied.approved is False

    asyncio.run(scenario())


def test_cancel_swarm_tool_stops_a_running_swarm(repo: Path) -> None:
    async def scenario() -> None:
        workers = _Members(repo, hold={"Attempt 1"})
        threads, swarms = _services(workers)
        tools = create_supervisor_registry(threads, repo, swarms=swarms)
        box = NullSandbox()
        await tools.get("start_swarm").execute(
            {"title": "T", "goal": "G", "pattern": "best_of_n", "instructions": "Go.", "count": 1},
            box,
        )
        sid = swarms.list_swarms(repo)[0]["id"]
        cancelled = await tools.get("cancel_swarm").execute({"swarm_id": sid}, box)
        assert "Cancelled" in cancelled.output
        assert swarms.detail(repo, sid)["state"] == "cancelled"
        again = await tools.get("cancel_swarm").execute({"swarm_id": sid}, box)
        assert again.error and "already ended" in again.error

    asyncio.run(scenario())


def test_member_that_ends_while_the_swarm_is_read_is_not_shown_as_failed(
    repo: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """The members' saved states and live states are read a moment apart."""

    async def scenario() -> None:
        workers = _Members(repo, hold={"A"})
        threads, swarms = _services(workers)
        sid = swarms.create(repo, title="T", goal="G", pattern="best_of_n", members=_members("A"))[
            "id"
        ]
        started = await swarms.approve(repo, sid)
        rt = threads._rt(started["members"][0]["thread_id"])
        async with asyncio.timeout(30):
            while swarms.detail(repo, sid)["members"][0]["status"] != "running":
                await asyncio.sleep(0.01)
        load, task = swarms._load, rt.task

        def _member_ends_after_the_read(root: Path) -> TicketLedger:
            ledger = load(root)
            rt.task = None
            return ledger

        monkeypatch.setattr(swarms, "_load", _member_ends_after_the_read)
        seen = swarms.detail(repo, sid)
        monkeypatch.setattr(swarms, "_load", load)
        rt.task = task
        assert seen["members"][0]["status"] == "running"
        workers.gate.set()
        assert (await _until(swarms, repo, sid, "selecting"))["counts"]["ready"] == 1

    asyncio.run(scenario())


@pytest.mark.parametrize("read", ["detail", "list_swarms"])
def test_reading_a_swarm_as_it_ends_does_not_fail_it(
    repo: Path, monkeypatch: pytest.MonkeyPatch, read: str
) -> None:
    """A read that loaded the running swarm just before it ended must not mark it stopped."""

    async def scenario() -> None:
        workers = _Members(repo, hold={"A", "B"})
        _, swarms = _services(workers)
        sid = swarms.create(
            repo, title="T", goal="G", pattern="best_of_n", members=_members("A", "B")
        )["id"]
        await swarms.approve(repo, sid)
        before_the_end = swarms._load(repo)
        assert before_the_end.get_swarm(sid).state.value == "running"
        workers.gate.set()
        async with asyncio.timeout(30):
            while swarms._load(repo).get_swarm(sid).state.value == "running":
                await asyncio.sleep(0.01)
        await asyncio.sleep(0.05)

        fresh = swarms._load
        loads = [before_the_end]
        monkeypatch.setattr(swarms, "_load", lambda root: loads.pop() if loads else fresh(root))
        seen = swarms.detail(repo, sid) if read == "detail" else swarms.list_swarms(repo)[0]
        assert seen["state"] == "selecting"
        assert fresh(repo).get_swarm(sid).state.value == "selecting"

    asyncio.run(scenario())


# -- HTTP routes ------------------------------------------------------------


def test_swarm_routes_list_compare_choose_and_merge(
    repo: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    from fastapi.testclient import TestClient

    from agent_forge.acp.server import ACPServer
    from agent_forge.acp.ws_transport import create_acp_ws_app

    monkeypatch.setenv("AGENT_FORGE_ACP_TOKEN", "test-token")
    monkeypatch.setattr(
        "agent_forge.super_agent.super_swarms.build_judge_policy", lambda _cfg: None
    )
    workers = _Members(repo, edits={"A": "VALUE = 2\n", "B": "VALUE = 3\n"})
    config = _config()
    app = create_acp_ws_app(
        workspace_root=repo,
        server_factory=lambda: ACPServer(),
        super_dispatch_fn=workers,
        config_loader=lambda: config,
    )
    with TestClient(app) as client:
        csrf = client.post("/auth/session", headers={"Authorization": "Bearer test-token"}).json()[
            "csrfToken"
        ]
        headers = {"X-CSRF-Token": csrf}
        empty = client.get("/workspace/super/swarms").json()
        assert empty == {"enabled": True, "swarms": []}
        off = client.post(
            "/workspace/super/swarms/settings", json={"enabled": False}, headers=headers
        )
        assert off.json() == {"enabled": False, "swarms": []}
        assert (
            client.post("/workspace/super/swarms/settings", json={"enabled": False}).status_code
            == 403
        )
        back = client.post(
            "/workspace/super/swarms/settings", json={"enabled": None}, headers=headers
        )
        assert back.json()["enabled"] is True
        swarms: SwarmService = app.state.swarm_service

        async def _start() -> str:
            sid = swarms.create(
                repo, title="T", goal="G", pattern="best_of_n", members=_members("A", "B")
            )["id"]
            await swarms.approve(repo, sid)
            return sid

        sid = client.portal.call(_start)
        # Generous: a loaded CI runner can take seconds to settle the members.
        # A wall-clock deadline, since each poll itself slows down under load.
        deadline = time.monotonic() + 60
        while time.monotonic() < deadline:
            if client.get(f"/workspace/super/swarms/{sid}").json()["swarm"]["state"] == "selecting":
                break
            time.sleep(0.02)
        full = client.get(f"/workspace/super/swarms/{sid}").json()
        assert [c["title"] for c in full["candidates"]] == ["A", "B"], full["swarm"]
        pick = full["candidates"][1]["thread_id"]
        assert (
            client.post(
                f"/workspace/super/swarms/{sid}/select", json={"thread_id": pick}
            ).status_code
            == 403
        )
        chosen = client.post(
            f"/workspace/super/swarms/{sid}/select", json={"thread_id": pick}, headers=headers
        ).json()
        assert chosen["swarm"]["state"] == "ready"
        assert [c["chosen"] for c in chosen["candidates"]] == [False, True]
        merged = client.post(f"/workspace/super/swarms/{sid}/integrate", headers=headers).json()
        assert merged["swarm"]["state"] == "integrated"
        assert (repo / "app.py").read_text(encoding="utf-8") == "VALUE = 3\n"
        again = client.post(f"/workspace/super/swarms/{sid}/cancel", headers=headers)
        assert again.status_code == 409
        missing = client.get("/workspace/super/swarms/swm-0000000000")
        assert missing.status_code == 404


def test_no_further_member_starts_after_one_stopped_for_refusals(repo: Path) -> None:
    async def scenario() -> None:
        threads, swarms = _services(_Members(repo, hold={"A"}))
        sid = swarms.create(
            repo, title="T", goal="G", pattern="best_of_n", members=_members("A", "B")
        )["id"]
        await swarms.approve(repo, sid)
        ledger = threads.ledger(repo)
        swarm = ledger.get_swarm(sid)
        ledger.update_ticket_metadata(swarm.member_ticket_ids[0], {"stopped_on_refusals": True})

        with pytest.raises(ThreadError, match="stopped after refused actions"):
            await swarms._start_member(repo, ledger, swarm, 1)
        await swarms.cancel(repo, sid)

    asyncio.run(scenario())
