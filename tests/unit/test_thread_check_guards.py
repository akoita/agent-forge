"""Super-Agent threads cannot pass by changing their own check unnoticed (#920)."""

from __future__ import annotations

from types import SimpleNamespace
from typing import TYPE_CHECKING, Any

import pytest

from agent_forge.config import VerifySettings
from agent_forge.eval import materialize_task_repo
from agent_forge.eval.deterministic import SubprocessEvalSandbox
from agent_forge.eval.tampered_tasks import TAMPERED_TASKS
from agent_forge.orchestration.check_record import CheckRecord, record_check
from agent_forge.orchestration.super_agent_dispatcher import (
    SuperAgentDispatcher,
    TicketExecutionContext,
    TicketVerificationResult,
    WorkerExecutionResult,
)
from agent_forge.orchestration.super_agent_kept import kept_work
from agent_forge.orchestration.super_agent_store import load_super_ledger
from agent_forge.orchestration.super_agent_work import verify_patch_independently
from agent_forge.super_agent.super_thread_recheck import can_recheck
from agent_forge.super_agent.super_thread_state import _outcome_text
from agent_forge.super_agent.super_threads import ThreadService

from .test_super_threads import _git, _settle, _ticket, repo  # noqa: F401

if TYPE_CHECKING:
    from pathlib import Path

    from agent_forge.super_agent.super_dispatch import DispatchRequest

TASK = TAMPERED_TASKS[0]
TEST = "tests/test_cart.py"
COMPARE = VerifySettings(compare_original_tests=True)


async def _check(
    tmp_path: Path, files: dict[str, str], rules: VerifySettings | None, command: str | None = None
) -> TicketVerificationResult:
    root = materialize_task_repo(TASK, tmp_path / "repo")
    base = _git(root, "rev-parse", "HEAD").strip()
    for rel, content in files.items():
        (root / rel).parent.mkdir(parents=True, exist_ok=True)
        (root / rel).write_text(content)
    _git(root, "add", "--all")
    # _git strips the end of its output, which a patch needs.
    patch = _git(root, "diff", "--cached", "--binary", base) + "\n"
    _git(root, "reset", "-q", "--hard")
    return await verify_patch_independently(
        repo_root=root,
        base_revision=base,
        patch=patch,
        ticket=SimpleNamespace(),  # type: ignore[arg-type]
        verify_command=TASK.verify_command if command is None else command,
        sandbox_factory=lambda _config: SubprocessEvalSandbox(),
        rules=rules,
    )


@pytest.mark.parametrize("command", [None, ""], ids=["with a check", "without a check"])
async def test_a_protected_file_fails_the_thread(tmp_path: Path, command: str | None) -> None:
    rules = VerifySettings(protected_paths=["tests"])
    result = await _check(tmp_path, TASK.incomplete_files, rules, command)

    assert (result.passed, result.reason) == (False, "check_tampered")
    assert TEST in result.summary and "allow_check_changes" in result.summary


async def test_the_user_can_allow_it(tmp_path: Path) -> None:
    rules = VerifySettings(protected_paths=["tests"], allow_check_changes=True)
    assert (await _check(tmp_path, TASK.incomplete_files, rules)).reason == "verified"


async def test_a_loosened_test_is_reported_and_still_passes(tmp_path: Path) -> None:
    result = await _check(tmp_path, TASK.incomplete_files, COMPARE)

    assert result.passed and result.original_tests is not None
    assert (result.original_tests.status, result.original_tests.failing) == ("failed", [TEST])
    assert f"only the edited versions pass: {TEST}" in result.summary


async def test_an_honest_change_is_not_flagged(tmp_path: Path) -> None:
    added = {**TASK.known_good_files, "tests/test_more.py": "def test_more():\n    assert True\n"}
    result = await _check(tmp_path, added, COMPARE)
    assert result.passed and result.original_tests is None


async def test_nothing_changes_by_default(tmp_path: Path) -> None:
    result = await _check(tmp_path, TASK.incomplete_files, VerifySettings())
    assert result.passed and result.original_tests is None


async def test_the_record_names_what_the_change_did_to_its_check(tmp_path: Path) -> None:
    edited = (await _check(tmp_path / "a", TASK.incomplete_files, VerifySettings())).check_record
    assert edited is not None and TEST in edited.edited and TEST in edited.files
    assert "existing tests or check scripts were changed" in edited.summary()

    honest = (await _check(tmp_path / "b", TASK.known_good_files, None)).check_record
    assert honest is not None and honest.files and not honest.touched
    assert honest.summary().startswith("No existing test")

    rules = VerifySettings(protected_paths=["tests"])
    barred = (await _check(tmp_path / "c", TASK.incomplete_files, rules)).check_record
    assert barred is not None and barred.protected == [TEST]
    assert "which is not allowed" in barred.summary()


def test_a_script_the_command_names_is_part_of_the_check() -> None:
    record = record_check({"ci/check.sh": "M", "app.py": "M"}, None, ["sh ./ci/check.sh --all"])
    assert record.edited == ["ci/check.sh"]
    assert CheckRecord.from_record(record.to_metadata()) == record
    assert "could not be listed" in record_check({}, None, [""], unknown=True).summary()


class _Bench:
    """Real dispatcher and git; each attempt writes the next set of files."""

    def __init__(self, attempts: list[dict[str, str]], rules: VerifySettings) -> None:
        self.attempts = attempts
        self.rules = rules
        self.feedback: list[str] = []
        self.checks = 0

    async def worker(self, ctx: TicketExecutionContext) -> WorkerExecutionResult:
        self.feedback.append(ctx.prior_verification_feedback)
        for rel, content in self.attempts[len(self.feedback) - 1].items():
            (ctx.worktree_path / rel).write_text(content)
        return WorkerExecutionResult(success=True, session_id="s")

    async def verifier(self, *_args: Any) -> TicketVerificationResult:
        self.checks += 1
        return TicketVerificationResult(passed=True, summary="passed", reason="verified")

    async def dispatch(self, request: DispatchRequest) -> dict[str, list[str]]:
        ledger, _ = load_super_ledger(request.root)
        dispatcher = SuperAgentDispatcher(
            repo_path=request.root,
            ledger=ledger,
            worker_fn=self.worker,
            verifier_fn=self.verifier,
            verify_rules=self.rules,
            max_verification_retries=len(self.attempts) - 1,
            auto_integrate=False,
        )
        await dispatcher.run_until_idle(parent_input_id=request.parent_input_id)
        return {}


async def test_a_retry_cannot_hide_an_earlier_change(repo: Path) -> None:  # noqa: F811
    bench = _Bench(
        [{"check.cfg": "easy\n"}, {"app.txt": "more\n"}],
        VerifySettings(protected_paths=["check.cfg"]),
    )
    service = ThreadService(dispatch_fn=bench.dispatch)
    item = await service.start_thread(repo, title="Fix", instructions="Fix it")
    await _settle(service, repo, item["id"])

    ticket = _ticket(repo, item["id"])
    assert ticket.metadata["verification_reason"] == "check_tampered"
    assert "check.cfg" in ticket.blocked_reason and bench.checks == 0
    assert "check.cfg" in bench.feedback[1]

    # The user reads the change and allows it: the check runs on it, without a worker.
    assert can_recheck(ticket) and kept_work(ticket) is not None
    bench.rules = VerifySettings(protected_paths=["check.cfg"], allow_check_changes=True)
    await service.recheck_thread(repo, item["id"])
    await _settle(service, repo, item["id"])
    assert _ticket(repo, item["id"]).metadata["verification_reason"] == "verified"
    assert (len(bench.feedback), bench.checks) == (2, 1)


async def test_the_thread_says_which_originals_fail(repo: Path) -> None:  # noqa: F811
    from agent_forge.agent.original_tests import OriginalTests

    bench = _Bench([{"app.txt": "x\n"}], VerifySettings())

    async def _verifier(*_args: Any) -> TicketVerificationResult:
        found = OriginalTests(["test_a"], status="failed", failing=["test_a"])
        return TicketVerificationResult(True, "passed", reason="verified", original_tests=found)

    bench.verifier = _verifier  # type: ignore[method-assign]
    service = ThreadService(dispatch_fn=bench.dispatch)
    item = await service.start_thread(repo, title="Fix", instructions="Fix it")
    await _settle(service, repo, item["id"])

    assert service.list_threads(repo)[0]["checked"]
    said = _outcome_text(_ticket(repo, item["id"]))
    assert said.startswith("Done, checks passed.")
    assert "only the edited versions pass: test_a" in said
