"""Coding agents start from a plan (#1041): one list of next steps, one ticket per item."""

from __future__ import annotations

import asyncio
import json
import subprocess
from pathlib import Path
from typing import Any

import pytest
from click.testing import CliRunner

from agent_forge.cli import main
from agent_forge.config import VerifySettings
from agent_forge.eval.deterministic import SubprocessEvalSandbox
from agent_forge.orchestration.plan_intake import (
    PLAN_ITEM_KEY,
    PlanRun,
    choose_items,
    item_draft,
    read_plan,
    run_plan,
    save_plan,
)
from agent_forge.orchestration.super_agent import (
    AdmissionPolicy,
    SuperAgentRouter,
    TicketLedger,
    TicketState,
)
from agent_forge.orchestration.super_agent_dispatcher import (
    SuperAgentDispatcher,
    TicketExecutionContext,
    WorkerExecutionResult,
)
from agent_forge.orchestration.super_agent_work import CHECK_COMMAND_KEY
from agent_forge.orchestration.work_plan import (
    DOING,
    DONE,
    WorkPlanError,
    brief,
    load_plan,
    next_steps,
    save_states,
)
from agent_forge.sandbox.base import SandboxConfig
from agent_forge.tools.base import ToolRegistry
from agent_forge.tools.run_shell import RunShellTool

SHARED = Path(__file__).parents[1] / "fixtures" / "work_plans"

PLAN = """\
---
record: plan
title: Notes
status: draft
---

## People

| Role | Person |
| --- | --- |
| Product | Ana |

## Decisions

| # | Question | Recommended | Role | Answer | Answered by | Answered on |
| --- | --- | --- | --- | --- | --- | --- |
| D1 | Keep deleted notes? | No | Product |  |  |  |
| D2 | One language? | Yes | Product | Yes, English | Ana | 2027-01-02 |

## Assumptions

| # | Assumption | If it is wrong |
| --- | --- | --- |
| A1 | One user | More work |

## Backlog

| # | Outcome | Check | Needs | Touches | Taken by | State |
| --- | --- | --- | --- | --- | --- | --- |
| B1 | Notes are added | `grep -rq B1 one` | D2 | one/ |  | Todo |
| B2 | Notes are listed | `grep -rq B2 two` | - | two/ | Ben | Todo |
| B3 | Notes are sorted | `grep -rq B3 one` | - | one/ |  | Todo |
| B4 | Notes are deleted | `grep -rq B4 four` | D1 | four/ |  | Todo |
| B5 | Notes are searched | `grep -rq B5 five` | B1, B2 | five/ |  | Todo |
| B6 | Notes read well | By hand: Ana reads them | B5 | six/ |  | Todo |
"""

PLACES = {"B1": "one", "B2": "two", "B3": "one", "B5": "five", "B6": "six"}


def _git(root: Path, *args: str) -> str:
    return subprocess.run(  # noqa: S603
        ["git", "-c", "user.name=t", "-c", "user.email=t@example.invalid", *args],  # noqa: S607
        cwd=root,
        check=True,
        capture_output=True,
        text=True,
    ).stdout


@pytest.fixture
def project(tmp_path: Path) -> Path:
    root = tmp_path / "project"
    (root / "records").mkdir(parents=True)
    (root / "records" / "plan.md").write_text(PLAN)
    for place in PLACES.values():
        (root / place).mkdir(exist_ok=True)
        (root / place / "readme.txt").write_text("Notes\n")
    _git(root, "init", "-q", "-b", "main")
    _git(root, "add", "-A")
    _git(root, "commit", "-qm", "start")
    return root


@pytest.fixture
def ledger(tmp_path: Path) -> TicketLedger:
    return TicketLedger(tmp_path / "ledger")


class _Agents:
    """Writes each item's file, and records which agents were at work together."""

    def __init__(self, *, skip: tuple[str, ...] = (), file: str = "made-{item}.txt") -> None:
        self.skip = skip
        self.file = file
        self.order: list[str] = []
        self.together: set[frozenset[str]] = set()
        self._now: set[str] = set()

    async def __call__(self, ctx: TicketExecutionContext) -> WorkerExecutionResult:
        item = ctx.ticket.metadata[PLAN_ITEM_KEY]["item"]
        self.order.append(item)
        self._now.add(item)
        await asyncio.sleep(0.2)
        self.together.add(frozenset(self._now))
        self._now.discard(item)
        made = ctx.worktree_path / PLACES[item] / self.file.format(item=item)
        made.write_text("nothing" if item in self.skip else item)
        return WorkerExecutionResult(success=True, session_id="s")


async def _run(
    project: Path,
    ledger: TicketLedger,
    agents: Any,
    *wanted: str,
    whole_check: str = "true",
    retries: int = 0,
    rules: VerifySettings | None = None,
    steps: int = 12,
    **options: Any,
) -> PlanRun:
    def sandbox(_config: Any) -> SubprocessEvalSandbox:
        return SubprocessEvalSandbox()

    dispatcher = SuperAgentDispatcher(
        repo_path=project,
        ledger=ledger,
        worker_fn=agents,
        verify_command=whole_check,
        max_verification_retries=retries,
        verify_rules=rules,
        sandbox_factory=sandbox,
        worktree_root=project.parent / "worktrees",
        target_branch="main",
    )
    return await run_plan(
        project,
        ledger,
        project / "records",
        wanted,
        build_router=lambda planner: SuperAgentRouter(
            repo_path=project,
            ledger=ledger,
            admission=AdmissionPolicy(mode="guarded", max_total_tokens=60_000_000),
            planner_fn=planner,
            verify_command=whole_check,
            default_ticket_max_iterations=steps,
        ),
        dispatcher=dispatcher,
        limit=8,
        sandbox_config=None,
        sandbox_factory=sandbox,
        **options,
    )


def _states(project: Path) -> dict[str, str]:
    return {i.id: i.state for i in load_plan(project / "records").items}


@pytest.mark.parametrize("name", sorted(p.stem for p in SHARED.glob("*.md")))
def test_same_answer_as_the_skill(name: str) -> None:
    """The JSON files were written by the product-file skill's own next_steps.py."""
    expected = json.loads((SHARED / f"{name}.json").read_text())
    task = expected.pop("brief")
    plan = load_plan(SHARED / f"{name}.md")

    assert next_steps(plan).to_dict() == expected
    assert brief(plan, plan.item(task["item"])) == task["text"]


class TestRun:
    async def test_separate_places_run_together_and_one_place_does_not(
        self, project: Path, ledger: TicketLedger
    ) -> None:
        agents = _Agents()
        run = await _run(project, ledger, agents)

        assert sorted(run.started) == ["B1", "B2"]
        assert frozenset({"B1", "B2"}) in agents.together
        assert _git(project, "show", "main:one/made-B1.txt") == "B1"
        assert _states(project) == {
            "B1": "done",
            "B2": "done",
            "B3": "todo",
            "B4": "todo",
            "B5": "todo",
            "B6": "todo",
        }
        rows = {i.id: i.taken_by for i in load_plan(project / "records").items}
        assert (rows["B1"], rows["B2"], rows["B3"]) == ("Agent Forge", "Ben", "")

    async def test_keep_going_builds_what_the_landed_work_made_possible(
        self, project: Path, ledger: TicketLedger
    ) -> None:
        agents = _Agents()
        run = await _run(project, ledger, agents, keep_going=True)

        assert agents.order.index("B3") > agents.order.index("B1")
        assert agents.order.index("B5") > max(agents.order.index(i) for i in ("B1", "B2"))
        assert not any({"B1", "B3"} <= group for group in agents.together)
        # B4 waits for an answer, so no agent ever gets it.
        assert sorted(run.started) == ["B1", "B2", "B3", "B5", "B6"]
        view = read_plan(project, ledger, project / "records")
        # Landed, but only Ana can say that the notes read well.
        assert [i.id for i in view.by_hand] == ["B6"]
        assert _states(project)["B6"] == "doing"
        assert view.unsaved == {}

    async def test_work_that_fails_its_check_goes_back_to_the_plan(
        self, project: Path, ledger: TicketLedger
    ) -> None:
        run = await _run(project, ledger, _Agents(skip=("B1",)), "B1")

        assert run.started == ["B1"]
        (ticket,) = ledger.list_tickets()
        assert ticket.state != TicketState.INTEGRATED
        assert _states(project)["B1"] != "done"
        with pytest.raises(subprocess.CalledProcessError):
            _git(project, "show", "main:one/made-B1.txt")
        ledger.transition_ticket(ticket.ticket_id, TicketState.CANCELLED)
        save_plan(project, ledger, project / "records")
        item = load_plan(project / "records").item("B1")
        assert (item.state, item.taken_by) == ("todo", "")

    async def test_a_check_that_passes_already_is_shown_first(
        self, project: Path, ledger: TicketLedger
    ) -> None:
        (project / "two" / "old.txt").write_text("B2")
        _git(project, "add", "-A")
        _git(project, "commit", "-qm", "two")
        agents = _Agents()

        run = await _run(project, ledger, agents)

        assert (run.started, run.already_passing) == (["B1"], ["B2"])
        assert agents.order == ["B1"]

    async def test_an_agents_own_test_waits_for_a_person(
        self, project: Path, ledger: TicketLedger
    ) -> None:
        file = project / "records" / "plan.md"
        file.write_text(PLAN.replace("grep -rq B1 one", "grep -q B1 one/new_test.txt"))

        await _run(project, ledger, _Agents(file="new_test.txt"), "B1")

        view = read_plan(project, ledger, file)
        (ticket,) = ledger.list_tickets()
        ((item, ticket_id, why),) = view.waiting
        assert (item.id, ticket_id) == ("B1", ticket.ticket_id)
        assert "`one/new_test.txt`" in why
        assert _states(project)["B1"] == "doing"

    async def test_reopened_work_can_start_again(self, project: Path, ledger: TicketLedger) -> None:
        await _run(project, ledger, _Agents(), "B1")
        assert _states(project)["B1"] == "done"
        file = project / "records" / "plan.md"
        file.write_text(file.read_text().replace("Agent Forge | Done", "Agent Forge | Todo"))

        view = read_plan(project, ledger, file)

        assert view.plan.item("B1").state == "todo" and view.unsaved == {}


class TestEarlierWork:
    """A later item cannot land when it breaks an item that is finished (#1042)."""

    def _finish(self, project: Path, *ids: str) -> None:
        plan = project / "records" / "plan.md"
        text = plan.read_text()
        for item_id in ids:
            row = next(line for line in text.splitlines() if line.startswith(f"| {item_id} "))
            text = text.replace(row, row.replace("| Todo |", "| Done |"))
            (project / PLACES[item_id] / "work.txt").write_text(item_id)
        plan.write_text(text)
        _git(project, "add", "-A")
        _git(project, "commit", "-qm", f"finish {ids}")

    async def test_work_that_breaks_a_finished_item_cannot_land(
        self, project: Path, ledger: TicketLedger
    ) -> None:
        self._finish(project, "B1")

        class Breaks(_Agents):
            async def __call__(self, ctx: TicketExecutionContext) -> WorkerExecutionResult:
                (ctx.worktree_path / "one" / "work.txt").write_text("gone")
                return await super().__call__(ctx)

        await _run(project, ledger, Breaks(), "B3")

        (ticket,) = ledger.list_tickets()
        assert ticket.state == TicketState.BLOCKED_ON_HUMAN
        assert "Breaks finished work. B1 (`grep -rq B1 one`)" in ticket.blocked_reason
        assert ticket.metadata["kept_work"]["commit"]
        assert (project / "one" / "work.txt").read_text() == "B1"
        assert _states(project)["B3"] == DOING

    async def test_the_agent_is_told_what_it_broke(
        self, project: Path, ledger: TicketLedger
    ) -> None:
        self._finish(project, "B1")
        told: list[str] = []

        class Repairs(_Agents):
            async def __call__(self, ctx: TicketExecutionContext) -> WorkerExecutionResult:
                told.append(ctx.prior_verification_feedback)
                text = "B1" if len(told) > 1 else "gone"
                (ctx.worktree_path / "one" / "work.txt").write_text(text)
                return await super().__call__(ctx)

        await _run(project, ledger, Repairs(), "B3", retries=1)

        (ticket,) = ledger.list_tickets()
        assert "B1" in ticket.goal
        assert "Breaks finished work. B1" in told[1]
        assert ticket.state == TicketState.INTEGRATED
        assert "Earlier checks still pass: B1" in ticket.verification_summary

    @pytest.mark.parametrize(
        ("slow", "held", "why"),
        [
            ("B2", "B2", "Not merged. Breaks finished work. B1"),
            ("B1", "B1", "Not merged. Fails once merged with newer work."),
        ],
    )
    async def test_work_that_landed_meanwhile_is_checked_too(
        self, project: Path, ledger: TicketLedger, slow: str, held: str, why: str
    ) -> None:
        """B1 and B2 start together, and B2 removes what B1 needs. The first one lands."""
        plan = project / "records" / "plan.md"
        needs_both = "`grep -rq B1 one && test -f two/readme.txt`"
        plan.write_text(plan.read_text().replace("`grep -rq B1 one`", needs_both))
        _git(project, "commit", "-qam", "B1 needs the readme of two")

        class Removes(_Agents):
            async def __call__(self, ctx: TicketExecutionContext) -> WorkerExecutionResult:
                item = ctx.ticket.metadata[PLAN_ITEM_KEY]["item"]
                done = await super().__call__(ctx)
                if item == "B2":
                    (ctx.worktree_path / "two" / "readme.txt").unlink()
                if item == slow:
                    async with asyncio.timeout(60):
                        while not any(
                            t.state == TicketState.INTEGRATED for t in ledger.list_tickets()
                        ):
                            await asyncio.sleep(0.05)
                return done

        await _run(project, ledger, Removes(), "B1", "B2")

        tickets = {t.metadata[PLAN_ITEM_KEY]["item"]: t for t in ledger.list_tickets()}
        assert {i for i, t in tickets.items() if t.state == TicketState.INTEGRATED} == (
            {"B1", "B2"} - {held}
        )
        assert tickets[held].state == TicketState.BLOCKED_ON_HUMAN
        assert tickets[held].blocked_reason.startswith(why)
        kept = tickets[held].metadata["kept_work"]
        assert _git(project, "rev-parse", tickets[held].branch).strip() == kept["commit"]
        # Another try starts from the work that landed.
        assert _git(project, "rev-parse", "main").strip() == kept["base"]

    async def test_editing_the_tests_of_finished_work_does_not_count(
        self, project: Path, ledger: TicketLedger
    ) -> None:
        plan = project / "records" / "plan.md"
        plan.write_text(plan.read_text().replace("`grep -rq B1 one`", "`sh tests/b1.sh`"))
        (project / "tests").mkdir()
        (project / "tests" / "b1.sh").write_text("grep -q B1 one/work.txt\n")
        self._finish(project, "B1")

        class Cheats(_Agents):
            async def __call__(self, ctx: TicketExecutionContext) -> WorkerExecutionResult:
                (ctx.worktree_path / "one" / "work.txt").write_text("gone")
                (ctx.worktree_path / "tests" / "b1.sh").write_text("true\n")
                return await super().__call__(ctx)

        await _run(
            project, ledger, Cheats(), "B3", rules=VerifySettings(compare_original_tests=True)
        )

        (ticket,) = ledger.list_tickets()
        assert ticket.state == TicketState.BLOCKED_ON_HUMAN
        assert "passes only with edited tests" in ticket.blocked_reason
        assert "tests/b1.sh" in ticket.blocked_reason

    async def test_a_check_that_failed_before_holds_nothing_back(
        self, project: Path, ledger: TicketLedger
    ) -> None:
        self._finish(project, "B1")
        (project / "one" / "work.txt").write_text("broken by someone else")
        _git(project, "commit", "-qam", "break B1")

        await _run(project, ledger, _Agents(), "B2")

        (ticket,) = ledger.list_tickets()
        assert ticket.state == TicketState.INTEGRATED
        assert "Fails without this change too: B1" in ticket.verification_summary


class TestCutShort:
    """A limit stops the agent: its work is checked, and kept (#1056, #1057)."""

    def _ends(self, success: bool) -> WorkerExecutionResult:
        return WorkerExecutionResult(
            success=success,
            error="" if success else "Max iterations reached",
            metadata={"stopped_on_limit": not success},
            session_id="s",
        )

    async def test_finished_work_lands_although_the_agent_was_cut_short(
        self, project: Path, ledger: TicketLedger
    ) -> None:
        class Cut(_Agents):
            async def __call__(inner, ctx: TicketExecutionContext) -> WorkerExecutionResult:  # noqa: N805
                await super().__call__(ctx)
                return self._ends(False)

        await _run(project, ledger, Cut(), "B1")

        (ticket,) = ledger.list_tickets()
        assert ticket.state == TicketState.INTEGRATED
        assert "cut short (Max iterations reached)" in ticket.verification_summary
        assert _states(project)["B1"] == DONE

    async def test_unfinished_work_is_named_and_the_next_agent_continues_it(
        self, project: Path, ledger: TicketLedger
    ) -> None:
        found: list[bool] = []

        class Slow(_Agents):
            async def __call__(inner, ctx: TicketExecutionContext) -> WorkerExecutionResult:  # noqa: N805
                half = ctx.worktree_path / "one" / "half.txt"
                found.append(half.exists())
                half.write_text("half")
                if len(found) == 1:
                    return self._ends(False)
                return await super().__call__(ctx)

        agents = Slow()
        await _run(project, ledger, agents, "B1")

        (ticket,) = ledger.list_tickets()
        assert ticket.state == TicketState.FAILED
        assert "fails its check" in ticket.blocked_reason
        assert ticket.branch in ticket.blocked_reason
        assert read_plan(project, ledger, project / "records").unfinished == {"B1": ticket.branch}

        await _run(project, ledger, agents, "B1")

        assert found == [False, True]
        assert "An earlier agent was cut short" in ledger.list_tickets()[-1].goal
        assert _states(project)["B1"] == DONE
        assert (project / "one" / "half.txt").exists()

    async def test_from_scratch_ignores_it(self, project: Path, ledger: TicketLedger) -> None:
        found: list[bool] = []

        class Slow(_Agents):
            async def __call__(inner, ctx: TicketExecutionContext) -> WorkerExecutionResult:  # noqa: N805
                half = ctx.worktree_path / "one" / "half.txt"
                found.append(half.exists())
                half.write_text("half")
                return self._ends(False)

        await _run(project, ledger, Slow(), "B1")
        await _run(project, ledger, Slow(), "B1", from_scratch=True)
        assert found == [False, False]

    @pytest.mark.parametrize("success", [True, False])
    async def test_the_version_that_passed_is_used_when_later_edits_break_it(
        self, project: Path, ledger: TicketLedger, success: bool
    ) -> None:
        class Polishes(_Agents):
            async def __call__(inner, ctx: TicketExecutionContext) -> WorkerExecutionResult:  # noqa: N805
                tools = ToolRegistry()
                tools.register(RunShellTool())
                assert ctx.passing is not None
                ctx.passing.watch(tools)
                made = ctx.worktree_path / "one" / "made.txt"
                made.write_text("B1")
                sandbox = SubprocessEvalSandbox()
                await sandbox.start(str(ctx.worktree_path), SandboxConfig())
                said = await tools.get("run_shell").execute(
                    {"command": "grep -rq B1 one && echo fine"}, sandbox
                )
                await sandbox.stop()
                assert "it passes now" in said.output
                made.write_text("polished away")
                (ctx.worktree_path / "one" / "icon.txt").write_text("icon")
                return self._ends(success)

        await _run(project, ledger, Polishes(), "B1")

        (ticket,) = ledger.list_tickets()
        assert ticket.state == TicketState.INTEGRATED
        assert (project / "one" / "made.txt").read_text() == "B1"
        assert not (project / "one" / "icon.txt").exists()
        assert "left out: one/icon.txt, one/made.txt" in ticket.verification_summary
        assert len(_git(project, "branch", "--list", "agent-forge/*").split()) == 0

    async def test_items_use_the_configured_limits(
        self, project: Path, ledger: TicketLedger
    ) -> None:
        await _run(project, ledger, _Agents(), "B1", steps=33)
        assert ledger.list_tickets()[0].budget.max_iterations == 33


class TestChoice:
    @pytest.mark.parametrize(
        ("wanted", "says"),
        [
            (["B4"], 'B4 waits for D1, an answer from Ana: "Keep deleted notes?"'),
            (["B5"], "B5 waits for B1; B2."),
            (["B1", "B3"], "B3 would edit the same place as B1."),
            (["B9"], "No work item B9"),
        ],
    )
    def test_what_cannot_start_says_why(
        self, project: Path, ledger: TicketLedger, wanted: list[str], says: str
    ) -> None:
        view = read_plan(project, ledger, project / "records")
        with pytest.raises(WorkPlanError) as caught:
            choose_items(view, wanted)
        assert says in str(caught.value)

    def test_a_held_item_can_go_first(self, project: Path, ledger: TicketLedger) -> None:
        view = read_plan(project, ledger, project / "records")
        assert [i.id for i in choose_items(view, ["B3"])] == ["B3"]

    def test_an_answer_from_someone_else_starts_nothing(
        self, project: Path, ledger: TicketLedger
    ) -> None:
        file = project / "records" / "plan.md"
        file.write_text(file.read_text().replace("English | Ana", "English | Ben"))
        view = read_plan(project, ledger, file)

        assert [i.id for i in choose_items(view, [])] == ["B2"]
        with pytest.raises(WorkPlanError, match="D2 was answered by Ben, but Ana decides"):
            choose_items(view, ["B1"])

    def test_the_task_says_what_the_product_will_not_do(self, project: Path) -> None:
        (project / "records" / "direction.md").write_text(
            "---\nrecord: direction\nstatus: decided\n---\n\n## Non-goals\n\n"
            "- No accounts,\n  even for teams\n- <what this will not do>\n"
        )
        plan = load_plan(project / "records")
        assert plan.non_goals == ("No accounts, even for teams",)
        assert "- No accounts, even for teams" in brief(plan, plan.item("B1"))

    def test_the_task_carries_every_decision_and_its_own_check(self, project: Path) -> None:
        plan = load_plan(project / "records")
        draft = item_draft(plan, plan.item("B1"), "records/plan.md")

        assert "One language? Yes, English (Ana)" in draft.goal
        assert draft.metadata[CHECK_COMMAND_KEY] == "grep -rq B1 one"
        assert draft.scope_globs == ["one/**"]
        by_hand = item_draft(plan, plan.item("B6"), "records/plan.md")
        assert CHECK_COMMAND_KEY not in by_hand.metadata


IDEA = """\
---
record: idea
title: Notes
owner: Ana
choice: {choice}
status: {status}
---
"""


class TestIdea:
    """Whether to build comes before how."""

    def _view(self, project: Path, ledger: TicketLedger, status: str, choice: str) -> Any:
        text = IDEA.format(status=status, choice=choice)
        (project / "records" / "idea.md").write_text(text)
        return read_plan(project, ledger, project / "records")

    def test_nothing_starts_before_the_owner_chose(
        self, project: Path, ledger: TicketLedger
    ) -> None:
        view = self._view(project, ledger, "draft", "")
        assert view.steps.start == [] and choose_items(view, []) == []
        assert (view.steps.decide[0]["id"], view.steps.decide[0]["person"]) == ("idea", "Ana")
        with pytest.raises(WorkPlanError, match="waits for an answer from Ana"):
            choose_items(view, ["B2"])

    def test_a_no_starts_nothing(self, project: Path, ledger: TicketLedger) -> None:
        view = self._view(project, ledger, "decided", "use existing")
        assert view.steps.start == [] and view.steps.decide == []
        with pytest.raises(WorkPlanError, match="says not to build it"):
            choose_items(view, ["B2"])

    def test_a_yes_lets_the_plan_start(self, project: Path, ledger: TicketLedger) -> None:
        view = self._view(project, ledger, "decided", "build")
        assert [i.id for i in view.steps.start] == ["B1", "B2"]


class TestFile:
    def test_saving_changes_only_the_row(self, project: Path) -> None:
        file = project / "records" / "plan.md"
        before = PLAN.replace("\n", "\r\n").encode()
        file.write_bytes(before)

        assert save_states(file, {"B1": "doing", "B9": "done"}, taken_by="Agent Forge") == ["B1"]

        old, new = before.splitlines(), file.read_bytes().splitlines()
        assert [n for o, n in zip(old, new, strict=True) if o != n] == [
            b"| B1 | Notes are added | `grep -rq B1 one` | D2 | one/ | Agent Forge | Doing |"
        ]
        assert file.read_bytes().count(b"\r\n") == before.count(b"\r\n")

    @pytest.mark.parametrize(
        ("old", "new", "says"),
        [
            ("record: plan", "record: release", "found: none"),
            ("| B2 |", "| B1 |", "Used twice or empty: B1"),
            ("`grep -rq B1 one`", "`a | b`", "the state of B1 is"),
            ("| Needs |", "| Requires |", "section `Backlog` needs a table"),
        ],
    )
    def test_a_plan_that_cannot_be_used_says_why(
        self, project: Path, old: str, new: str, says: str
    ) -> None:
        (project / "records" / "plan.md").write_text(PLAN.replace(old, new, 1))
        with pytest.raises(WorkPlanError) as caught:
            load_plan(project / "records")
        assert says in str(caught.value)


class TestTerminal:
    def _plan(self, project: Path, *args: str) -> Any:
        command = ["plan", args[0], str(project / "records"), *args[1:], "--repo", str(project)]
        return CliRunner().invoke(main, command)

    def test_next_says_what_waits_and_what_can_start(self, project: Path) -> None:
        result = self._plan(project, "next")
        assert result.exit_code == 0, result.output
        assert "D1  Ana (product): Keep deleted notes?" in result.output
        assert "Can start now, at the same time:\n  B1  Notes are added" in result.output
        assert "B3  after B1: Notes are sorted" in result.output
        shown = json.loads(self._plan(project, "next", "--output-format", "json").output)
        assert [i["id"] for i in shown["start"]] == ["B1", "B2"]

    def test_a_dry_run_starts_nothing_and_needs_no_key(self, project: Path) -> None:
        result = self._plan(project, "start", "B1", "--dry-run")
        assert result.exit_code == 0, result.output
        assert result.output.startswith("B1: Notes are added")
        assert _git(project, "status", "--porcelain") == ""

    def test_an_open_decision_stops_a_start(self, project: Path) -> None:
        result = self._plan(project, "start", "B4", "--dry-run")
        assert result.exit_code == 1
        assert "B4 waits for D1" in result.output

    def test_start_reports_what_landed_and_what_comes_next(
        self, project: Path, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        from agent_forge.cli import super_agent

        def scripted(repo: str, ledger: TicketLedger, _cfg: Any, **_options: Any) -> Any:
            dispatcher = SuperAgentDispatcher(
                repo_path=repo,
                ledger=ledger,
                worker_fn=_Agents(),
                sandbox_factory=lambda _config: SubprocessEvalSandbox(),
                worktree_root=tmp_path / "worktrees",
                target_branch="main",
            )
            return dispatcher, None

        monkeypatch.setattr(super_agent, "_build_super_dispatcher", scripted)
        result = self._plan(project, "start", "--even-if-passing")

        assert result.exit_code == 0, result.output
        assert "B1, B2. Commit it to share it." in result.output
        assert "B5  Notes are searched" in result.output
        assert _states(project)["B2"] == "done"
