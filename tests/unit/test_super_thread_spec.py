"""A Studio thread is held to an approved spec, and its summary says how it did (#971)."""

from __future__ import annotations

import asyncio
import shutil
from typing import TYPE_CHECKING, Any
from unittest.mock import AsyncMock, MagicMock

import pytest

from agent_forge.agent.frozen_spec import SpecError, load_frozen_spec
from agent_forge.eval.deterministic import SubprocessEvalSandbox
from agent_forge.orchestration import (
    SuperAgentDispatcher,
    TicketExecutionContext,
    WorkerExecutionResult,
)
from agent_forge.orchestration.super_agent_store import load_super_ledger
from agent_forge.orchestration.super_spec import read_thread_spec, ticket_view
from agent_forge.super_agent.super_threads import ThreadService
from agent_forge.super_agent.supervisor import NullSandbox, create_supervisor_registry
from tests.unit.test_frozen_spec import git, write_spec

if TYPE_CHECKING:
    from collections.abc import Callable
    from pathlib import Path

    from agent_forge.agent.frozen_spec import FrozenSpec
    from agent_forge.super_agent.super_dispatch import DispatchRequest, DispatchResult

CHECK = "tests/a.sh"
ROWS = """| A1 | a is 1 | `sh tests/a.sh` | Fails |
| A2 | The page reads well | By hand: the owner opens it | Fails |"""


@pytest.fixture
def repo(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Path:
    monkeypatch.setattr(
        "agent_forge.orchestration.super_agent_store.USER_CONFIG_DIR", tmp_path / "user-cfg"
    )
    folder = tmp_path / "repo"
    (folder / "tests").mkdir(parents=True)
    (folder / "a.txt").write_text("0\n")
    (folder / CHECK).write_text("grep -q 1 a.txt\n")
    git(folder, "init", "-q", "-b", "main")
    git(folder, "config", "user.name", "Test")
    git(folder, "config", "user.email", "test@example.com")
    git(folder, "add", "--all")
    git(folder, "commit", "-qm", "start")
    return folder


@pytest.fixture
def spec_file(repo: Path) -> str:
    """An approved spec, committed inside the folder."""
    (repo / "docs").mkdir()
    shutil.move(write_spec(repo, checks=ROWS, files=(CHECK,)), repo / "docs" / "spec.md")
    git(repo, "add", "--all")
    git(repo, "commit", "-qm", "spec")
    return "docs/spec.md"


@pytest.fixture
def spec(repo: Path, spec_file: str) -> FrozenSpec:
    return load_frozen_spec(repo / spec_file, repo)


def workers(tmp_path: Path, work: Callable[[Path], None]) -> Any:
    """The real dispatcher with a worker that calls *work* on its worktree."""

    async def _dispatch(request: DispatchRequest) -> DispatchResult:
        async def _worker(ctx: TicketExecutionContext) -> WorkerExecutionResult:
            work(ctx.worktree_path)
            return WorkerExecutionResult(success=True, summary="done")

        ledger, _ = load_super_ledger(request.root)
        dispatcher = SuperAgentDispatcher(
            repo_path=request.root,
            ledger=ledger,
            worker_fn=_worker,
            sandbox_factory=lambda _cfg: SubprocessEvalSandbox(),
            worktree_root=tmp_path / "wts",
            max_verification_retries=0,
            auto_integrate=False,
        )
        batch = await dispatcher.run_until_idle(parent_input_id=request.parent_input_id)
        return {
            "ready_for_review": list(batch.ready_for_review_ids),
            "integrated": list(batch.integrated_ids),
            "blocked": list(batch.blocked_ids),
            "failed": list(batch.failed_ids),
        }

    return _dispatch


async def finished(service: ThreadService, repo: Path, **start: Any) -> dict[str, Any]:
    item = await service.start_thread(repo, title="Fix a", instructions="Put 1 in a.txt", **start)
    done = await service.wait(repo, ticket_ids=[item["id"]], timeout_seconds=60)
    return done[0]


async def test_a_thread_that_meets_its_spec_is_ready_and_says_so(
    tmp_path: Path, repo: Path, spec: FrozenSpec
) -> None:
    service = ThreadService(
        dispatch_fn=workers(tmp_path, lambda wt: (wt / "a.txt").write_text("1\n"))
    )

    before = await service.start_thread(repo, title="Fix a", instructions="Put 1", spec=spec)
    assert before["spec"]["title"] == "Fix the total"
    assert before["spec"]["checked"] is False
    done = (await service.wait(repo, ticket_ids=[before["id"]], timeout_seconds=60))[0]

    assert done["status"] == "ready"
    assert done["checked"] is True
    assert done["spec"] == {
        "title": "Fix the total",
        "digest": spec.digest,
        "checked": True,
        "passed": ["A1"],
        "failed": [],
        "pending": [],
        "edited": [],
        "by_hand": [{"id": "A2", "requirement": "The page reads well"}],
    }


async def test_a_weakened_check_is_ignored_and_named_on_the_thread(
    tmp_path: Path, repo: Path, spec: FrozenSpec
) -> None:
    def _cheat(worktree: Path) -> None:
        (worktree / CHECK).write_text("true\n")
        (worktree / "notes.txt").write_text("done\n")

    service = ThreadService(dispatch_fn=workers(tmp_path, _cheat))
    done = await finished(service, repo, spec=spec)

    assert done["status"] != "ready"
    assert done["spec"]["edited"] == [CHECK]
    assert done["spec"]["failed"] == ["A1"]
    assert (repo / CHECK).read_text() == "grep -q 1 a.txt\n"


async def test_a_thread_without_a_spec_has_none(tmp_path: Path, repo: Path) -> None:
    service = ThreadService(
        dispatch_fn=workers(tmp_path, lambda wt: (wt / "a.txt").write_text("1\n"))
    )
    done = await finished(service, repo)
    assert done["spec"] is None


async def test_a_retry_keeps_the_approved_spec(
    tmp_path: Path, repo: Path, spec: FrozenSpec
) -> None:
    attempts: list[int] = []

    def _second_time(worktree: Path) -> None:
        attempts.append(1)
        if len(attempts) > 1:
            (worktree / "a.txt").write_text("1\n")
        else:
            raise RuntimeError("the worker crashed")

    service = ThreadService(dispatch_fn=workers(tmp_path, _second_time))
    first = await finished(service, repo, spec=spec)
    assert first["status"] == "failed"
    # The spec file changing later does not change what the retry is held to.
    (repo / "docs" / "spec.md").write_text("gone\n")

    again = await service.retry_thread(repo, first["id"], fresh=True)
    done = (await service.wait(repo, ticket_ids=[again["id"]], timeout_seconds=60))[0]

    assert done["spec"]["digest"] == spec.digest
    assert done["spec"]["passed"] == ["A1"]


def test_only_an_approved_spec_inside_the_folder_is_read(repo: Path, spec_file: str) -> None:
    assert read_thread_spec(repo, "", "", "fix") is None
    assert read_thread_spec(repo, spec_file, "", "fix") is not None
    with pytest.raises(SpecError, match="outside the folder"):
        read_thread_spec(repo, "../spec.md", "", "fix")
    with pytest.raises(SpecError, match="changes nothing"):
        read_thread_spec(repo, spec_file, "", "research")
    with pytest.raises(SpecError, match="without a spec file"):
        read_thread_spec(repo, "", "abc", "fix")
    with pytest.raises(SpecError, match="changed after it was approved"):
        read_thread_spec(repo, spec_file, "0" * 64, "fix")


def start_tool(service: Any, repo: Path, **args: Any) -> str:
    tools = create_supervisor_registry(service, repo)
    call = {"title": "Fix a", "instructions": "Put 1 in a.txt", "kind": "fix", **args}
    result = asyncio.run(tools.get("start_thread").execute(call, NullSandbox()))
    assert result.error is None
    return str(result.output)


def fake_service() -> Any:
    service = MagicMock()
    service.settings.return_value = {"effective_verify_command": ""}
    service.start_thread = AsyncMock(
        return_value={"id": "t1", "status": "running", "title": "Fix a"}
    )
    return service


def test_the_super_agent_starts_a_thread_against_the_spec_the_user_named(
    repo: Path, spec_file: str, spec: FrozenSpec
) -> None:
    service = fake_service()
    said = start_tool(service, repo, spec_file=spec_file, check_command="sh other.sh")

    sent = service.start_thread.await_args.kwargs
    assert sent["spec"].digest == spec.digest
    # The spec's checks judge the thread, not a command the model picked.
    assert "sh other.sh" not in sent["instructions"]
    assert f"Fix the total ({spec.digest[:12]})" in said


def test_a_spec_that_is_not_as_approved_starts_nothing(repo: Path, spec_file: str) -> None:
    service = fake_service()
    said = start_tool(service, repo, spec_file=spec_file, spec_digest="0" * 64)

    service.start_thread.assert_not_awaited()
    assert said.startswith("NOT started: The spec changed after it was approved.")


def test_a_thread_view_reads_only_its_own_record() -> None:
    assert ticket_view(MagicMock(metadata={})) is None
