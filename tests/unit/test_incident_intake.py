"""An incident becomes a test that fails first, then a fix that keeps the tests (#863)."""

from __future__ import annotations

import subprocess
from typing import TYPE_CHECKING

import pytest

from agent_forge.config import VerifySettings
from agent_forge.eval.deterministic import SubprocessEvalSandbox
from agent_forge.orchestration.incident_intake import INCIDENT_STEP_KEY
from agent_forge.orchestration.issue_intake import Issue, IssueSource, sync_issues
from agent_forge.orchestration.super_agent import (
    AdmissionPolicy,
    SuperAgentRouter,
    Ticket,
    TicketKind,
    TicketLedger,
    TicketState,
)
from agent_forge.orchestration.super_agent_dispatcher import (
    SuperAgentDispatcher,
    TicketExecutionContext,
    WorkerExecutionResult,
)
from agent_forge.orchestration.super_agent_guards import (
    CHECK_MODE_KEY,
    KEEP_TESTS,
    MUST_FAIL_FIRST,
)
from agent_forge.orchestration.super_agent_work import (
    CHECK_COMMAND_KEY,
    TicketVerificationResult,
    verify_patch_independently,
)

if TYPE_CHECKING:
    from pathlib import Path

REPO = "acme/app"
LABEL = "agent-forge"
CHECK = "python3 -m unittest discover -s tests"

SOURCE = "def mean(values):\n    return sum(values) / len(values)\n"
FIXED = "def mean(values):\n    return sum(values) / len(values) if values else 0\n"
OLD_TEST = (
    "import unittest\n\nfrom calc import mean\n\n\n"
    "class MeanTest(unittest.TestCase):\n"
    "    def test_mean(self):\n        self.assertEqual(mean([2, 4]), 3)\n"
)
NEW_TEST = (
    "import unittest\n\nfrom calc import mean\n\n\n"
    "class EmptyMeanTest(unittest.TestCase):\n"
    "    def test_empty(self):\n        self.assertEqual(mean([]), 0)\n"
)
INCIDENT_TEST = {"tests/test_empty_mean.py": NEW_TEST}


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
    (root / "tests").mkdir(parents=True)
    (root / "calc.py").write_text(SOURCE)
    (root / "tests" / "__init__.py").write_text("")
    (root / "tests" / "test_calc.py").write_text(OLD_TEST)
    _git(root, "init", "-q", "-b", "main")
    _git(root, "add", "-A")
    _git(root, "commit", "-qm", "start")
    return root


def _ticket(mode: str) -> Ticket:
    return Ticket(parent_input_id="i", title="t", goal="g", metadata={CHECK_MODE_KEY: mode})


async def _check(
    project: Path,
    files: dict[str, str | None],
    mode: str,
    *,
    rules: VerifySettings | None = None,
    command: str = CHECK,
) -> TicketVerificationResult:
    base = _git(project, "rev-parse", "HEAD").strip()
    for rel, content in files.items():
        if content is None:
            (project / rel).unlink()
        else:
            (project / rel).parent.mkdir(parents=True, exist_ok=True)
            (project / rel).write_text(content)
    _git(project, "add", "--all")
    patch = _git(project, "diff", "--cached", "--binary", base)
    _git(project, "reset", "-q", "--hard")
    return await verify_patch_independently(
        repo_root=project,
        base_revision=base,
        patch=patch,
        ticket=_ticket(mode),
        verify_command=command,
        sandbox_factory=lambda _config: SubprocessEvalSandbox(),
        rules=rules,
        allow_empty=True,
    )


class TestMustFailFirst:
    async def test_a_new_test_that_fails_on_todays_code_passes_the_step(
        self, project: Path
    ) -> None:
        result = await _check(project, INCIDENT_TEST, MUST_FAIL_FIRST)

        assert (result.passed, result.reason) == (True, "verified")
        assert "tests/test_empty_mean.py" in result.summary
        assert result.exit_code not in (0, None)

    async def test_a_new_test_that_passes_shows_nothing(self, project: Path) -> None:
        harmless = {"tests/test_more.py": OLD_TEST.replace("MeanTest", "MoreTest")}
        result = await _check(project, harmless, MUST_FAIL_FIRST)

        assert (result.passed, result.reason) == (False, "check_failed")
        assert "still passes" in result.summary

    async def test_the_step_may_not_touch_the_code(self, project: Path) -> None:
        result = await _check(project, {**INCIDENT_TEST, "calc.py": FIXED}, MUST_FAIL_FIRST)

        assert (result.passed, result.reason) == (False, "check_failed")
        assert "may only add test files" in result.summary and "calc.py" in result.summary

    async def test_the_step_may_not_edit_or_delete_a_test(self, project: Path) -> None:
        edited = await _check(project, {"tests/test_calc.py": NEW_TEST}, MUST_FAIL_FIRST)
        deleted = await _check(project, {"tests/test_calc.py": None}, MUST_FAIL_FIRST)

        assert not edited.passed and "tests/test_calc.py" in edited.summary
        assert not deleted.passed and "tests/test_calc.py" in deleted.summary

    async def test_a_new_file_that_is_no_test_is_refused(self, project: Path) -> None:
        result = await _check(project, {"helper.py": "x = 1\n"}, MUST_FAIL_FIRST)

        assert not result.passed and "these are not tests: helper.py" in result.summary

    async def test_the_users_test_paths_count_as_tests(self, project: Path) -> None:
        elsewhere = {"checks/empty_mean.py": NEW_TEST}
        rules = VerifySettings(test_paths=["checks"])
        command = f"{CHECK} && (test ! -d checks || python3 -m unittest checks/empty_mean.py)"

        refused = await _check(project, elsewhere, MUST_FAIL_FIRST, command=command)
        taken = await _check(project, elsewhere, MUST_FAIL_FIRST, rules=rules, command=command)

        assert not refused.passed and "these are not tests" in refused.summary
        assert taken.passed

    async def test_a_check_that_already_fails_cannot_show_the_incident(self, project: Path) -> None:
        (project / "tests" / "test_calc.py").write_text(OLD_TEST.replace("3)", "4)"))
        _git(project, "commit", "-qam", "broken already")

        result = await _check(project, INCIDENT_TEST, MUST_FAIL_FIRST)

        assert (result.passed, result.reason) == (False, "verification_error")
        assert "already fails without the new test" in result.summary

    async def test_no_change_is_not_a_test_of_the_incident(self, project: Path) -> None:
        result = await _check(project, {}, MUST_FAIL_FIRST)

        assert (result.passed, result.reason) == (False, "empty_patch")

    async def test_without_a_check_command_nothing_is_shown(self, project: Path) -> None:
        result = await _check(project, INCIDENT_TEST, MUST_FAIL_FIRST, command="")

        assert (result.passed, result.reason) == (False, "no_verifier")

    async def test_a_check_stopped_at_its_limit_says_nothing(self, project: Path) -> None:
        from agent_forge.orchestration.super_agent_guards import must_fail_first

        async def stopped() -> TicketVerificationResult:
            return TicketVerificationResult(passed=False, summary="", reason="check_timed_out")

        async def fine() -> TicketVerificationResult:
            return TicketVerificationResult(passed=True, summary="", reason="verified")

        added = {"tests/test_x.py": "A"}
        slow_change = await must_fail_first(
            added, None, fine, stopped, timed_out_reason="check_timed_out"
        )
        slow_base = await must_fail_first(
            added, None, stopped, fine, timed_out_reason="check_timed_out"
        )

        assert (slow_change.passed, slow_change.reason) == (False, "check_timed_out")
        assert (slow_base.passed, slow_base.reason) == (False, "check_timed_out")


class TestKeepTests:
    @pytest.fixture
    def with_incident_test(self, project: Path) -> Path:
        (project / "tests" / "test_empty_mean.py").write_text(NEW_TEST)
        _git(project, "add", "-A")
        _git(project, "commit", "-qm", "failing test")
        return project

    async def test_a_fix_that_leaves_the_tests_alone_is_verified(
        self, with_incident_test: Path
    ) -> None:
        more = {"calc.py": FIXED, "tests/test_extra.py": OLD_TEST.replace("MeanTest", "Extra")}
        result = await _check(with_incident_test, more, KEEP_TESTS)

        assert (result.passed, result.reason) == (True, "verified")

    async def test_a_fix_that_edits_the_failing_test_is_refused(
        self, with_incident_test: Path
    ) -> None:
        loosened = {"tests/test_empty_mean.py": NEW_TEST.replace("mean([]), 0", "1, 1")}
        result = await _check(with_incident_test, loosened, KEEP_TESTS)

        assert (result.passed, result.reason) == (False, "check_tampered")
        assert "tests/test_empty_mean.py" in result.summary

    async def test_a_fix_that_deletes_the_failing_test_is_refused(
        self, with_incident_test: Path
    ) -> None:
        result = await _check(with_incident_test, {"tests/test_empty_mean.py": None}, KEEP_TESTS)

        assert (result.passed, result.reason) == (False, "check_tampered")

    async def test_the_user_can_accept_test_edits(self, with_incident_test: Path) -> None:
        both = {"calc.py": FIXED, "tests/test_calc.py": OLD_TEST + "\n# reviewed\n"}
        rules = VerifySettings(allow_check_changes=True)

        assert (await _check(with_incident_test, both, KEEP_TESTS, rules=rules)).passed

    async def test_other_tickets_are_checked_as_before(self, with_incident_test: Path) -> None:
        both = {"calc.py": FIXED, "tests/test_calc.py": OLD_TEST + "\n# touched\n"}

        assert (await _check(with_incident_test, both, "")).passed


def _issue(number: int, *labels: str, title: str = "mean([]) crashes") -> Issue:
    return Issue(
        repo=REPO,
        number=number,
        title=title,
        body="ZeroDivisionError on an empty list. It should return 0.",
        labels=(LABEL, *labels),
        state="open",
        url=f"https://github.com/{REPO}/issues/{number}",
    )


class _Source(IssueSource):
    def __init__(self, issues: list[Issue]) -> None:
        self.issues = issues

    async def list_labelled(self, label: str) -> list[Issue]:
        return list(self.issues)


def _router(project: Path, tmp_path: Path) -> SuperAgentRouter:
    return SuperAgentRouter(
        repo_path=project,
        ledger=TicketLedger(tmp_path / "ledger"),
        admission=AdmissionPolicy(mode="auto", max_total_tokens=60_000_000),
        verify_command=CHECK,
    )


class TestIntake:
    async def test_an_incident_becomes_a_test_ticket_and_a_fix_ticket(
        self, project: Path, tmp_path: Path
    ) -> None:
        router = _router(project, tmp_path)
        result = await sync_issues(
            router,
            _Source([_issue(9, "incident")]),
            label=LABEL,
            incident_label="incident",
            verify_command=CHECK,
        )

        test, fix = router.ledger.list_tickets()
        assert result.created[0]["incident"] is True
        assert result.created[0]["ticket_ids"] == [test.ticket_id, fix.ticket_id]
        assert (test.kind, fix.kind) == (TicketKind.TEST, TicketKind.FIX)
        assert fix.depends_on == [test.ticket_id] and test.depends_on == []
        assert test.metadata[CHECK_MODE_KEY] == MUST_FAIL_FIRST
        assert test.metadata[CHECK_COMMAND_KEY] == CHECK
        assert test.metadata[INCIDENT_STEP_KEY] == "test"
        assert fix.metadata[CHECK_MODE_KEY] == KEEP_TESTS
        assert CHECK_COMMAND_KEY not in fix.metadata
        assert "ZeroDivisionError" in test.goal and "Add new test files only" in test.goal
        assert "Do not edit or delete any existing test" in fix.goal
        assert test.metadata["issue"]["number"] == 9
        assert router.ledger.get_input(test.parent_input_id).metadata["incident"] is True

    async def test_other_issues_are_planned_as_before(self, project: Path, tmp_path: Path) -> None:
        router = _router(project, tmp_path)
        planner = router._planner_fn
        result = await sync_issues(
            router,
            _Source([_issue(9, "incident"), _issue(10, title="Add a helper")]),
            label=LABEL,
            incident_label="incident",
            verify_command=CHECK,
        )

        assert [item["incident"] for item in result.created] == [True, False]
        plain = router.ledger.list_tickets()[-1]
        assert CHECK_MODE_KEY not in plain.metadata
        assert router._planner_fn is planner

    async def test_an_empty_incident_label_turns_the_step_off(
        self, project: Path, tmp_path: Path
    ) -> None:
        router = _router(project, tmp_path)
        await sync_issues(router, _Source([_issue(9, "incident")]), label=LABEL)

        assert len(router.ledger.list_tickets()) == 1

    async def test_an_incident_waits_until_a_check_is_set(
        self, project: Path, tmp_path: Path
    ) -> None:
        router = _router(project, tmp_path)
        source = _Source([_issue(9, "incident")])

        first = await sync_issues(router, source, label=LABEL, incident_label="incident")
        assert first.incidents_without_check == [9]
        assert first.created == [] and router.ledger.list_tickets() == []

        second = await sync_issues(
            router, source, label=LABEL, incident_label="incident", verify_command=CHECK
        )
        assert len(second.created[0]["ticket_ids"]) == 2

    async def test_a_second_sync_leaves_the_incident_alone(
        self, project: Path, tmp_path: Path
    ) -> None:
        router = _router(project, tmp_path)
        source = _Source([_issue(9, "incident")])
        options = {"label": LABEL, "incident_label": "incident", "verify_command": CHECK}
        await sync_issues(router, source, **options)

        again = await sync_issues(router, source, **options)

        assert again.already_known == [9] and len(router.ledger.list_tickets()) == 2


class _Worker:
    """Writes what each step's worker would: the first fix attempt loosens the test."""

    def __init__(self) -> None:
        self.seen: list[tuple[str, str]] = []

    async def __call__(self, ctx: TicketExecutionContext) -> WorkerExecutionResult:
        step = str(ctx.ticket.metadata[INCIDENT_STEP_KEY])
        self.seen.append((step, ctx.prior_verification_feedback))
        tree = ctx.worktree_path
        if step == "test":
            (tree / "tests" / "test_empty_mean.py").write_text(NEW_TEST)
        elif not ctx.prior_verification_feedback:
            loosened = NEW_TEST.replace("mean([]), 0", "1, 1")
            (tree / "tests" / "test_empty_mean.py").write_text(loosened)
        else:
            # The earlier attempt is still in the tree: undo its edit, then fix the code.
            (tree / "tests" / "test_empty_mean.py").write_text(NEW_TEST)
            (tree / "calc.py").write_text(FIXED)
        return WorkerExecutionResult(success=True, session_id="s")


async def test_a_fixture_incident_ends_with_a_failing_test_and_a_verified_fix(
    project: Path, tmp_path: Path
) -> None:
    router = _router(project, tmp_path)
    await sync_issues(
        router,
        _Source([_issue(9, "incident")]),
        label=LABEL,
        incident_label="incident",
        verify_command=CHECK,
    )
    worker = _Worker()
    dispatcher = SuperAgentDispatcher(
        repo_path=project,
        ledger=router.ledger,
        worker_fn=worker,
        verify_command=CHECK,
        sandbox_factory=lambda _config: SubprocessEvalSandbox(),
        worktree_root=tmp_path / "worktrees",
        target_branch="main",
    )

    await dispatcher.run_until_idle()

    test, fix = router.ledger.list_tickets()
    assert (test.state, fix.state) == (TicketState.INTEGRATED, TicketState.INTEGRATED)
    assert "The new test fails on the code as it is" in test.verification_summary
    assert test.metadata["verification_reason"] == "verified"
    assert fix.metadata["verification_reason"] == "verified"
    # The fix step was sent back once: its first attempt edited the failing test.
    assert [step for step, _ in worker.seen] == ["test", "fix", "fix"]
    assert "must make the failing test pass without editing" in worker.seen[2][1]
    # On main, the incident test is there as the first step wrote it, and it passes.
    assert _git(project, "show", "main:tests/test_empty_mean.py") == NEW_TEST
    assert _git(project, "show", "main:calc.py") == FIXED
    whole = router.ledger.get_input(test.parent_input_id).metadata["input_check"]
    assert whole["passed"] is True
