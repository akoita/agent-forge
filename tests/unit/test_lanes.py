"""Risk lanes route tickets by path and label, and gate landing on the real change (#841)."""

from __future__ import annotations

import os
import subprocess
from typing import TYPE_CHECKING, Any

import pytest

from agent_forge.config import ForgeConfig
from agent_forge.orchestration import (
    SuperAgentDispatcher,
    SuperAgentRouter,
    Ticket,
    TicketDraft,
    TicketExecutionContext,
    TicketLedger,
    TicketState,
    TicketVerificationResult,
    WorkerExecutionResult,
)
from agent_forge.orchestration.lanes import (
    ALWAYS_HUMAN,
    LANE_KEY,
    LanePolicy,
    LanePolicyError,
    glob_matches,
    lane_policy_for,
)
from agent_forge.orchestration.super_agent import AdmissionPolicy
from agent_forge.orchestration.super_agent_store import build_super_router

if TYPE_CHECKING:
    from pathlib import Path

CUSTOM = """
default_lane = "fast"

[lanes.long]
max_iterations = 60

[[rules]]
lane = "unattended"
paths = ["docs/**"]
reason = "documentation"

[[rules]]
lane = "long"
labels = ["epic"]
"""


@pytest.mark.parametrize(
    ("pattern", "path", "expected"),
    [
        ("**/migrations/**", "migrations/001.sql", True),
        ("**/migrations/**", "app/db/migrations/001.py", True),
        ("**/migrations/**", "app/db/migrations/**", True),
        ("**/package.json", "package.json", True),
        ("**/package.json", "apps/web/package.json", True),
        ("docs/*", "docs/a/b.md", False),
        ("docs/**", "./docs/a/b.md", True),
        ("**/auth.*", "src/author.py", False),
    ],
)
def test_glob_matches(pattern: str, path: str, expected: bool) -> None:
    assert glob_matches(pattern, path) is expected


class TestChoose:
    @pytest.mark.parametrize(
        ("paths", "labels", "lane"),
        [
            (["docs/guide.md"], [], "unattended"),
            (["src/app.py"], [], "fast"),
            (["src/app.py"], ["Epic"], "long"),
            (["db/migrations/002_add.py"], [], ALWAYS_HUMAN),
            (["src/auth/session.py"], [], ALWAYS_HUMAN),
            (["services/billing/invoice.py"], [], ALWAYS_HUMAN),
            (["pyproject.toml"], [], ALWAYS_HUMAN),
            ([".github/workflows/ci.yml"], [], ALWAYS_HUMAN),
            # The strictest lane wins.
            (["docs/guide.md", "uv.lock"], ["epic"], ALWAYS_HUMAN),
            (["docs/guide.md"], ["epic"], "long"),
            # A scope of everything says nothing about paths.
            (["**"], [], "fast"),
        ],
    )
    def test_fixtures_route_each_lane(self, paths: list[str], labels: list[str], lane: str) -> None:
        policy = LanePolicy.from_toml(CUSTOM)
        assert policy.choose(paths, labels).lane.name == lane

    def test_reasons_name_the_rule_and_path(self) -> None:
        choice = LanePolicy().choose(["src/app.py", "package.json"])
        assert choice.lane.name == ALWAYS_HUMAN
        assert choice.reasons == ("dependency changes: package.json",)

    def test_file_lanes_override_built_in_ones(self) -> None:
        policy = LanePolicy.from_toml(CUSTOM)
        assert policy.lanes["long"].max_iterations == 60
        assert policy.lanes["long"].admission == "guarded"

    def test_default_rules_can_be_dropped(self) -> None:
        policy = LanePolicy.from_toml("default_rules = false\n")
        assert policy.choose(["pyproject.toml"]).lane.name == "fast"

    @pytest.mark.parametrize(
        ("text", "message"),
        [
            ("[[rules]]\nlane = 'nope'\npaths = ['x']\n", "not defined"),
            ("[[rules]]\nlane = 'fast'\n", "paths or labels"),
            ("default_lane = 'nope'\n", "default_lane"),
            ("[lanes.x]\nadmission = 'auto'\nlanding = 'sometimes'\n", "landing"),
            ("[lanes.long]\nmax_iterations = 0\n", "positive"),
            ("not toml [", "valid TOML"),
        ],
    )
    def test_invalid_files_are_refused(self, text: str, message: str) -> None:
        with pytest.raises(LanePolicyError, match=message):
            LanePolicy.from_toml(text)

    def test_strict_lane_ignores_auto_approved_strict_mutation(self) -> None:
        base = AdmissionPolicy(auto_approve_categories=("strict_mutation", "high_risk"))
        strict = LanePolicy().admission_for(LanePolicy().lanes[ALWAYS_HUMAN], base)
        assert strict.mode == "strict"
        assert strict.auto_approved == frozenset({"high_risk"})


class TestPolicyFor:
    def test_file_turns_lanes_on(self, tmp_path: Path) -> None:
        assert lane_policy_for(tmp_path, enabled=False) is None
        assert lane_policy_for(tmp_path, enabled=True) is not None
        (tmp_path / ".agent-forge").mkdir()
        (tmp_path / ".agent-forge" / "lanes.toml").write_text(CUSTOM, encoding="utf-8")
        policy = lane_policy_for(tmp_path, enabled=False)
        assert policy is not None
        assert policy.lanes["long"].max_iterations == 60

    def test_router_reads_the_setting(self, tmp_path: Path) -> None:
        cfg = ForgeConfig()
        assert build_super_router(tmp_path, TicketLedger(), config=cfg).lanes is None
        cfg.super_agent.risk_lanes = True
        assert build_super_router(tmp_path, TicketLedger(), config=cfg).lanes is not None


def _planner(*drafts: TicketDraft) -> Any:
    async def _plan(*_args: Any) -> list[TicketDraft]:
        return list(drafts)

    return _plan


class TestAdmission:
    async def test_lanes_set_admission_and_budget(self, tmp_path: Path) -> None:
        router = SuperAgentRouter(
            repo_path=tmp_path,
            ledger=TicketLedger(),
            admission=AdmissionPolicy(mode="auto"),
            lanes=LanePolicy.from_toml(CUSTOM),
            planner_fn=_planner(
                TicketDraft(title="Docs", goal="Edit docs", scope_globs=["docs/a.md"]),
                TicketDraft(title="Migrate", goal="Add column", scope_globs=["db/migrations/3.py"]),
                TicketDraft(title="Big", goal="Rework the parser", scope_globs=["src/parse.py"]),
            ),
        )
        route = await router.route_input("work", metadata={"labels": ["epic"]})

        docs, migrate, big = route.tickets
        # The epic label sends every ticket to at least the long lane.
        assert docs.metadata[LANE_KEY]["name"] == "long"
        assert migrate.metadata[LANE_KEY]["name"] == ALWAYS_HUMAN
        assert migrate.state == TicketState.BLOCKED_ON_HUMAN
        assert migrate.metadata["admission_category"] == "strict_mutation"
        assert big.state == TicketState.ADMITTED
        assert big.budget.max_iterations == 60

    async def test_without_lanes_nothing_changes(self, tmp_path: Path) -> None:
        router = SuperAgentRouter(
            repo_path=tmp_path,
            ledger=TicketLedger(),
            admission=AdmissionPolicy(mode="auto"),
            planner_fn=_planner(
                TicketDraft(title="Migrate", goal="Add column", scope_globs=["db/migrations/3.py"])
            ),
        )
        (ticket,) = (await router.route_input("work")).tickets
        assert ticket.state == TicketState.ADMITTED
        assert LANE_KEY not in ticket.metadata


def _git(cwd: Path, *args: str) -> str:
    env = {
        "PATH": os.environ.get("PATH", os.defpath),
        "GIT_CONFIG_NOSYSTEM": "1",
        "GIT_CONFIG_GLOBAL": os.devnull,
    }
    proc = subprocess.run(  # noqa: S603
        ["git", *args],  # noqa: S607
        cwd=cwd,
        env=env,
        capture_output=True,
        text=True,
        check=True,
    )
    return proc.stdout.strip()


def _init_repo(path: Path) -> Path:
    path.mkdir(parents=True)
    _git(path, "init", "-b", "main")
    _git(path, "config", "user.name", "Test User")
    _git(path, "config", "user.email", "test@example.com")
    (path / "README.md").write_text("hello\n", encoding="utf-8")
    (path / "pyproject.toml").write_text("[project]\nname = 'x'\n", encoding="utf-8")
    _git(path, "add", ".")
    _git(path, "commit", "-m", "initial")
    return path


async def _passes(_t: Ticket, _d: Path, _p: str, _b: str) -> TicketVerificationResult:
    return TicketVerificationResult(passed=True, summary="ok", reason="verified")


class TestLanding:
    async def test_a_ruled_path_the_plan_missed_waits_for_a_person(self, tmp_path: Path) -> None:
        repo = _init_repo(tmp_path / "repo")
        ledger = TicketLedger(tmp_path / "ledger")
        lanes = LanePolicy.from_toml(CUSTOM)
        router = SuperAgentRouter(
            repo_path=repo,
            ledger=ledger,
            admission=AdmissionPolicy(mode="auto"),
            lanes=lanes,
            planner_fn=_planner(
                TicketDraft(title="Docs", goal="Edit the readme", scope_globs=["docs/x.md"])
            ),
        )
        (ticket_id,) = (await router.route_input("docs")).admitted_ids
        assert ledger.get_ticket(ticket_id).metadata[LANE_KEY]["name"] == "unattended"

        async def _worker(ctx: TicketExecutionContext) -> WorkerExecutionResult:
            (ctx.worktree_path / "pyproject.toml").write_text("[project]\nname = 'y'\n")
            return WorkerExecutionResult(success=True, summary="done")

        dispatcher = SuperAgentDispatcher(
            repo_path=repo,
            ledger=ledger,
            worker_fn=_worker,
            verifier_fn=_passes,
            worktree_root=tmp_path / "wts",
            lanes=lanes,
        )
        batch = await dispatcher.run_until_idle()

        ticket = ledger.get_ticket(ticket_id)
        assert batch.integrated_ids == ()
        assert ticket.state == TicketState.READY_FOR_REVIEW
        assert ticket.metadata[LANE_KEY] == {
            "name": ALWAYS_HUMAN,
            "reasons": ["dependency changes: pyproject.toml"],
        }
        (item,) = ledger.list_inbox(unresolved_only=True)
        assert item.kind == "review_bundle"
        assert item.ticket_ids == [ticket_id]
        assert "name = 'x'" in (repo / "pyproject.toml").read_text()

        # Another automatic pass neither lands it nor asks twice.
        assert await dispatcher.integrate_ready_tickets() == []
        assert len(ledger.list_inbox(unresolved_only=True)) == 1

        # A person names it, and it lands.
        outcomes = await dispatcher.integrate_ready_tickets(ticket_ids=[ticket_id])
        assert [o.ticket.state for o in outcomes] == [TicketState.INTEGRATED]
        assert "name = 'y'" in (repo / "pyproject.toml").read_text()

    async def test_an_unattended_change_lands_alone(self, tmp_path: Path) -> None:
        repo = _init_repo(tmp_path / "repo")
        ledger = TicketLedger(tmp_path / "ledger")
        lanes = LanePolicy.from_toml(CUSTOM)
        router = SuperAgentRouter(
            repo_path=repo,
            ledger=ledger,
            admission=AdmissionPolicy(mode="auto"),
            lanes=lanes,
            planner_fn=_planner(
                TicketDraft(title="Docs", goal="Add docs", scope_globs=["docs/**"])
            ),
        )
        (ticket_id,) = (await router.route_input("docs")).admitted_ids

        async def _worker(ctx: TicketExecutionContext) -> WorkerExecutionResult:
            (ctx.worktree_path / "docs").mkdir()
            (ctx.worktree_path / "docs" / "a.md").write_text("# A\n")
            return WorkerExecutionResult(success=True, summary="done")

        dispatcher = SuperAgentDispatcher(
            repo_path=repo,
            ledger=ledger,
            worker_fn=_worker,
            verifier_fn=_passes,
            worktree_root=tmp_path / "wts",
            lanes=lanes,
        )
        batch = await dispatcher.run_until_idle()

        assert batch.integrated_ids == (ticket_id,)
        assert (repo / "docs" / "a.md").is_file()
