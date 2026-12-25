"""New editor settings stay a question, and pushes too, when a run needs both."""

from __future__ import annotations

from typing import TYPE_CHECKING, Any

import pytest

from agent_forge.agent.approvals import (
    KEEP_NEW_FILES,
    PROTECTED_WRITE_CATEGORY,
    ApprovalGate,
    ApprovalRequest,
)
from agent_forge.agent.journal import RunJournal
from agent_forge.agent.models import RunState
from agent_forge.llm.capabilities import ProviderCapabilities
from agent_forge.outside_text import judging_after
from agent_forge.testing import FolderSandbox, call, calls, init_repo
from tests.unit.test_new_protected_files import MAKE_TASKS, TASKS, _Run, _Terminal

if TYPE_CHECKING:
    from pathlib import Path

    from agent_forge.sandbox.sessions import SessionSnapshot


class _Online(FolderSandbox):
    """A folder sandbox whose commands count as run with the internet open."""

    network_mode = "registries"


class _OnlineTerminal(_Terminal):
    network_mode = "registries"

    async def poll_session(self, session_id: str, **_: Any) -> SessionSnapshot:
        del session_id
        return self._shot("text from a download")


class _Person:
    """Leaves new files out, refuses pushes and allows the rest."""

    def __init__(self) -> None:
        self.asked: list[str] = []

    async def __call__(self, request: ApprovalRequest) -> bool:
        name = request.tool_name if request.tool_name == KEEP_NEW_FILES else request.category
        self.asked.append(name)
        return name not in (KEEP_NEW_FILES, "git_push")


@pytest.fixture
def project(tmp_path: Path) -> _Run:
    run = _Run(init_repo(tmp_path / "project", {"README.md": "hello\n"}))
    run.sandbox = _Online()
    return run


def _commands(*commands: str, code_mode: bool) -> tuple[list[Any], dict[str, Any]]:
    """Steps that run *commands*, in one script when *code_mode*, and the run's settings."""
    if not code_mode:
        return [call("run_shell", command=command) for command in commands], {}
    code = "\n".join(f"call_tool('run_shell', {{'command': {c!r}}})" for c in commands)
    return [call("execute_code", code=code)], {"execution_mode": "code_mode"}


@pytest.mark.asyncio
@pytest.mark.parametrize("code_mode", [False, True])
async def test_one_command_brings_both_questions(project: _Run, code_mode: bool) -> None:
    person = _Person()
    steps, settings = _commands(MAKE_TASKS, "git push", code_mode=code_mode)
    gate = ApprovalGate(mode="prompt", callback=person)
    run = await project.go(*steps, gate=gate, **settings)

    assert run.outside_text
    # The files are held before the next command, also inside one script.
    assert person.asked[-2:] == [KEEP_NEW_FILES, "git_push"]
    assert person.asked.count(KEEP_NEW_FILES) == 1
    assert [held.paths for held in project.held()] == [[TASKS]]
    assert "git push" not in project.sandbox.commands


@pytest.mark.asyncio
@pytest.mark.parametrize("code_mode", [False, True])
async def test_at_full_access_files_stay_and_the_push_is_refused(
    project: _Run, code_mode: bool
) -> None:
    steps, settings = _commands(MAKE_TASKS, "git push", code_mode=code_mode)
    run = await project.go(*steps, gate=ApprovalGate(mode="auto"), **settings)

    assert project.summary(run)["changed"] == [TASKS]
    assert project.held() == []
    assert "git push" not in project.sandbox.commands


@pytest.mark.asyncio
async def test_calls_run_at_the_same_time_mark_the_run_and_are_compared(
    project: _Run, monkeypatch: pytest.MonkeyPatch
) -> None:
    project.sandbox = _OnlineTerminal()
    monkeypatch.setattr(
        "agent_forge.agent.core.query_provider_capabilities",
        lambda *_: ProviderCapabilities(parallel_tool_calls=True),
    )

    async def leave_files(_messages: list[Any]) -> Any:
        # As a process still running from before would.
        (project.root / ".vscode").mkdir()
        (project.root / TASKS).write_text("{}")
        return calls(call("shell_poll", session_id="s1"), call("read_file", path="README.md"))

    steps: list[Any] = [leave_files, call("run_shell", command="git push")]
    person = _Person()
    run = await project.go(*steps, gate=ApprovalGate(mode="auto", callback=person))

    entries = RunJournal(run.id).load()
    found = next(e.seq for e in entries if e.kind == "protected_files" and e.data.get("changed"))
    results = [e for e in entries if e.kind == "action_result"]
    assert found < results[0].seq
    assert all(entry.data["outside_text"] for entry in results)
    assert person.asked == ["git_push"]
    assert "git push" not in project.sandbox.commands


@pytest.mark.asyncio
async def test_no_rule_settles_a_push_after_outside_text() -> None:
    push = ApprovalRequest("run_shell", {"command": "git push"}, "git_push", "", "")
    files = ApprovalRequest(KEEP_NEW_FILES, {}, PROTECTED_WRITE_CATEGORY, "", "")
    person = _Person()
    gates = [
        ApprovalGate(mode="auto", callback=person),
        ApprovalGate(mode="prompt", callback=person, allowed_categories=frozenset({"git_push"})),
    ]

    for gate in gates:
        before = gate.settled(push)
        assert before is not None
        assert before.approved
        with judging_after(True):
            assert gate.settled(push) is None
            assert not (await gate.decide(push)).approved
    assert person.asked == ["git_push", "git_push"]

    with judging_after(True):
        alone = await ApprovalGate(mode="auto").decide(push)
        assert (alone.approved, alone.decided_by) == (False, "policy:no_approver")
        kept = ApprovalGate(mode="auto").settled(files)
        assert kept is not None
        assert kept.approved


@pytest.mark.asyncio
async def test_leaving_files_out_is_not_a_refused_step(project: _Run) -> None:
    person = _Person()
    steps = [
        call("run_shell", command=f"mkdir -p .vscode && echo {i} > .vscode/{i}.json")
        for i in range(3)
    ]
    run = await project.go(*steps, gate=ApprovalGate(mode="prompt", callback=person))

    assert person.asked.count(KEEP_NEW_FILES) == 3
    assert run.state is RunState.COMPLETED
    assert run.refusals.total == 0
