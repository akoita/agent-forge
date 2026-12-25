"""Tests for split swarms: plan checks, the swarm branch, conflicts, and the whole-goal check."""

from __future__ import annotations

import asyncio
import shlex
import subprocess
import sys
import tempfile
from pathlib import Path
from typing import TYPE_CHECKING, Any

import pytest

from agent_forge.orchestration import (
    SuperAgentDispatcher,
    Ticket,
    TicketExecutionContext,
    WorkerExecutionResult,
)
from agent_forge.orchestration.super_agent import TicketState
from agent_forge.orchestration.super_agent_dispatcher import verify_patch_independently
from agent_forge.orchestration.super_agent_store import load_super_ledger
from agent_forge.orchestration.super_swarm import SplitPlanError, SwarmMember, split_order
from agent_forge.sandbox.base import ExecResult, Sandbox, SandboxConfig
from agent_forge.super_agent.super_swarms import SwarmError, SwarmService
from agent_forge.super_agent.super_threads import ThreadService
from tests.unit.test_super_swarms import _branches, _config, _git, _init_repo

if TYPE_CHECKING:
    from collections.abc import Callable

    from agent_forge.super_agent.super_dispatch import DispatchRequest, DispatchResult

_PREFIX = "agent-forge/super"


@pytest.fixture
def repo(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Path:
    monkeypatch.setattr(
        "agent_forge.orchestration.super_agent_store.USER_CONFIG_DIR",
        tmp_path / "user-cfg",
    )
    return _init_repo(tmp_path / "repo")


class _Parts:
    """Fake split workers: each title writes files on a branch from its start commit.

    ``files(title, attempt, checkout)`` returns the files to write, given a
    checkout of the start commit, or ``None`` to fail the part.
    """

    def __init__(self, repo: Path, files: Callable[[str, int, Path], dict[str, str] | None]):
        self.repo = repo
        self.files = files
        self.attempts: dict[str, int] = {}
        self.starts: dict[str, list[str]] = {}

    async def __call__(self, request: DispatchRequest) -> DispatchResult:
        ledger, _ = load_super_ledger(request.root)
        ticket = next(
            t
            for t in ledger.list_tickets(parent_input_id=request.parent_input_id)
            if t.state == TicketState.ADMITTED
        )
        tid = ticket.ticket_id
        title = ticket.title
        attempt = self.attempts.get(title, 0) + 1
        self.attempts[title] = attempt
        start = str(ticket.metadata.get("resume_from") or "main")
        self.starts.setdefault(title, []).append(start)
        ledger.transition_ticket(tid, TicketState.DISPATCHED, attempts=ticket.attempts + 1)
        branch = f"{_PREFIX}/{tid}-a1"
        with tempfile.TemporaryDirectory() as tmp:
            checkout = Path(tmp) / "wt"
            _git(self.repo, "worktree", "add", "-b", branch, str(checkout), start)
            try:
                files = self.files(title, attempt, checkout)
                if files is None:
                    # A real worker that fails leaves no branch behind.
                    _git(self.repo, "worktree", "remove", "--force", str(checkout))
                    _git(self.repo, "branch", "-D", branch)
                    ledger.transition_ticket(tid, TicketState.FAILED, blocked_reason="tests failed")
                    return {
                        "ready_for_review": [],
                        "integrated": [],
                        "blocked": [],
                        "failed": [tid],
                    }
                for name, text in files.items():
                    (checkout / name).write_text(text, encoding="utf-8")
                _git(checkout, "add", "-A")
                _git(
                    checkout,
                    "-c",
                    "user.name=T",
                    "-c",
                    "user.email=t@example.com",
                    "commit",
                    "-m",
                    f"{title} attempt {attempt}",
                )
            finally:
                if checkout.exists():
                    _git(self.repo, "worktree", "remove", "--force", str(checkout))
        ledger.transition_ticket(tid, TicketState.VERIFYING)
        ledger.transition_ticket(
            tid,
            TicketState.READY_FOR_REVIEW,
            branch=branch,
            verification_summary="checks passed",
            metadata_update={"verification_reason": "passed"},
        )
        return {"ready_for_review": [tid], "integrated": [], "blocked": [], "failed": []}


class _Check:
    def __init__(self, status: str = "passed") -> None:
        self.status = status
        self.patches: list[str] = []

    async def __call__(self, root: Path, base: str, patch: str) -> dict[str, Any]:
        self.patches.append(patch)
        return {"status": self.status, "summary": f"check {self.status}", "command": "pytest"}


def _services(workers: _Parts, check: _Check | None = None) -> tuple[ThreadService, SwarmService]:
    config = _config()
    threads = ThreadService(dispatch_fn=workers, config_loader=lambda: config)
    swarms = SwarmService(
        threads,
        config_loader=lambda: config,
        poll_seconds=0.01,
        judge_policy=lambda _cfg: None,
        goal_check=check or _Check(),
    )
    return threads, swarms


def _part(title: str, scope: list[str], depends_on: list[str] | None = None) -> dict[str, Any]:
    return {
        "title": title,
        "instructions": f"Do part {title}.",
        "scope_globs": scope,
        "depends_on": depends_on or [],
    }


async def _run(swarms: SwarmService, repo: Path, members: list[dict[str, Any]]) -> dict[str, Any]:
    sid = swarms.create(repo, title="T", goal="Two parts", pattern="split", members=members)["id"]
    await swarms.approve(repo, sid)
    return await swarms.wait(repo, sid, timeout_seconds=15)


# -- plan checks ---------------------------------------------------------------


def _members(*parts: dict[str, Any]) -> list[SwarmMember]:
    return [SwarmMember.model_validate(p) for p in parts]


def test_split_order_accepts_disjoint_parts_and_orders_dependencies() -> None:
    order = split_order(
        _members(
            _part("Docs", ["README.md"], ["API"]),
            _part("API", ["app/**"]),
            _part("CLI", ["cli/**"]),
        )
    )
    assert order == [1, 2, 0]


@pytest.mark.parametrize(
    ("parts", "message"),
    [
        ((_part("A", ["src/**"]), _part("B", ["src/b.py"])), "can change the same files"),
        ((_part("A", ["a.py"]), _part("B", ["b.py"], ["A"])), "Run this goal as one thread"),
        (
            (_part("A", ["a.py"], ["B"]), _part("B", ["b.py"], ["A"]), _part("C", ["c.py"])),
            "cycle",
        ),
        ((_part("A", ["a.py"], ["Z"]), _part("B", ["b.py"])), "unknown member"),
        ((_part("A", []), _part("B", ["b.py"])), "has no scope"),
        ((_part("A", ["a.py"]), _part("A", ["b.py"])), "different title"),
    ],
)
def test_split_order_refuses_bad_plans(parts: tuple[dict[str, Any], ...], message: str) -> None:
    with pytest.raises(SplitPlanError, match=message):
        split_order(_members(*parts))


def test_overlap_is_allowed_when_a_dependency_orders_the_parts() -> None:
    order = split_order(
        _members(
            _part("Core", ["src/**"]),
            _part("Extra", ["src/extra.py"], ["Core"]),
            _part("Docs", ["README.md"]),
        )
    )
    assert order == [0, 2, 1]


def test_create_refuses_split_plans_with_bad_caps_and_dependencies_elsewhere(repo: Path) -> None:
    _threads, swarms = _services(_Parts(repo, lambda *_: {}))
    parts = [_part("A", ["a.py"]), _part("B", ["b.py"])]
    with pytest.raises(SwarmError, match="drop stop_after_ready"):
        swarms.create(
            repo,
            title="T",
            goal="G",
            pattern="split",
            members=parts,
            caps={"members": 2, "stop_after_ready": 1},
        )
    with pytest.raises(SwarmError, match="Only split members"):
        swarms.create(
            repo,
            title="T",
            goal="G",
            pattern="best_of_n",
            members=[_part("A", ["a.py"]), _part("B", ["b.py"], ["A"])],
        )
    with pytest.raises(SwarmError, match="own check_command"):
        swarms.create(
            repo,
            title="T",
            goal="G",
            pattern="best_of_n",
            members=[{"title": "A", "instructions": "x", "check_command": "pytest a"}],
        )
    with pytest.raises(SwarmError, match="same files") as caught:
        swarms.create(
            repo,
            title="T",
            goal="G",
            pattern="split",
            members=[_part("A", ["*.py"]), _part("B", ["b.py"])],
        )
    assert caught.value.status_code == 400


# -- runtime -------------------------------------------------------------------


def test_disjoint_parts_merge_onto_the_swarm_branch_and_integrate_once(repo: Path) -> None:
    async def scenario() -> None:
        workers = _Parts(repo, lambda title, _n, _c: {f"{title.lower()}.txt": f"{title}\n"})
        check = _Check()
        threads, swarms = _services(workers, check)
        item = await _run(swarms, repo, [_part("A", ["a.txt"]), _part("B", ["b.txt"])])
        assert item["state"] == "ready", item["detail"]
        assert item["detail"] == "All 2 parts merged and the whole-goal check passed."
        assert item["check"]["status"] == "passed"
        assert all(m["merged"] for m in item["members"])
        assert item["branch"] == f"{_PREFIX}/{item['id']}"
        assert "a.txt" in check.patches[0] and "b.txt" in check.patches[0]
        # The user's checkout is untouched until the merge.
        assert not (repo / "a.txt").exists()

        done = await swarms.integrate(repo, item["id"])
        assert done["state"] == "integrated"
        assert done["detail"] == "Merged all 2 parts."
        assert (repo / "a.txt").read_text(encoding="utf-8") == "A\n"
        assert (repo / "b.txt").read_text(encoding="utf-8") == "B\n"
        assert {m["status"] for m in done["members"]} == {"merged"}
        assert _branches(repo) == ["main"]
        assert threads.detail(repo, done["members"][0]["thread_id"])["state"] == "integrated"

    asyncio.run(scenario())


def test_a_dependent_part_starts_from_the_merged_parts(repo: Path) -> None:
    def files(title: str, _n: int, checkout: Path) -> dict[str, str]:
        if title == "Docs":
            # Docs documents what API wrote, so it must see api.txt.
            return {"docs.txt": "Docs for " + (checkout / "api.txt").read_text(encoding="utf-8")}
        return {f"{title.lower()}.txt": f"{title}\n"}

    async def scenario() -> None:
        workers = _Parts(repo, files)
        _threads, swarms = _services(workers)
        item = await _run(
            swarms,
            repo,
            [
                _part("API", ["api.txt"]),
                _part("CLI", ["cli.txt"]),
                _part("Docs", ["docs.txt"], ["API"]),
            ],
        )
        assert item["state"] == "ready", item["detail"]
        assert workers.starts["API"] == ["main"]
        assert workers.starts["Docs"][0] != "main"
        done = await swarms.integrate(repo, item["id"])
        assert done["state"] == "integrated"
        assert (repo / "docs.txt").read_text(encoding="utf-8") == "Docs for API\n"

    asyncio.run(scenario())


def test_a_conflicting_part_is_restarted_once_on_the_swarm_branch(repo: Path) -> None:
    def files(title: str, attempt: int, checkout: Path) -> dict[str, str]:
        if title == "A":
            return {"shared.txt": "from A\n"}
        if attempt == 1:
            # B strays outside its scope and clashes with A.
            return {"shared.txt": "from B\n", "b.txt": "B\n"}
        return {"b.txt": "B on top of " + (checkout / "shared.txt").read_text(encoding="utf-8")}

    async def scenario() -> None:
        workers = _Parts(repo, files)
        _threads, swarms = _services(workers)
        item = await _run(swarms, repo, [_part("A", ["shared.txt"]), _part("B", ["b.txt"])])
        assert item["state"] == "ready", item["detail"]
        b = next(m for m in item["members"] if m["title"] == "B")
        assert b["restarts"] == 1
        assert workers.attempts["B"] == 2
        await swarms.integrate(repo, item["id"])
        assert (repo / "shared.txt").read_text(encoding="utf-8") == "from A\n"
        assert (repo / "b.txt").read_text(encoding="utf-8") == "B on top of from A\n"
        assert _branches(repo) == ["main"]

    asyncio.run(scenario())


def test_a_conflict_past_the_restart_limit_stops_the_swarm(
    repo: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr("agent_forge.super_agent.super_swarms._SPLIT_RESTARTS", 0)

    def files(title: str, _n: int, _c: Path) -> dict[str, str]:
        return {"shared.txt": f"from {title}\n"}

    async def scenario() -> None:
        workers = _Parts(repo, files)
        _threads, swarms = _services(workers)
        item = await _run(swarms, repo, [_part("A", ["shared.txt"]), _part("B", ["b.txt"])])
        assert item["state"] == "failed"
        assert "B conflicts with the merged parts in shared.txt" in item["detail"]
        assert workers.attempts["B"] == 1
        assert _branches(repo) == ["main"]

    asyncio.run(scenario())


def test_a_failed_whole_goal_check_keeps_the_swarm_branch(repo: Path) -> None:
    async def scenario() -> None:
        workers = _Parts(repo, lambda title, _n, _c: {f"{title.lower()}.txt": f"{title}\n"})
        _threads, swarms = _services(workers, _Check("failed"))
        item = await _run(swarms, repo, [_part("A", ["a.txt"]), _part("B", ["b.txt"])])
        assert item["state"] == "failed"
        assert "whole-goal check failed" in item["detail"]
        assert item["check"]["status"] == "failed"
        assert sorted(_branches(repo)) == sorted(["main", item["branch"]])
        with pytest.raises(SwarmError):
            await swarms.integrate(repo, item["id"])

    asyncio.run(scenario())


def test_without_a_check_command_the_swarm_is_ready_unchecked(repo: Path) -> None:
    async def scenario() -> None:
        workers = _Parts(repo, lambda title, _n, _c: {f"{title.lower()}.txt": f"{title}\n"})
        _threads, swarms = _services(workers, _Check("unchecked"))
        item = await _run(swarms, repo, [_part("A", ["a.txt"]), _part("B", ["b.txt"])])
        assert item["state"] == "ready"
        assert "No check command is set" in item["detail"]

    asyncio.run(scenario())


def test_a_failed_part_stops_the_whole_swarm(repo: Path) -> None:
    async def scenario() -> None:
        workers = _Parts(repo, lambda title, _n, _c: None if title == "B" else {"a.txt": "A\n"})
        _threads, swarms = _services(workers)
        item = await _run(swarms, repo, [_part("A", ["a.txt"]), _part("B", ["b.txt"])])
        assert item["state"] == "failed"
        assert item["detail"].startswith("B ended failed: tests failed")
        assert "needs every part" in item["detail"]
        assert _branches(repo) == ["main"]

    asyncio.run(scenario())


def test_cancel_removes_the_swarm_branch(repo: Path) -> None:
    async def scenario() -> None:
        gate = asyncio.Event()

        def files(title: str, _n: int, _c: Path) -> dict[str, str]:
            return {f"{title.lower()}.txt": "x\n"}

        workers = _Parts(repo, files)
        _threads, swarms = _services(workers)
        sid = swarms.create(
            repo,
            title="T",
            goal="G",
            pattern="split",
            members=[_part("A", ["a.txt"]), _part("B", ["b.txt"]), _part("C", ["c.txt"], ["A"])],
        )["id"]
        await swarms.approve(repo, sid)
        branch = swarms.detail(repo, sid)["branch"]
        assert branch in _branches(repo)
        done = await swarms.cancel(repo, sid)
        assert done["state"] == "cancelled"
        gate.set()
        assert branch not in _branches(repo)

    asyncio.run(scenario())


def test_supervisor_runs_a_split_swarm_and_merges_it_once(repo: Path) -> None:
    from agent_forge.super_agent.supervisor import NullSandbox, create_supervisor_registry

    async def scenario() -> None:
        workers = _Parts(repo, lambda title, _n, _c: {f"{title.lower()}.txt": f"{title}\n"})
        threads, swarms = _services(workers)
        tools = create_supervisor_registry(threads, repo, swarms=swarms)
        box = NullSandbox()
        args = {
            "title": "Endpoint and docs",
            "goal": "Add the endpoint and document it",
            "pattern": "split",
            "members": [
                {"title": "Endpoint", "instructions": "Add it.", "scope_globs": ["endpoint.txt"]},
                {"title": "Readme", "instructions": "Document it.", "scope_globs": ["readme.txt"]},
            ],
        }
        card = tools.get("start_swarm").approval_summary(args)
        assert "- Endpoint (default model), changes endpoint.txt" in card
        started = await tools.get("start_swarm").execute(args, box)
        assert started.error is None, started.error
        sid = swarms.list_swarms(repo)[0]["id"]
        digest = await tools.get("wait_for_swarm").execute(
            {"swarm_id": sid, "timeout_seconds": 10}, box
        )
        assert "ready" in digest.output
        assert "merged onto the swarm branch" in digest.output
        assert "Whole-goal check: passed." in digest.output
        merged = await tools.get("integrate_swarm").execute({"swarm_id": sid}, box)
        assert merged.error is None, merged.error
        assert "integrated" in merged.output
        assert (repo / "endpoint.txt").exists() and (repo / "readme.txt").exists()

    asyncio.run(scenario())


def test_the_super_agent_cannot_land_a_split_swarm_with_a_held_part(repo: Path) -> None:
    from dataclasses import asdict

    from agent_forge.agent.command_names import NAMED_LIKE_COMMAND_KEY, NamedLikeCommand
    from agent_forge.super_agent.supervisor import NullSandbox, create_supervisor_registry

    async def scenario() -> None:
        workers = _Parts(repo, lambda title, _n, _c: {f"{title.lower()}.txt": f"{title}\n"})
        threads, swarms = _services(workers)
        tools = create_supervisor_registry(threads, repo, swarms=swarms)
        sid = (
            await _run(
                swarms, repo, [_part("Endpoint", ["endpoint.txt"]), _part("Readme", ["readme.txt"])]
            )
        )["id"]
        ledger, _ = load_super_ledger(repo)
        part = swarms.detail(repo, sid)["members"][1]["thread_id"]
        record = asdict(NamedLikeCommand(["readme.txt"]))
        ledger.update_ticket_metadata(part, {NAMED_LIKE_COMMAND_KEY: record})

        refused = await tools.get("integrate_swarm").execute({"swarm_id": sid}, NullSandbox())

        assert refused.error is not None and "You cannot land this" in refused.error
        assert "`readme.txt`" in refused.error
        assert not (repo / "readme.txt").exists()
        # The user can still land it.
        await swarms.integrate(repo, sid)
        assert (repo / "readme.txt").exists()

    asyncio.run(scenario())


# -- each part checks only itself (#448) ------------------------------------------

_FOLDER_CHECK = f"{sys.executable} -m unittest discover -s tests"
_BUGGY = {
    "text.py": "def slug(text):\n    return text\n",
    "money.py": "def cents(amount):\n    return 0\n",
    "tests/__init__.py": "",
    "tests/test_text.py": (
        "import unittest\nfrom text import slug\n\n\nclass T(unittest.TestCase):\n"
        "    def test_slug(self):\n        self.assertEqual(slug('A B'), 'a-b')\n"
    ),
    "tests/test_money.py": (
        "import unittest\nfrom money import cents\n\n\nclass M(unittest.TestCase):\n"
        "    def test_cents(self):\n        self.assertEqual(cents('1.10'), 110)\n"
    ),
}
_FIXES = {
    "Fix slug": {"text.py": "def slug(text):\n    return '-'.join(text.lower().split())\n"},
    "Fix cents": {"money.py": "def cents(amount):\n    return round(float(amount) * 100)\n"},
}


class _LocalSandbox(Sandbox):
    """Runs the check on the verify checkout with a local process, for unit tests only."""

    def __init__(self, ran: list[str]) -> None:
        self.ran = ran
        self.path = ""

    async def start(self, repo_path: str, config: SandboxConfig | None = None) -> None:
        del config
        self.path = repo_path

    async def stop(self) -> None:
        return None

    async def is_alive(self) -> bool:
        return bool(self.path)

    async def read_file(self, path: str) -> str:
        return (Path(self.path) / path).read_text(encoding="utf-8")

    async def write_file(self, path: str, content: str) -> None:
        (Path(self.path) / path).write_text(content, encoding="utf-8")

    async def exec(self, command: str, *, timeout_seconds: int = 30) -> ExecResult:
        self.ran.append(command)
        proc = await asyncio.to_thread(
            subprocess.run,
            shlex.split(command),
            cwd=self.path,
            capture_output=True,
            text=True,
            timeout=timeout_seconds,
            check=False,
        )
        return ExecResult(exit_code=proc.returncode, stdout=proc.stdout, stderr=proc.stderr)


class _RealDispatch:
    """The real dispatcher and its checks, with a worker that writes each part's fix."""

    def __init__(self, ran: list[str]) -> None:
        self.ran = ran

    async def __call__(self, request: DispatchRequest) -> DispatchResult:
        ledger, _ = load_super_ledger(request.root)

        async def _worker(ctx: TicketExecutionContext) -> WorkerExecutionResult:
            for name, text in _FIXES[ctx.ticket.title].items():
                (ctx.worktree_path / name).write_text(text, encoding="utf-8")
            return WorkerExecutionResult(success=True, summary="fixed my part")

        dispatcher = SuperAgentDispatcher(
            repo_path=request.root,
            ledger=ledger,
            worker_fn=_worker,
            verify_command=_FOLDER_CHECK,
            sandbox_factory=lambda _cfg: _LocalSandbox(self.ran),
            auto_integrate=False,
            max_verification_retries=0,
        )
        batch = await dispatcher.run_until_idle(parent_input_id=request.parent_input_id)
        return {
            "ready_for_review": list(batch.ready_for_review_ids),
            "integrated": list(batch.integrated_ids),
            "blocked": list(batch.blocked_ids),
            "failed": list(batch.failed_ids),
        }


def _two_bug_repo(repo: Path) -> None:
    for name, text in _BUGGY.items():
        (repo / name).parent.mkdir(parents=True, exist_ok=True)
        (repo / name).write_text(text, encoding="utf-8")
    _git(repo, "add", "-A")
    _git(repo, "commit", "-m", "two bugs")


def _real_services(ran: list[str]) -> SwarmService:
    config = _config()
    threads = ThreadService(dispatch_fn=_RealDispatch(ran), config_loader=lambda: config)

    async def _goal_check(root: Path, base: str, patch: str) -> dict[str, Any]:
        result = await verify_patch_independently(
            repo_root=root,
            base_revision=base,
            patch=patch,
            ticket=Ticket(parent_input_id="goal", title="Whole goal", goal="check"),
            verify_command=_FOLDER_CHECK,
            sandbox_factory=lambda _cfg: _LocalSandbox(ran),
        )
        return {"status": "passed" if result.passed else "failed", "summary": result.summary}

    return SwarmService(
        threads,
        config_loader=lambda: config,
        poll_seconds=0.01,
        judge_policy=lambda _cfg: None,
        goal_check=_goal_check,
    )


@pytest.mark.parametrize("own_checks", [True, False])
def test_parts_whose_tests_fail_until_they_land_end_ready(repo: Path, own_checks: bool) -> None:
    """Each part's tests fail until that part lands; the folder's check fails for both parts."""
    _two_bug_repo(repo)
    ran: list[str] = []
    swarms = _real_services(ran)
    check = {
        "Fix slug": f"{sys.executable} -m unittest tests.test_text",
        "Fix cents": f"{sys.executable} -m unittest tests.test_money",
    }
    members = [
        {
            "title": title,
            "instructions": f"{title}.",
            "scope_globs": list(_FIXES[title]),
            "check_command": check[title] if own_checks else "",
        }
        for title in _FIXES
    ]

    async def scenario() -> dict[str, Any]:
        return await _run(swarms, repo, members)

    item = asyncio.run(scenario())
    assert item["state"] == "ready", item["detail"]
    assert item["check"]["status"] == "passed"
    assert item["detail"] == "All 2 parts merged and the whole-goal check passed."
    # Parts never ran the folder's whole check; only the swarm branch did, once.
    assert ran.count(_FOLDER_CHECK) == 1
    assert ran[-1] == _FOLDER_CHECK
    if own_checks:
        assert sorted(ran[:-1]) == sorted(check.values())
        assert {m["status"] for m in item["members"]} == {"ready"}
    else:
        assert ran == [_FOLDER_CHECK]
