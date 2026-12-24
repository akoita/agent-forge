"""One program at a time runs a folder's threads (RFC-013), with a real second program."""

from __future__ import annotations

import asyncio
import subprocess
import sys
from pathlib import Path
from typing import TYPE_CHECKING, Any

import pytest
from click.testing import CliRunner

from agent_forge.cli import main
from agent_forge.orchestration import super_agent_store
from agent_forge.orchestration.folder_lock import held_elsewhere, hold_folder
from agent_forge.orchestration.super_agent import SwarmState
from agent_forge.orchestration.super_agent_store import resolve_ledger_dir
from agent_forge.super_agent.super_dispatch import SuperDispatchRunner
from agent_forge.super_agent.super_threads import ThreadError, ThreadService

from .test_super_swarms import _Members, _members, _services
from .test_super_threads import _FakeWorkers, _git, _init_repo, _settle

if TYPE_CHECKING:
    from collections.abc import Iterator

_ROOT = Path(__file__).resolve().parents[2]

#: Starts a thread whose worker runs until a line arrives on standard input.
_OTHER_PROGRAM = """
import asyncio, sys
from pathlib import Path
from agent_forge.orchestration import super_agent_store
from agent_forge.super_agent.super_threads import ThreadService
sys.path.insert(0, "tests")  # for the helpers the test modules share
from tests.unit.test_super_threads import _FakeWorkers

async def run(repo):
    workers = _FakeWorkers(hold=True)
    service = ThreadService(dispatch_fn=workers)
    thread = await service.start_thread(repo, title="Other", instructions="Do it")
    while not workers.calls:
        await asyncio.sleep(0.01)
    await asyncio.sleep(0.1)
    print(thread["id"], flush=True)
    await asyncio.to_thread(sys.stdin.readline)
    workers.gate.set()
    await service.wait(repo, ticket_ids=[thread["id"]], timeout_seconds=60)
    await asyncio.sleep(0.2)
    print("done", flush=True)
    await asyncio.to_thread(sys.stdin.readline)

super_agent_store.USER_CONFIG_DIR = Path(sys.argv[2])
asyncio.run(run(Path(sys.argv[1])))
"""


@pytest.fixture
def repo(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Path:
    monkeypatch.setattr(super_agent_store, "USER_CONFIG_DIR", tmp_path / "user-cfg")
    return _init_repo(tmp_path / "repo")


@pytest.fixture
def other(repo: Path, tmp_path: Path) -> Iterator[tuple[subprocess.Popen[str], str]]:
    """Another program with a running thread, and that thread's id."""
    proc = subprocess.Popen(  # noqa: S603
        [sys.executable, "-c", _OTHER_PROGRAM, str(repo), str(tmp_path / "user-cfg")],
        cwd=_ROOT,
        stdin=subprocess.PIPE,
        stdout=subprocess.PIPE,
        text=True,
    )
    assert proc.stdout is not None
    tid = proc.stdout.readline().strip()
    assert tid
    try:
        yield proc, tid
    finally:
        proc.kill()
        proc.communicate()


def _view(service: ThreadService, repo: Path, tid: str) -> dict[str, Any]:
    return next(item for item in service.list_threads(repo) if item["id"] == tid)


async def test_a_thread_of_another_program_shows_as_running_and_cannot_be_touched(
    repo: Path, other: tuple[subprocess.Popen[str], str]
) -> None:
    proc, tid = other
    workers = _FakeWorkers()
    service = ThreadService(dispatch_fn=workers)

    for shown in (_view(service, repo, tid), service.detail(repo, tid)):
        assert (shown["status"], shown["live"]) == ("running", True)
        assert shown["detail"] == "Runs in another Agent Forge program."

    for act in (
        service.message_thread(repo, tid, "Again"),
        service.cancel_thread(repo, tid),
        service.integrate_thread(repo, tid),
        service.apply_threads(repo, [tid]),
        service.start_thread(repo, title="Mine", instructions="Do it"),
    ):
        with pytest.raises(ThreadError, match=rf"process {proc.pid}\)"):
            await act
    assert workers.calls == []
    assert _view(service, repo, tid)["status"] == "running"


async def test_the_folder_is_free_once_no_thread_runs(
    repo: Path, other: tuple[subprocess.Popen[str], str]
) -> None:
    proc, tid = other
    assert proc.stdin is not None
    assert proc.stdout is not None
    proc.stdin.write("\n")
    proc.stdin.flush()
    assert await asyncio.to_thread(proc.stdout.readline) == "done\n"

    # The other program is still open, but runs nothing.
    assert proc.poll() is None
    service = ThreadService(dispatch_fn=_FakeWorkers())
    assert _view(service, repo, tid)["status"] == "ready"
    await service.message_thread(repo, tid, "One more thing")
    assert (await _settle(service, repo, tid))["status"] == "ready"


async def test_a_killed_program_leaves_no_lock(
    repo: Path, other: tuple[subprocess.Popen[str], str]
) -> None:
    proc, tid = other
    proc.kill()
    proc.wait()
    service = ThreadService(dispatch_fn=_FakeWorkers())
    shown = _view(service, repo, tid)
    assert (shown["status"], shown["live"]) == ("failed", False)
    await service.message_thread(repo, tid, "Continue")


async def test_a_swarm_that_runs_elsewhere_is_not_marked_as_stopped(
    repo: Path, other: tuple[subprocess.Popen[str], str]
) -> None:
    proc, _tid = other
    threads, swarms = _services(_Members(repo))
    swarm = swarms.create(
        repo, title="S", goal="G", pattern="best_of_n", members=_members("A", "B")
    )
    threads.ledger(repo).update_swarm(swarm["id"], state=SwarmState.RUNNING)
    assert swarms.detail(repo, swarm["id"])["state"] == "running"
    proc.kill()
    proc.wait()
    assert swarms.detail(repo, swarm["id"])["state"] == "failed"


def test_the_ticket_commands_and_dispatch_respect_the_lock(
    repo: Path, other: tuple[subprocess.Popen[str], str]
) -> None:
    del other
    ledger_dir = str(resolve_ledger_dir(repo))
    result = CliRunner().invoke(
        main, ["super", "integrate", "--repo", str(repo), "--ledger-dir", ledger_dir]
    )
    assert result.exit_code == 1
    assert "are run by another program" in " ".join(result.output.split())

    async def _dispatch() -> None:
        with pytest.raises(RuntimeError, match="another program"):
            SuperDispatchRunner(dispatch_fn=_FakeWorkers()).start(repo)

    asyncio.run(_dispatch())


async def test_threads_of_one_program_run_together(repo: Path) -> None:
    workers = _FakeWorkers(hold=True)
    service = ThreadService(dispatch_fn=workers)
    first = await service.start_thread(repo, title="One", instructions="Do it")
    second = await service.start_thread(repo, title="Two", instructions="Do it")
    assert not held_elsewhere(resolve_ledger_dir(repo))
    workers.gate.set()
    for item in (first, second):
        assert (await _settle(service, repo, item["id"]))["status"] == "ready"
    assert _git(repo, "status", "--porcelain") == ""


def test_holds_nest_and_release_once(tmp_path: Path) -> None:
    def _busy() -> bool:
        code = (
            "import sys; from agent_forge.orchestration.folder_lock import held_elsewhere;"
            "print(held_elsewhere(sys.argv[1]))"
        )
        out = subprocess.run(  # noqa: S603
            [sys.executable, "-c", code, str(tmp_path)],
            cwd=_ROOT,
            capture_output=True,
            text=True,
            check=True,
        )
        return out.stdout.strip() == "True"

    outer, inner = hold_folder(tmp_path), hold_folder(tmp_path)
    inner.release()
    inner.release()
    assert _busy()
    outer.release()
    assert not _busy()
