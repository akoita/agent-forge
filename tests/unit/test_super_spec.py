"""Every ticket of a Super-Agent input is held to the approved spec (#837)."""

from __future__ import annotations

import json
import subprocess
from typing import TYPE_CHECKING, Any

import pytest
from click.testing import CliRunner

from agent_forge.agent.frozen_spec import SpecError, load_frozen_spec
from agent_forge.cli import main
from agent_forge.eval.deterministic import SubprocessEvalSandbox
from agent_forge.orchestration import (
    SuperAgentDispatcher,
    SuperAgentRouter,
    TicketDraft,
    TicketExecutionContext,
    TicketKind,
    TicketLedger,
    TicketState,
    WorkerExecutionResult,
)
from agent_forge.orchestration.super_agent_work import CHECK_COMMAND_KEY, _format_ticket_prompt
from agent_forge.orchestration.super_planner import (
    PLANNER_RESPONSE_SCHEMA,
    SPLIT_MERGED_KEY,
    LLMTicketPlanner,
    PlannerOutputError,
    parse_planner_output,
    planner_response_schema,
)
from agent_forge.orchestration.super_spec import SPEC_KEY, report_spec, ticket_spec
from agent_forge.testing import ScriptedModel, reply
from tests.unit.test_frozen_spec import git, write_spec

if TYPE_CHECKING:
    from collections.abc import Awaitable, Callable
    from pathlib import Path

    from agent_forge.agent.frozen_spec import FrozenSpec

FILES = {"a.txt": "0\n", "b.txt": "0\n", "keep.txt": "same\n"}
CHECKS = {
    "tests/a.sh": "grep -q 1 a.txt\n",
    "tests/b.sh": "grep -q 1 b.txt\n",
    "tests/keep.sh": "grep -q same keep.txt\n",
}
ROWS = """| A1 | a is 1 | `sh tests/a.sh` | Fails |
| A2 | b is 1 | `sh tests/b.sh` | Fails |
| A3 | keep.txt is unchanged | `sh tests/keep.sh` | Passes |
| A4 | The page reads well | By hand: the owner opens it | Fails |"""


@pytest.fixture
def repo(tmp_path: Path) -> Path:
    """A committed project with two things to fix and one that must stay."""
    folder = tmp_path / "repo"
    (folder / "tests").mkdir(parents=True)
    for name, content in {**FILES, **CHECKS}.items():
        (folder / name).write_text(content)
    git(folder, "init", "-q", "-b", "main")
    git(folder, "config", "user.name", "Test")
    git(folder, "config", "user.email", "test@example.com")
    git(folder, "add", "--all")
    git(folder, "commit", "-qm", "start")
    return folder


@pytest.fixture
def spec(repo: Path) -> FrozenSpec:
    return load_frozen_spec(write_spec(repo, checks=ROWS, files=tuple(CHECKS)), repo)


def ticket(name: str, checks: list[str], **extra: Any) -> dict[str, Any]:
    """One ticket of a model's plan."""
    return {
        "title": f"Fix {name}",
        "goal": f"Put 1 in {name}.txt",
        "kind": "fix",
        "depends_on": [],
        "scope_globs": [f"{name}.txt"],
        "check_command": "",
        "risk": "low",
        "requires_external_action": False,
        "spec_checks": checks,
        **extra,
    }


TWO = [ticket("a", ["A1"]), ticket("b", ["A2"])]


class Run:
    """Route one request with a scripted plan, then work on its tickets."""

    def __init__(self, tmp_path: Path, repo: Path, spec: FrozenSpec) -> None:
        self.repo, self.spec, self.tmp_path = repo, spec, tmp_path
        self.ledger = TicketLedger(tmp_path / "ledger")
        self.model: ScriptedModel | None = None
        self.prompts: dict[str, str] = {}
        self.batch: Any = None

    async def route(self, plan: list[dict[str, Any]], verify_command: str = "") -> list[Any]:
        self.model = ScriptedModel([reply(json.dumps({"tickets": plan}))])
        planner = LLMTicketPlanner(lambda: self.model, "scripted")  # type: ignore[arg-type,return-value]
        router = SuperAgentRouter(
            repo_path=self.repo,
            ledger=self.ledger,
            planner_fn=planner,
            verify_command=verify_command,
        )
        routed = await router.route_input("Fix a and b", spec=self.spec)
        self.input_id = routed.project_input.input_id
        return self.tickets()

    def tickets(self) -> list[Any]:
        return self.ledger.list_tickets(parent_input_id=self.input_id)

    async def work(
        self,
        extra: Callable[[TicketExecutionContext], None] = lambda _ctx: None,
        *,
        verify_command: str = "",
    ) -> list[Any]:
        async def _worker(ctx: TicketExecutionContext) -> WorkerExecutionResult:
            self.prompts[ctx.ticket.title] = _format_ticket_prompt(ctx)
            for name in ("a", "b"):
                if f"{name}.txt" in ctx.ticket.goal:
                    (ctx.worktree_path / f"{name}.txt").write_text("1\n")
            extra(ctx)
            return WorkerExecutionResult(success=True, summary="done")

        dispatcher = SuperAgentDispatcher(
            repo_path=self.repo,
            ledger=self.ledger,
            worker_fn=_worker,
            verify_command=verify_command,
            sandbox_factory=lambda _cfg: SubprocessEvalSandbox(),
            worktree_root=self.tmp_path / "wts",
            max_verification_retries=0,
        )
        self.batch = await dispatcher.run_until_idle(parent_input_id=self.input_id)
        return self.tickets()

    def report(self) -> dict[str, Any]:
        found = report_spec(self.ledger, self.input_id)
        assert found is not None
        return found


@pytest.fixture
def run(tmp_path: Path, repo: Path, spec: FrozenSpec) -> Run:
    return Run(tmp_path, repo, spec)


async def test_two_tickets_follow_the_spec_and_the_ledger_says_so(run: Run) -> None:
    await run.route(TWO)
    tickets = await run.work()

    assert [t.state for t in tickets] == [TicketState.INTEGRATED] * 2
    assert run.batch.input_check["passed"] is True
    # The planner and every worker read the goal, the non-goals and the checks.
    assert run.model is not None
    planned = "\n".join(str(m.content) for m in run.model.requests[0])
    for text in (planned, *run.prompts.values()):
        assert "The total is 3." in text
        assert "No new file format." in text
        assert "A3: keep.txt is unchanged" in text
    assert "make these checks pass: A1." in run.prompts["Fix a"]
    assert "Other tickets make these pass: A2, A3" in run.prompts["Fix a"]

    # A ledger read again from disk still says which spec each ticket used.
    saved = TicketLedger.recover(run.tmp_path / "ledger")
    for item, own, other in zip(saved.list_tickets(), ("A1", "A2"), ("A2", "A1"), strict=True):
        record = item.metadata[SPEC_KEY]
        assert record["digest"] == run.spec.digest
        assert record["title"] == "Fix the total"
        assert record["checks"] == [own]
        assert own in {check["id"] for check in record["results"]}
        # The other ticket's check is not this one's fault while it is not merged.
        assert other in record["pending"] or other in {c["id"] for c in record["results"]}


async def test_a_ticket_that_breaks_a_non_goal_is_not_merged(run: Run, repo: Path) -> None:
    await run.route(TWO)

    def _extra(ctx: TicketExecutionContext) -> None:
        if ctx.ticket.title == "Fix b":
            (ctx.worktree_path / "keep.txt").write_text("changed\n")

    good, bad = await run.work(_extra)

    assert good.state == TicketState.INTEGRATED
    assert bad.state == TicketState.BLOCKED_ON_HUMAN
    # Nobody gave A3 to this ticket; it passed before the change, so breaking it fails.
    assert bad.metadata[SPEC_KEY]["checks"] == ["A2"]
    assert "checks failed: A3" in bad.verification_summary
    assert (repo / "keep.txt").read_text() == "same\n"
    assert (repo / "b.txt").read_text() == "0\n"


async def test_a_weakened_check_neither_counts_nor_reaches_the_branch(run: Run, repo: Path) -> None:
    await run.route(TWO)

    def _extra(ctx: TicketExecutionContext) -> None:
        (ctx.worktree_path / "tests/a.sh").write_text("true\n")
        (ctx.worktree_path / "tests/b.sh").unlink()
        if ctx.ticket.title == "Fix a":
            (ctx.worktree_path / "a.txt").write_text("2\n")

    bad, good = await run.work(_extra)

    assert bad.state == TicketState.BLOCKED_ON_HUMAN
    assert good.state == TicketState.INTEGRATED
    assert good.metadata[SPEC_KEY]["edited"] == ["tests/a.sh", "tests/b.sh"]
    assert (repo / "tests/a.sh").read_text() == CHECKS["tests/a.sh"]
    assert (repo / "tests/b.sh").read_text() == CHECKS["tests/b.sh"]
    lines = run.report()["tickets"][good.ticket_id]
    assert "Frozen files edited (ignored): tests/a.sh, tests/b.sh" in lines


async def test_a_ticket_that_only_edits_checks_is_told_so(run: Run) -> None:
    await run.route([ticket("c", ["A1"]), ticket("b", ["A2"])])

    def _extra(ctx: TicketExecutionContext) -> None:
        if ctx.ticket.title == "Fix c":
            (ctx.worktree_path / "tests/a.sh").write_text("true\n")

    bad, _good = await run.work(_extra)

    assert bad.state == TicketState.BLOCKED_ON_HUMAN
    assert "changed only frozen files, which has no effect: tests/a.sh" in bad.blocked_reason
    assert run.report()["tickets"][bad.ticket_id] == ["Frozen files edited (ignored): tests/a.sh"]


async def test_uncommitted_check_files_are_used_but_not_committed(
    tmp_path: Path, repo: Path
) -> None:
    (repo / "tests/new.sh").write_text("grep -q 1 a.txt\n")
    rows = "| A1 | a is 1 | `sh tests/new.sh` | Fails |"
    spec = load_frozen_spec(write_spec(repo, checks=rows, files=("tests/new.sh",)), repo)
    run = Run(tmp_path, repo, spec)
    await run.route([ticket("a", ["A1"])])
    seen: list[bool] = []

    (done,) = await run.work(lambda ctx: seen.append((ctx.worktree_path / "tests/new.sh").exists()))

    assert seen == [True]
    assert done.state == TicketState.INTEGRATED
    assert done.metadata[SPEC_KEY]["edited"] == []
    tracked = subprocess.run(
        ["git", "ls-files", "tests"],  # noqa: S607
        cwd=repo,
        capture_output=True,
        text=True,
        check=True,
    )
    assert "new.sh" not in tracked.stdout


async def test_the_only_ticket_must_meet_the_whole_spec(run: Run) -> None:
    both = ticket("a", [], goal="Put 1 in a.txt and b.txt")
    (only,) = await run.route([both])
    assert only.metadata[SPEC_KEY]["checks"] == ["A1", "A2", "A3"]

    (done,) = await run.work()
    assert done.state == TicketState.INTEGRATED
    assert run.report()["by_hand"][0]["id"] == "A4"


async def test_the_folder_check_also_has_to_pass(run: Run) -> None:
    both = ticket("a", [], goal="Put 1 in a.txt and b.txt")
    await run.route([both], verify_command="test -f missing")
    (done,) = await run.work(verify_command="test -f missing")

    assert done.state == TicketState.BLOCKED_ON_HUMAN
    assert "checks passed: A1, A2, A3" in done.verification_summary
    assert "test -f missing" in done.verification_summary


async def test_a_check_no_ticket_was_given_still_fails_the_merged_result(run: Run) -> None:
    own = ticket("b", [], check_command="true")
    await run.route([ticket("a", ["A1"]), own])

    def _extra(ctx: TicketExecutionContext) -> None:
        if ctx.ticket.title == "Fix b":
            (ctx.worktree_path / "b.txt").write_text("2\n")

    tickets = await run.work(_extra)

    assert [t.state for t in tickets] == [TicketState.INTEGRATED] * 2
    assert run.batch.input_check["passed"] is False
    assert "checks failed: A2" in run.batch.input_check["summary"]


async def test_work_already_done_is_checked_against_the_spec(run: Run, repo: Path) -> None:
    (repo / "a.txt").write_text("1\n")
    git(repo, "commit", "-qam", "a is done")
    await run.route(TWO)
    done, _other = await run.work()

    assert done.state == TicketState.INTEGRATED
    assert done.metadata["verification_reason"] == "already_satisfied"
    assert {c["id"]: c["exit_code"] for c in done.metadata[SPEC_KEY]["results"]}["A1"] == 0


async def test_a_split_without_checks_becomes_one_ticket(run: Run) -> None:
    (only,) = await run.route([ticket("a", ["A1"]), ticket("b", [])])
    assert only.metadata[SPEC_KEY]["checks"] == ["A1", "A2", "A3"]
    record = run.ledger.get_input(run.input_id).metadata["planner"]
    assert record[SPLIT_MERGED_KEY] == 2


async def test_a_plan_with_an_unknown_check_is_refused(run: Run) -> None:
    text = json.dumps({"tickets": [ticket("a", ["A9"])]})
    with pytest.raises(PlannerOutputError, match="no command check 'A9'"):
        parse_planner_output(text, max_tickets=3, spec=run.spec)
    # A check done by hand cannot be given to a ticket either.
    with pytest.raises(PlannerOutputError, match="'A4'"):
        parse_planner_output(text.replace("A9", "A4"), max_tickets=3, spec=run.spec)

    tickets = await run.route([ticket("a", ["A9"])])
    assert run.ledger.get_input(run.input_id).metadata["planner"]["planner"] == "heuristic"
    assert all(t.metadata[SPEC_KEY]["digest"] == run.spec.digest for t in tickets)


def test_only_a_spec_changes_the_plan_schema(run: Run) -> None:
    assert planner_response_schema(None) is PLANNER_RESPONSE_SCHEMA
    item = planner_response_schema(run.spec)["properties"]["tickets"]["items"]
    assert item["properties"]["spec_checks"]["items"]["enum"] == ["A1", "A2", "A3"]
    assert (
        "spec_checks" not in PLANNER_RESPONSE_SCHEMA["properties"]["tickets"]["items"]["required"]
    )


async def test_a_ledger_without_the_approved_spec_stops_the_ticket(run: Run) -> None:
    await run.route([*TWO, ticket("c", [], kind="research")])
    run.ledger.update_input_metadata(run.input_id, {SPEC_KEY: None})
    with pytest.raises(SpecError, match=run.spec.digest):
        ticket_spec(run.ledger, run.tickets()[0])

    tickets = await run.work()
    assert {t.state for t in tickets} == {TicketState.FAILED}


async def test_an_idempotency_key_keeps_its_spec(tmp_path: Path, repo: Path, spec: Any) -> None:
    async def _plan(*_args: Any) -> list[TicketDraft]:
        return [TicketDraft(title="Look", goal="Read a.txt", kind=TicketKind.RESEARCH)]

    router = SuperAgentRouter(repo_path=repo, ledger=TicketLedger(tmp_path / "l"), planner_fn=_plan)
    send: Callable[..., Awaitable[Any]] = router.route_input
    first = await send("Look", idempotency_key="k", spec=spec)
    again = await send("Look", idempotency_key="k", spec=spec)
    assert again.tickets == first.tickets
    # A ticket that only reads names the spec but has no check to pass.
    assert first.tickets[0].metadata[SPEC_KEY]["checks"] == []
    assert CHECK_COMMAND_KEY not in first.tickets[0].metadata
    with pytest.raises(ValueError, match="another spec"):
        await send("Look", idempotency_key="k")


def test_super_run_takes_a_spec(
    tmp_path: Path, repo: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setenv("AGENT_FORGE_SUPER_AGENT_PLANNER", "heuristic")
    path = write_spec(repo, checks=ROWS, files=tuple(CHECKS))
    args = ["super", "run", "Fix a.txt", "--repo", str(repo), "--ledger-dir", str(tmp_path / "l")]
    args += ["--plan-only", "--spec", str(path)]
    runner = CliRunner()

    shown = runner.invoke(main, args)
    assert shown.exit_code == 0, shown.output
    assert "Check by hand: A4: The page reads well" in shown.output
    data = json.loads(runner.invoke(main, [*args, "--output-format", "json"]).output)
    assert data["spec"]["title"] == "Fix the total"
    assert data["tickets"][0]["metadata"][SPEC_KEY]["digest"] == data["spec"]["digest"]

    refused = runner.invoke(main, [*args, "--spec-digest", "0" * 64])
    assert refused.exit_code == 2
    assert "changed after it was approved" in refused.output
    assert data["spec"]["digest"] in refused.output
